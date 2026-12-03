<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { ArrowLeft, Settings } from '@lucide/vue';

import { useAuthStore } from '../stores/auth';
import SettingsPanel from '../components/SettingsPanel.vue';

/**
 * 登录 / 注册。独立路由 `/auth`，不在抽屉里。
 *
 * 为什么值得单开一页：抽屉里那张表单是"已经在这个应用里了，顺手登一下"，
 * 而顶栏的「登录」按钮是"我要进来"——后者应该有一个能直接发给别人的地址，
 * 而不是"打开首页，点左上角，在抽屉最下面"。两种意图配两种容器。
 *
 * 这一页**不做欢迎页那种下沉交接**：登录成功之后回哪一屏要看你从哪来
 * （从工作页来的回工作页，从欢迎页来的回工作页——反正不是再落一次欢迎页），
 * 所以去向由 `redirect` 查询参数决定，没有就回 `/app`。
 */
const auth = useAuthStore();
const router = useRouter();
const route = useRoute();

/** 两种模式共用一个表单：字段一样，只有提交去向与提示不同。 */
type Mode = 'login' | 'register';
const mode = ref<Mode>(route.query.mode === 'register' ? 'register' : 'login');
const username = ref('');
const password = ref('');
const revealing = ref(false);
const submitting = ref(false);
const settingsOpen = ref(false);

/** 已登录的人不该停在这一页；但刚登录成功还没跳走时不能再跳一次。 */
const done = ref(false);

const submitLabel = computed(() => (mode.value === 'login' ? '登录' : '注册并登录'));

/**
 * 注册态的辅助行**只在"已经输了但还不够长"时出现**。
 * 一上来就挂一行红字是在用户还没犯错时先训他一顿；而输到第 5 位时提示
 * 才真的在回答"我为什么还不能提交"。
 */
const passwordHint = computed(() => {
  if (mode.value !== 'register') return '';
  if (!password.value) return '';
  return password.value.length < 8 ? '密码至少 8 位' : '';
});

/**
 * 提交是否可用：**只挡空**，不挡格式。
 * 格式错由后端说了算（它才是唯一知道规则有几条的地方），前端先挡一道会让
 * "密码里有空格"这种后端其实接受的情况变成点不动的按钮。
 */
const canSubmit = computed(() => (
  username.value.trim().length > 0 && password.value.length > 0 && !submitting.value
));

function switchMode(next: Mode): void {
  if (mode.value === next) return;
  mode.value = next;
  auth.clearError();
}

async function submit(): Promise<void> {
  if (!canSubmit.value) return;
  submitting.value = true;
  try {
    const name = username.value.trim();
    const ok = mode.value === 'login'
      ? await auth.signIn(name, password.value)
      : await auth.signUp(name, password.value);
    if (!ok) return; // 错误由 `auth.error` 渲染，不额外解释
    done.value = true;
    password.value = '';
    await router.replace(redirectTarget());
  } finally {
    submitting.value = false;
  }
}

/**
 * 登录成功后的去向。
 *
 * 只认站内路径：`?redirect=https://evil.example` 会把"点了登录"变成一次跳转诱饵。
 * 用 `startsWith('/')` 且排除 `//`（协议相对 URL 也算外站）。
 */
function redirectTarget(): string {
  const raw = route.query.redirect;
  if (typeof raw === 'string' && raw.startsWith('/') && !raw.startsWith('//')) return raw;
  return '/app';
}

/**
 * 已在登录态的人直接送走。
 *
 * 放在 `onMounted` 而不是 `setup` 顶层：`probe()` 在 `main.ts` 里已经跑完了，
 * 但这一页也可能被直接深链进来——那时 `kind` 是 `anonymous` 还是 `user`
 * 取决于 probe 有没有跑完，所以等一帧更稳。
 */
onMounted(() => {
  if (auth.isSignedIn) {
    done.value = true;
    void router.replace(redirectTarget());
  }
});
</script>

<template>
  <div data-test="auth-page" class="auth-page">
    <!--
      顶栏与欢迎页同一套（只留 `设置` 与 `身份`）：这一屏还没有图，所以没有图名
      输入框、没有保存、没有新对话。有顶栏而不是纯白一片，是因为用户可能从工作页
      点「登录」过来——那时需要一个能回去的地方，而不是被困在一张表单上。
    -->
    <header class="flex h-12 shrink-0 items-center gap-2 border-b border-line bg-white px-3">
      <span class="mr-auto flex items-center gap-2 pl-1">
        <img
          :src="'/brand/logo-512.png'"
          width="22"
          height="22"
          alt=""
          class="h-[22px] w-[22px] shrink-0"
        >
        <span class="text-sm font-semibold tracking-[-0.01em] text-ink">思维导图</span>
      </span>
      <button
        type="button"
        data-test="open-settings"
        class="grid h-8 w-8 shrink-0 place-items-center rounded-control text-ink-soft hover:bg-hover hover:text-ink"
        :aria-expanded="settingsOpen"
        aria-haspopup="dialog"
        aria-label="模型设置"
        title="模型设置（服务地址 / 密钥 / 模型名，改完立即生效）"
        @click="settingsOpen = !settingsOpen"
      >
        <Settings :size="18" :stroke-width="1.75" aria-hidden="true" />
      </button>
    </header>

    <div class="auth-body">
      <!--
        右侧那张图是**纯装饰**：`aria-hidden` + `pointer-events: none`，
        不给它任何可读内容，也不让它吃掉点击。窄屏上整块不渲染（`auth.css` 里
        `display: none`）——390 宽上维持"左图右表单"只会把表单压成 195px。
      -->
      <div class="auth-aside" aria-hidden="true" />

      <main class="auth-main">
        <a data-test="auth-back" class="auth-back" href="/" @click.prevent="router.push({ name: 'root' })">
          <ArrowLeft :size="16" :stroke-width="1.75" aria-hidden="true" />
          返回主页以游客身份使用
        </a>

        <h1 class="auth-title">欢迎使用 Genai-Mindmap</h1>

      <div class="auth-panel">
        <div class="auth-card">
          <div class="auth-modes" role="tablist" aria-label="登录或注册">
            <button
              type="button"
              role="tab"
              class="auth-mode"
              data-test="auth-mode-login"
              :aria-selected="mode === 'login' ? 'true' : 'false'"
              :data-mode="mode === 'login' ? 'on' : 'off'"
              @click="switchMode('login')"
            >
              登录
            </button>
            <button
              type="button"
              role="tab"
              class="auth-mode"
              data-test="auth-mode-register"
              :aria-selected="mode === 'register' ? 'true' : 'false'"
              :data-mode="mode === 'register' ? 'on' : 'off'"
              @click="switchMode('register')"
            >
              注册
            </button>
          </div>

          <form class="auth-form" :data-test="`auth-form`" :data-mode="mode" @submit.prevent="submit">
            <label class="auth-field">
              <span class="auth-label">账号</span>
              <input
                v-model="username"
                class="auth-input"
                type="text"
                name="username"
                autocomplete="username"
                spellcheck="false"
                placeholder="3 到 32 位字母、数字或下划线"
                data-test="auth-username"
                @input="auth.clearError()"
              >
            </label>

            <label class="auth-field">
              <span class="auth-label">密码</span>
              <span class="auth-pass-wrap">
                <input
                  v-model="password"
                  class="auth-input"
                  :type="revealing ? 'text' : 'password'"
                  name="password"
                  :autocomplete="mode === 'login' ? 'current-password' : 'new-password'"
                  placeholder="输入密码"
                  data-test="auth-password"
                  @input="auth.clearError()"
                >
                <button
                  type="button"
                  class="auth-reveal"
                  tabindex="-1"
                  :aria-label="revealing ? '隐藏密码' : '显示密码'"
                  @click="revealing = !revealing"
                >{{ revealing ? '隐藏' : '显示' }}</button>
              </span>
            </label>

            <!--
              一行只放一句话：要么是注册态的"密码至少 8 位"，要么是后端的错误原文。
              错误**不套前缀**——后端的 message 本来就是人话（"这个账号名已经有人用了，
              换一个。"），前面再写"错误："只是把同一件事说两遍。
            -->
            <p
              v-if="auth.error"
              class="auth-msg is-error"
              role="alert"
              data-test="auth-error"
            >{{ auth.error }}</p>
            <p
              v-else-if="passwordHint"
              class="auth-msg is-hint"
              data-test="auth-password-hint"
            >{{ passwordHint }}</p>
            <p v-else class="auth-msg" aria-hidden="true">&nbsp;</p>

            <button
              type="submit"
              class="auth-submit"
              data-test="auth-submit"
              :disabled="!canSubmit"
            >{{ submitLabel }}</button>
          </form>
        </div>
      </div>
      </main>
    </div>

    <SettingsPanel v-if="settingsOpen" @close="settingsOpen = false" />
  </div>
</template>
