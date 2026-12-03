<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useRouter } from 'vue-router';

import { Settings } from '@lucide/vue';

import ChatDock from '../components/ChatDock.vue';
import SettingsPanel from '../components/SettingsPanel.vue';
import { useAuthStore } from '../stores/auth';

/**
 * 欢迎页：游客的第一屏，也是唯一一屏。
 *
 * 它只有四件东西，从上往下：状态条、大标题、副标题、组合器卡片，再加三颗示例主题。
 * 除此以外什么都不放——这一屏回答的是"这是干什么的、我可以从哪儿开始"。
 *
 * ## 为什么它复用 `ChatDock` 而不是自己画一个输入框
 *
 * 因为"无缝下沉"的前提是**同一个组件、同一份 DOM 结构**。下沉动画把人送到工作页，
 * 那儿的输入框如果来自另一个组件，宽度、内边距、按钮顺序、圆角全都要靠人手对齐——
 * 对齐过的两套东西迟早会分叉，而分叉的表现就是"落下来那一下跳了 2px"。
 * 复用之后，唯一需要对齐的是**外层容器的宽度**：`min(760px, 100% - 32px)`，
 * 与 `ChatDock` 的落点逐字一致（见 `styles.css` 的 `.welcome-dock`）。
 *
 * 代价是这一屏也会带上工作页的那一整套状态机。可接受：`ChatDock` 在没有图、没有材料、
 * 没有运行的时候，本来就只有输入框、三颗开关、回形针与提交按钮。
 *
 * ## 提交之后发生什么
 *
 * `ChatDock` 自己把请求发出去（`runGeneration` 是唯一入口，这里不重写一遍），这一层
 * 只做两件它做不到的事：位移，然后切路由。顺序是**先位移、再切页**——反过来会在工作页
 * 里看到一次入场动画，那正是"无缝"要避免的东西。
 */

const router = useRouter();
const auth = useAuthStore();

const dock = ref<InstanceType<typeof ChatDock> | null>(null);
const composer = ref<HTMLElement | null>(null);
const settingsOpen = ref(false);
/** 账号态点名字展开的那一行「退出登录」。一项，不做下拉菜单。 */
const identityOpen = ref(false);
/** 已经提交、正在下沉。同一时刻只允许一次——第二下点击会把位移量算在位移中的 DOM 上。 */
const sinking = ref(false);
/**
 * "已经送出去了"的闸门。与 `sinking` 分开：`sinking` 是**视觉状态**（模板绑
 * `data-sinking`），reduced-motion 那条路径不位移、所以它必须保持 false；而这个闸门
 * 两条路径都要挡第二下点击。
 */
const leaving = ref(false);

/**
 * 三颗示例主题。它们各自管一个**场景**，不是"三种难度"：日常 / 学业 / 专业。
 *
 * 文案只说"要什么"，不带引导（不写"试试问…"）：这三颗是入口，不是教程。第一颗带
 * `is-lead`——它是最容易出好图的那种输入（有检索面、有层次），但也只多一道边框色，
 * 免得让人以为"只能点第一颗"。
 */
const topics = [
  { text: '搬家前一周要处理哪些事', lead: true },
  { text: '把一学期的复习拆成周计划', lead: false },
  { text: '对比 BM25 与向量检索', lead: false },
];

/**
 * 状态条：游客说"你能得到什么"，账号说"你是谁"。
 *
 * 身份还没问到（`/me` 在途或失败）时返回 `null`，整条**不渲染**——见模板里那句
 * "不留一个空壳"。第一屏中间挂一行「正在确认身份…」既不是信息、也不是入口，
 * 它只是在告诉访客"这个站还在想自己是谁"。
 */
const status = computed(() => {
  if (auth.isSignedIn) return { text: `已登录 · ${auth.label}`, go: '', to: null };
  if (auth.kind === 'anonymous') return null;
  return { text: '免费体验', go: '登录后可用自己的模型', to: '/auth' };
});

/** 点名字：展开 / 收起「退出登录」。 */
function toggleIdentity(): void {
  identityOpen.value = !identityOpen.value;
}

async function signOut(): Promise<void> {
  identityOpen.value = false;
  await auth.signOut();
}

function prefersReducedMotion(): boolean {
  // jsdom 没有 `matchMedia`。缺的时候按"正常动效"走——用例要验的正是那条路径，
  // 而 reduced-motion 那条由用例自己桩一个 `matchMedia` 来验。
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function sleep(ms: number): Promise<void> {
  return new Promise(resolve => { window.setTimeout(resolve, ms); });
}

/**
 * 下沉：把组合器从"视口中央"送到"工作页坞的位置"，然后切路由。
 *
 * 位移量 = 落点底边 - 当前底边。落点是**视口底部 16px**，与 `ChatDock` 外层容器的
 * `pb-4` 是同一个数——所以位移结束时它已经在目的地了，切页之后不需要任何补位。
 *
 * `prefers-reduced-motion` 下跳过位移（省掉 `--sink` 与 `data-sinking`），只等 120ms
 * 交叉淡入。**切换点仍是同一行**：两条路径共用一个 `router.replace`，不写第二份。
 */
async function sinkToDock(): Promise<void> {
  if (leaving.value) return;
  leaving.value = true;
  const reduced = prefersReducedMotion();
  const box = composer.value;
  if (!reduced && box) {
    // 量的是组合器**自己**的底边，不是卡片的：`.welcome-dock` 只是宽度约束，
    // 真正要落下去的是那块玻璃。
    const rect = box.getBoundingClientRect();
    const deltaY = (window.innerHeight - 16) - rect.bottom;
    // 只写位移量；状态位交给模板绑 `data-sinking`，避免同一件事有两个写者。
    box.style.setProperty('--sink', `${deltaY}px`);
    sinking.value = true;
  }
  await sleep(reduced ? 120 : 600);
  await router.replace({ name: 'app' });
}

/**
 * 点一颗示例主题：填进输入框并提交，走的是与手打完全同一条路。
 *
 * **这里不自己调 `sinkToDock`**：`ChatDock` 的提交会 emit 一次 `submit`，而 `@submit`
 * 已经挂着 `onSubmitted`——两条路（点胶囊、手打回车）在那一处汇合，下沉与切页只有
 * 一个入口。
 */
function pickTopic(text: string): void {
  dock.value?.openComposer(text);
  void dock.value?.submit();
}

/** 提交已经发生（请求也发出去了）：只管把卡片送下去，然后切页。 */
function onSubmitted(): void {
  void sinkToDock();
}

onMounted(() => {
  // 自动聚焦：这一屏只有一个可以做的事，把光标先放进去是"从哪儿开始"的答案。
  // 移动端不抢：软键盘弹出来会把卡片顶到屏幕上半，看起来像页面塌了。
  if (typeof window !== 'undefined' && window.matchMedia?.('(min-width: 640px)').matches) {
    dock.value?.focusInput();
  }
});
</script>

<template>
  <div data-test="welcome-page" class="welcome flex flex-col">
    <header class="flex h-12 shrink-0 items-center gap-2 border-b border-line bg-white px-3">
      <!-- 字标：这一屏没有图名，左边留给"这是哪个应用"。图标是源图缩到 22px
           （源图自带 squircle，不要再加圆角或底色），后面跟纯文字。 -->
      <span class="mr-auto flex items-center gap-2 pl-1">
        <img
          :src="'/brand/logo-512.png'"
          alt=""
          width="22"
          height="22"
          class="h-[22px] w-[22px] shrink-0"
          aria-hidden="true"
        >
        <span class="text-sm font-semibold tracking-[-0.01em] text-ink">思维导图</span>
      </span>
      <button
        type="button"
        data-test="open-settings"
        class="grid h-8 w-8 place-items-center rounded-control text-ink-soft hover:bg-hover focus:outline-none focus-visible:outline-2 focus-visible:outline-accent-deep"
        :aria-expanded="settingsOpen"
        aria-haspopup="dialog"
        aria-label="模型设置"
        title="模型设置"
        @click="settingsOpen = !settingsOpen"
      >
        <Settings :size="18" :stroke-width="1.75" aria-hidden="true" />
      </button>
      <!-- 身份：游客是"登录"入口，账号态是名字本身（点开即退出，见 `identityOpen`）。 -->
      <button
        v-if="auth.isSignedIn"
        type="button"
        data-test="welcome-identity"
        data-kind="user"
        class="flex h-8 items-center gap-1.5 text-xs text-ink-soft hover:text-ink"
        :title="`已登录：${auth.label}。点一下展开退出登录`"
        @click="toggleIdentity"
      >{{ auth.label }}</button>
      <button
        v-else
        type="button"
        data-test="welcome-identity"
        :data-kind="auth.kind === 'guest' ? 'guest' : 'unknown'"
        class="flex h-8 items-center gap-1.5 rounded-control border border-line-strong bg-white px-2.5 text-xs text-ink-soft hover:bg-hover"
        @click="router.push('/auth')"
      >登录</button>
      <button
        v-if="identityOpen && auth.isSignedIn"
        type="button"
        data-test="welcome-sign-out"
        class="flex h-8 items-center rounded-control px-2.5 text-xs text-ink-soft hover:bg-hover"
        @click="signOut"
      >退出登录</button>
      <!-- 未识别（`/me` 还没回来或失败）：仍然给「登录」。
           早先这里什么都不渲染，理由是"不留一个正在确认身份的空壳"——可那个空壳
           并不是零信息：它挡住的是**已经有账号的人**，而这正是唯一想点登录的人。
           后端没起时 `/me` 永远回不来，于是游客态和"身份未知"在页面上长得一样，
           又一个登录入口都没有。渲染成首屏可用的登录键，代价只是身份确认的那几十
           毫秒里多显示一颗按钮。 -->
    </header>

    <main class="welcome-main">
      <div class="welcome-head">
        <!-- 状态条：游客说"你能得到什么"，账号说"你是谁"。它排在标题上面而不是下面——
             下面那条位置属于副标题，两条说明性文字挤在一起就成了"介绍产品"。 -->
        <a
          v-if="status && status.to"
          data-test="welcome-status"
          class="welcome-status welcome-fade"
          :href="status.to"
          @click.prevent="router.push(status.to!)"
        >
          <span>{{ status.text }}</span>
          <span class="sep" aria-hidden="true" />
          <span class="go">{{ status.go }}</span>
        </a>
        <span v-else-if="status" data-test="welcome-status" class="welcome-status welcome-fade">
          <span>{{ status.text }}</span>
        </span>
        <h1 data-test="welcome-title" class="welcome-title welcome-fade">把一个问题，长成一张图</h1>
        <p class="welcome-sub welcome-fade">上传材料，或者直接写一句。</p>
      </div>

      <div
        ref="composer"
        data-test="composer"
        class="welcome-dock"
        :data-sinking="sinking ? 'true' : undefined"
      >
        <ChatDock ref="dock" inline minimal @submit="onSubmitted" />
      </div>

      <div class="welcome-topics welcome-fade">
        <button
          v-for="topic in topics"
          :key="topic.text"
          type="button"
          data-test="welcome-suggestion"
          class="topic"
          :class="topic.lead ? 'is-lead' : ''"
          @click="pickTopic(topic.text)"
        >{{ topic.text }}</button>
      </div>
    </main>

    <SettingsPanel v-if="settingsOpen" @close="settingsOpen = false" />
  </div>
</template>
