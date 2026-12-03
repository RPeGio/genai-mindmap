<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';

import type { TargetLang } from '../api/types';
import { showTranslatedLabels } from '../canvas/node-translation';
import { useMindMapStore } from '../stores/mindmap';

/**
 * 翻译**浮层**：一个语言下拉 + **一个「翻译」按钮** + 一条进度。
 *
 * ## 它凭什么不在"节点详情"里
 *
 * 那个右抽屉的名字叫「节点详情与本次改动」——它回答的是"**此刻正在编辑的那一处**"
 * 与"刚才那几十秒改了什么"。而翻译回答的是"这张图在另一种语言里长什么样"：它是
 * **整张图的阅读动作**，与选区无关、与谁在改无关。把阅读动作塞进编辑面板的后果是
 * 具体的：用户要翻一张图，得先点开一个叫「节点详情」的抽屉，而那里当时显示的可能是
 * "还没选中节点"。所以它现在挂在画布左上那条工具带里（方向 / 撤销 / 重做旁边），
 * 一次点击就到手。
 *
 * ## 为什么只剩一个按钮
 *
 * 上一版底部有三个按钮（全部重译 / 重新读一次 / 看一眼语言）。三个的下场都是
 * "被别的东西取代"，不是"被删掉"：
 *
 * - **全部重译**（`force=true`）：它唯一的用途是"想让译文跟上改动"，而那正是 `stale`
 *   在管的事——`_collect` 默认就把过期的重新选中，所以点一次「翻译」已经会补上所有
 *   过期条目。`force`（连没过期的也重来）保留在 API 层，不给界面入口。
 * - **重新读一次**（免费 GET）：`stale` 只在"源文案变了"时变，而源文案只会在**保存**
 *   那一刻变 → 保存成功、以及收到别人的 `saved` 帧之后，store 自己重读一次
 *   （`save()` 与 `syncFromChannel` 里各一行）。用户不再需要记得点它。
 * - **看一眼语言**（逐节点检测）：诊断端点，界面不再消费（理由见
 *   `stores/mindmap.ts::loadLanguages`）。
 *
 * ## 逐条呈现归画布，不在这里
 *
 * 这块浮层只说"译到第几条"；真正一条条变英文的是画布（每收到一帧 `batch`，store 就
 * patch 那几条译文，`MindNode` 按 id 查表重画，坐标一个都不动）。
 */
const store = useMindMapStore();

const emit = defineEmits<{ (event: 'close'): void }>();

/**
 * 语言标签：**镜像后端 `contracts/translate.py::LANG_LABELS`**。
 *
 * 值域不在这里声明——`Record<TargetLang, string>` 里的 `TargetLang` 取自生成类型，后端
 * 加一种语言时那个联合变宽、这里少一个键，`npm run type-check` 直接红。
 */
const LANG_LABELS: Record<TargetLang, string> = {
  zh: '中文', en: '英语', ja: '日语', ko: '韩语',
  fr: '法语', de: '德语', es: '西班牙语', ru: '俄语',
};

/** 顺序即后端 `TARGET_LANGS` 的顺序（中文、英文在前：这两向是实测有真实材料的）。 */
const LANGS = Object.keys(LANG_LABELS) as TargetLang[];

const lang = ref<TargetLang>(store.translationLangChoice);

const summary = computed(() => store.translationSummary);
const progress = computed(() => store.translationProgress);

/** 进度条的分母是 `considered`（**这一轮**要译多少），不是 `total`（这张图多大）。 */
const percent = computed(() => {
  const { done, considered } = progress.value;
  if (!considered) return 0;
  return Math.min(100, Math.round((done / considered) * 100));
});

/**
 * 画布显示译文的开关。
 *
 * **点「翻译」时 store 会把它自动打开**（用户点翻译的意图就是"我要看译文"），而它仍然
 * 是一个可以关掉的开关——关掉那一档是"我只想数条数，不想让整张图变成英文"。所以那条
 * 老注释里的判据没有被推翻，改的只是**默认值**：从"显式拨开"变成"跟着意图走"。
 */
const showCanvas = computed({
  get: () => showTranslatedLabels.value,
  set: (on: boolean) => { showTranslatedLabels.value = on; },
});

const canShowOnCanvas = computed(() => (summary.value?.translated ?? 0) > 0);

/**
 * 这张图有没有服务端译文。
 *
 * 两种"没有"必须分开说：**还没保存过**（先保存，再来翻译）与**本机图**（`local-…`
 * 只活在这个浏览器里，永远不会出现在服务端，保存到账号才有译文）。上一版只判
 * `!store.mapId`，于是本机图上三个端点各打一次 404，界面把"这张图不在服务端"
 * 写成"导图不存在"——那看着像故障。
 */
const isLocalMap = computed(() => store.mapId?.startsWith('local-') === true);
const noServerData = computed(() => !store.mapId || isLocalMap.value);

function changeLang(event: Event): void {
  const next = (event.target as HTMLSelectElement).value as TargetLang;
  lang.value = next;
  // 记进 store（不落库）：下次打开浮层默认还是这一个。
  store.setTranslationLangChoice(next);
  if (!noServerData.value) void store.loadTranslations(next, { quiet: true });
}

/** 「翻译」：流式那一次。译完的每一条由 store 直接 patch 进画布。 */
function run(): void {
  if (noServerData.value) return;
  void store.translateStreaming({ lang: lang.value });
}

function close(): void {
  emit('close');
}

onMounted(() => {
  // 打开浮层时拉一次快照（**免费**，纯读）：用户得先看见"已经译了 63/80"才知道要不要
  // 花钱点翻译。上一版"展开时不发请求"的判据在这里不成立——那时面板挂在常驻抽屉里，
  // 每个会话都要白付一次往返；现在它只在点开之后存在。
  if (!noServerData.value && !summary.value) void store.loadTranslations(lang.value, { quiet: true });
});

onBeforeUnmount(() => {
  // 浮层关掉不等于取消翻译：流继续跑（画布还在逐条变），只是这里不再显示进度。
  // 反过来做（关浮层就 abort）会让"关了又打开"看起来把翻译弄丢了。
});
</script>

<template>
  <section
    data-test="translate-panel"
    class="w-[320px] rounded-lg border border-slate-200 bg-white p-3 text-xs shadow-xl"
    aria-label="翻译成另一种语言"
  >
    <div class="flex items-center justify-between gap-2">
      <p class="font-medium text-slate-700">翻译成另一种语言</p>
      <button
        type="button"
        data-test="translate-close"
        class="shrink-0 text-[11px] text-slate-400 hover:text-slate-900"
        title="关闭（Esc）"
        @click="close"
      >关闭</button>
    </div>

    <p v-if="noServerData" data-test="translate-unsaved" class="mt-2 leading-relaxed text-slate-500">
      <template v-if="isLocalMap">这是本机图。译文挂在服务端的导图 id 上——保存到账号，再来翻译。</template>
      <template v-else>这张图还没保存过。译文挂在导图 id 上——先保存，再来翻译。</template>
    </p>

    <template v-else>
      <div class="mt-2 flex items-center gap-1">
        <select
          data-test="translate-lang"
          class="min-w-0 flex-1 rounded border border-slate-200 px-1 py-1 text-xs text-slate-700"
          :value="lang"
          aria-label="目标语言"
          :disabled="store.translateBusy"
          @change="changeLang"
        >
          <option v-for="code in LANGS" :key="code" :value="code">
            {{ LANG_LABELS[code] }}
          </option>
        </select>
        <!--
          **界面上唯一的那个按钮。** 「翻译」= 补上所有还没译的 + 所有原文已改的；
          没过期的一条都不会重译（幂等，后端 `_collect` 的决定）。
        -->
        <button
          type="button"
          data-test="translate-run"
          class="shrink-0 rounded bg-slate-900 px-2.5 py-1 text-[11px] text-white disabled:opacity-40"
          :disabled="store.translateBusy"
          title="译成上面选的语言：没改过的跳过（幂等），原文改过的自动重译；译完一条画一条"
          @click="run"
        >
          翻译
        </button>
      </div>

      <!-- 进度：分母是**这一轮**要译多少条，不是这张图有多少条。 -->
      <div v-if="store.translationStreaming" data-test="translate-progress" class="mt-2">
        <p class="text-[11px] text-slate-600">
          正在译：{{ progress.done }} / {{ Math.max(progress.considered, progress.done) }} 条
          <span v-if="progress.retries" class="text-amber-700">
            （撞过 {{ progress.retries }} 次长度上限，批次已自动缩小）
          </span>
        </p>
        <div class="mt-1 h-1 overflow-hidden rounded bg-slate-100">
          <div class="h-full bg-slate-900 transition-all" :style="{ width: `${percent}%` }" />
        </div>
      </div>

      <p
        v-if="store.translateError"
        data-test="translate-error"
        class="mt-2 leading-relaxed text-rose-600"
      >
        {{ store.translateError }}
      </p>

      <!--
        摘要的四个数是**后端读时算的**，所以它们在流没结束之前说的是"这一轮开始之前"那一版
        ——而那时进度条正在说"95 / 121"。两句话同时摆着会让人以为译文没落库（真跑时看到
        "正在译 95/121" 与 "已译 0" 并排）。所以流的这一段只让进度说话，`done` 之后按库
        重读一次，这四个数才出现。
      -->
      <p
        v-if="summary && !store.translationStreaming"
        data-test="translate-summary"
        class="mt-2 leading-relaxed text-slate-600"
      >
        {{ summary.langLabel }}：共 {{ summary.total }} 个节点，已译 {{ summary.translated }}，
        没译 {{ summary.missing }}，原文已改 {{ summary.stale }}。
        <span v-if="summary.glossaryTerms">术语表 {{ summary.glossaryTerms }} 条。</span>
      </p>

      <label
        class="mt-2 flex items-start gap-1.5 rounded border border-slate-200 bg-slate-50/60 px-2 py-1 leading-relaxed"
        :class="canShowOnCanvas ? 'cursor-pointer text-slate-700' : 'text-slate-400'"
      >
        <input
          v-model="showCanvas"
          type="checkbox"
          data-test="translate-on-canvas"
          class="mt-0.5"
          :disabled="!canShowOnCanvas"
        >
        <span>
          <span class="font-medium">画布上显示译文</span>
          <span class="text-slate-500">——框里换成译文，悬停仍能读到原文；关掉就回到原文，图不变形。</span>
        </span>
      </label>

      <!--
        快照与内容对不上时必须说出来：`stale` 是读时算的，只对"读出来的那一刻那一版"
        成立。上一版这里写的是"点「重新读一次」"——那个按钮已经没有了（保存成功会自动
        重读），所以这句话改成说清"下一步是保存"。
      -->
      <p
        v-if="store.translationSnapshotLag"
        data-test="translate-lag"
        class="mt-2 rounded border border-amber-200 bg-amber-50/60 px-2 py-1 leading-relaxed text-[11px] text-amber-800"
      >
        这份译文是照着版本 {{ store.translationSnapshotLag.mapVersion }} 的内容读出来的，
        现在这一版是 {{ store.translationSnapshotLag.currentVersion }}<span
          v-if="store.translationSnapshotLag.unsaved"
        >，而且本地有未保存的改动</span>。下面的「原文已改」是那一刻的结论——
        <span v-if="store.translationSnapshotLag.unsaved">先保存，它会在存成功后自动重算</span>
        <span v-else>保存之后会自动重算</span>。
      </p>

      <!--
        用户预期纠正：默认预期是"改了原文，译文跟着变"，而后端是**标出来、等你点翻译**。
        这句话必须写在译文旁边，否则画布上那个退回原文的框会被读成 bug。
      -->
      <p data-test="translate-expectation" class="mt-2 leading-relaxed text-[11px] text-slate-500">
        译文不会跟着你的修改自动更新：改过的原文会被标成「原文已改」，画布上那个框
        <strong class="font-medium">先退回原文</strong>（免得你读到一句与现状不符的英文）。
        再点一次「翻译」，它会把过期的那些补上——没过期的一条都不会重译。
      </p>

      <p
        v-if="!summary && !store.translateBusy"
        data-test="translate-empty"
        class="mt-2 leading-relaxed text-slate-500"
      >
        这条语向下还没有译文。点「翻译」译一次——译完一条画一条，不用等整张图。
      </p>
    </template>
  </section>
</template>
