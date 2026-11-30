<script setup lang="ts">
import { computed, ref } from 'vue';

import type { NodeTranslation, TargetLang } from '../api/types';
import { showTranslatedLabels } from '../canvas/node-translation';
import { useMindMapStore } from '../stores/mindmap';

/**
 * 多语言译文面板：`backend/app/translate/router.py` 那三个端点接上的那一小块界面。
 *
 * ## 它只做四件事
 *
 * 1. 选目标语言（八档，值域来自 `openapi.json` 的 `TargetLang`）；
 * 2. 点「翻译」→ `POST …/translations`。**幂等**：没过期的译文不会被重译，“译一条”
 *    与“整图重译”是同一条路径，区别只在 `node_ids`；
 * 3. 把每条译文的 label 与它的**原文**并排摆出来。译文读的是 store 里那份独立 Map
 *    而不是节点字段——后端把译文放在独立表，前端同理（见 `stores/mindmap.ts` 的
 *    三条约束）；
 * 4. `stale` 用一枚角标标出来，并给「重译这一条」——后端实测读数「译 1 / 跳 79 /
 *    一次调用」，所以单条入口必须存在，只做“全部重译”等于为改一个词重翻整张图。
 *
 * ## 为什么默认收起，而且收起时**一个请求都不发**
 *
 * 右抽屉里已经有四块自发请求的区块（结构检查、账本、成员、明细）。再多一块“一挂载
 * 就问后端”会让打开任何一张图都多一次往返，而译文对绝大多数会话是零需求。所以这里
 * 是显式动作驱动的：展开 + 选语言才 `GET` 一次（**免费**，纯读），点「翻译」才
 * `POST`（**花钱**，会调模型）。收起时切语言也不发请求——那只是“我还没决定要翻”。
 *
 * ## 这一块不做的事
 *
 * 不自己算 `stale`（读时算的，只有后端有 `source_hash`）、不把译文写进 `content`
 * （会污染撤销栈 / 保存体 / 改动账本）、切语言不重算布局（坐标是共享状态，只换
 * label）。画布上那个“节点显示译文”的渲染属于 `canvas/**`，不在这一轮。
 */
const store = useMindMapStore();

/**
 * 语言标签：**镜像后端 `contracts/translate.py::LANG_LABELS`**。
 *
 * 值域不重复声明——`Record<TargetLang, string>` 里的 `TargetLang` 取自生成类型
 * （`TranslateRequest.lang`）。后端加一种语言时那个联合变宽、这里少一个键，
 * `npm run type-check` 直接红。链子与 `stores/options.ts` 的 `Record<DiagramType, …>`
 * 是同一条（见 `api/types.ts::TargetLang` 的注释）。
 *
 * 标签本身做不到“只此一份”：后端只在**响应**里回 `lang_label`（一次一种语言），而
 * 下拉要把八种都列出来。所以用户选定之后，当前语向的那一行用后端回的那句
 * `lang_label` 覆盖显示（`summary.langLabel`）——真正呈现“译成了什么”的地方永远以
 * 服务端为准。
 */
const LANG_LABELS: Record<TargetLang, string> = {
  zh: '中文', en: '英语', ja: '日语', ko: '韩语',
  fr: '法语', de: '德语', es: '西班牙语', ru: '俄语',
};

/** 顺序即后端 `TARGET_LANGS` 的顺序（中文、英文在前：实测只有这两向有真实材料）。 */
const LANGS = Object.keys(LANG_LABELS) as TargetLang[];

/** 非 stale 的那些一次铺几条。80 条译文全铺开，抽屉里除了它们什么都看不见。 */
const REST_LIMIT = 8;

const open = ref(false);
const lang = ref<TargetLang>('en');
const restOpen = ref(false);

const summary = computed(() => store.translationSummary);

/** 一行译文：节点 id、**当前**原文标题、以及后端给的译文（含它自己的 `stale`）。 */
interface Row {
  id: string;
  source: string;
  translation: NodeTranslation;
}

/**
 * 有译文的节点，按**树里的顺序**排。
 *
 * 以 `flatNodes` 为序而不是以译文表为序：用户认的是画布上的顺序。节点被删掉之后它的
 * 译文会安静地留在库里（契约明写“读的时候按 id 查不到就不画”），所以这里以树为准过滤
 * ——列表里不会冒出一行属于已删除节点的译文。
 */
const rows = computed<Row[]>(() => {
  const table = store.translations;
  const out: Row[] = [];
  for (const entry of store.flatNodes) {
    const hit = table.get(entry.node.id);
    if (!hit) continue;
    out.push({ id: entry.node.id, source: entry.node.label.trim(), translation: hit });
  }
  return out;
});

/** 需要用户动手的那一批：原文改过（后端算的，这里只过滤）。 */
const staleRows = computed(() => rows.value.filter(row => row.translation.stale));
const restRows = computed(() => rows.value.filter(row => !row.translation.stale));
const shownRest = computed(
  () => (restOpen.value ? restRows.value : restRows.value.slice(0, REST_LIMIT)),
);

/** 语言检测的分布（免费端点）。判不出（`und`）单独说，不混进任何一种语言。 */
const detected = computed(() => {
  const guesses = store.languageGuesses;
  if (!guesses.length) return '';
  const counts = new Map<string, number>();
  for (const guess of guesses) {
    counts.set(guess.lang, (counts.get(guess.lang) ?? 0) + 1);
  }
  return [...counts.entries()]
    .map(([code, count]) => `${code === 'und' ? '判不出' : LANG_LABELS[code as TargetLang] ?? code} ${count}`)
    .join(' · ');
});

/** 当前语向的显示名：后端回过就用它，否则用本地那张表。 */
const langLabel = computed(() => summary.value?.langLabel ?? LANG_LABELS[lang.value]);

function toggleOpen(): void {
  open.value = !open.value;
  // 展开时先拉一份快照（免费）：用户不必为了“看见现在有几条”再点第二个按钮。
  // 只在还没有数据时拉，免得每次开合抽屉都多一次往返。
  if (open.value && !summary.value && store.mapId) void store.loadTranslations(lang.value);
}

function changeLang(event: Event): void {
  lang.value = (event.target as HTMLSelectElement).value as TargetLang;
  // 收起状态下只记住选择，不发请求（理由见文件头）。
  if (open.value) void store.loadTranslations(lang.value);
}

/** 「翻译」：幂等的一次（没过期的跳过）。 */
function runTranslate(): void {
  void store.translate({ lang: lang.value });
}

/** 「全部重译」：连没过期的也重来一遍——这是花钱最多的那个动作，标题里写明。 */
function forceTranslate(): void {
  void store.translate({ lang: lang.value, force: true });
}

/** 「重译这一条」：`node_ids: [id]`，后端只翻这一条。 */
function retranslate(id: string): void {
  void store.translate({ lang: lang.value, nodeIds: [id] });
}

function checkLanguages(): void {
  void store.loadLanguages();
}

/**
 * 画布上到底画译文还是原文。
 *
 * 为什么是一个**显式开关**而不是"有译文就画"：译文是旁路数据，用户可能只是想看看
 * "译了几条"——那不该顺手把整张图换成英文。开关也给了第 7 问一个答案：切回原文
 * 不需要换语言（换语言还会再发一次 GET），拨回去就行，坐标与结构一个都不动。
 *
 * 开关本身不落库、不进 `content`：它是"这台设备此刻在看什么"，不是这张图的内容。
 */
const showCanvas = computed({
  get: () => showTranslatedLabels.value,
  set: (on: boolean) => { showTranslatedLabels.value = on; },
});

/** 有译文可看才允许拨开：一条都没译时拨开只会得到一个什么都不变的面板。 */
const canShowOnCanvas = computed(() => (summary.value?.translated ?? 0) > 0);
</script>

<template>
  <section class="text-xs" aria-label="多语言译文">
    <button
      type="button"
      data-test="translate-toggle"
      class="flex w-full items-start justify-between gap-2 rounded-md border border-slate-200 bg-slate-50 px-2 py-1 text-left"
      :aria-expanded="open"
      @click="toggleOpen"
    >
      <span class="min-w-0 flex-1">
        <span class="font-medium text-slate-600">译文</span>
        <span
          v-if="summary"
          data-test="translate-headline"
          class="mt-0.5 block truncate text-[11px] text-slate-400"
        >
          · {{ summary.langLabel }}：已译 {{ summary.translated }} / {{ summary.total }}，
          还有 {{ summary.missing }} 条没译
          <span v-if="summary.stale">，{{ summary.stale }} 条原文已改</span>
        </span>
        <span v-else class="mt-0.5 block truncate text-[11px] text-slate-400">
          · 译成另一种语言看（不发请求，展开后自己选）
        </span>
      </span>
      <span class="shrink-0 text-[11px] text-slate-400">{{ open ? '收起' : '展开' }}</span>
    </button>

    <div v-show="open" class="mt-2 flex flex-col gap-2">
      <p v-if="!store.mapId" data-test="translate-unsaved" class="leading-relaxed text-slate-500">
        这张图还没保存过。译文挂在导图 id 上——先保存，再来翻译。
      </p>

      <template v-else>
        <div class="flex items-center gap-1">
          <select
            data-test="translate-lang"
            class="min-w-0 flex-1 rounded border border-slate-200 px-1 py-1 text-xs text-slate-700"
            :value="lang"
            aria-label="目标语言"
            @change="changeLang"
          >
            <option v-for="code in LANGS" :key="code" :value="code">
              {{ LANG_LABELS[code] }}
            </option>
          </select>
          <button
            type="button"
            data-test="translate-run"
            class="shrink-0 rounded bg-slate-900 px-2 py-1 text-[11px] text-white disabled:opacity-40"
            :disabled="store.translateBusy"
            title="译成上面选的语言。没改过的条目会被跳过（幂等）"
            @click="runTranslate"
          >
            翻译
          </button>
        </div>

        <p v-if="store.translateBusy" data-test="translate-busy" class="text-slate-400">
          正在与翻译服务交互…
        </p>

        <p
          v-if="store.translateError"
          data-test="translate-error"
          class="leading-relaxed text-rose-600"
        >
          {{ store.translateError }}
        </p>

        <p v-if="summary" data-test="translate-summary" class="leading-relaxed text-slate-600">
          译文 {{ langLabel }}：共 {{ summary.total }} 个节点，已译 {{ summary.translated }}，
          没译 {{ summary.missing }}，原文已改 {{ summary.stale }}。
          <span v-if="summary.glossaryTerms">术语表 {{ summary.glossaryTerms }} 条。</span>
        </p>

        <!--
          画布的译文开关。放在摘要下面是因为它回答的正是摘要之后那个问题——"译了这些，
          接下来在我眼前会发生什么"。拨开之后**只有节点上那行字**换掉：坐标、连线、
          收起/展开状态全都不动（它们是布局算的，与文本无关）。
        -->
        <label
          class="flex items-start gap-1.5 rounded border border-slate-200 bg-slate-50/60 px-2 py-1 leading-relaxed"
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
          ★ 第四条（`translationSnapshotLag`）：`stale` 是**读时算的**，所以它只对
          "读出来的那一刻那一版内容"成立。快照对不上现在这一版时必须说出来——否则
          用户改完标题，这块面板还在拿上一次 GET 的 `stale: 0` 说话，而那既不是前端
          自己推导、也不是当前真相，却同样破了"只有一个真相"这条性质。
        -->
        <p
          v-if="store.translationSnapshotLag"
          data-test="translate-lag"
          class="rounded border border-amber-200 bg-amber-50/60 px-2 py-1 leading-relaxed text-[11px] text-amber-800"
        >
          这份译文是照着版本 {{ store.translationSnapshotLag.mapVersion }} 的内容读出来的，
          现在这一版是 {{ store.translationSnapshotLag.currentVersion }}<span
            v-if="store.translationSnapshotLag.unsaved"
          >，而且本地有未保存的改动</span>。下面的「原文已改」是那一刻的结论——
          <span v-if="store.translationSnapshotLag.unsaved">
            未保存的改动不在后端的判定里，先保存再点「重新读一次」
          </span>
          <span v-else>点「重新读一次」按现在的内容重算</span>。
        </p>

        <!--
          ★ 用户预期纠正：默认预期是"改了原文，译文跟着变"，而后端是**标出来而不是
          自动更新**。这句话必须写在译文旁边，否则那枚“原文已改”角标会被读成 bug。

          第二句说的是**钱**与**看不见的两处后果**：自动重译按整图算（改一个词就重翻
          一遍），而框里那行字会退回原文——用户看到节点变回中文时，第一反应是"译文
          没了"，而不是"它被标成过期了"。
        -->
        <p data-test="translate-expectation" class="leading-relaxed text-[11px] text-slate-500">
          译文是照着某一版原文译的，不会跟着你的修改自动更新：你改了原文，那条译文会被
          标成「原文已改」，画布上那个框<strong class="font-medium">先退回原文</strong>（免得你读到一句
          与现状不符的英文），要不要重译由你决定。这里不自动重译，是因为自动重译按整张图算——
          改一个词就重翻一遍，一次一花钱。
        </p>

        <!-- 需要动手的那一批，排在最上面：它是这一块唯一的“下一步”。 -->
        <section v-if="staleRows.length" class="flex flex-col gap-1" aria-label="原文已改的译文">
          <h3 class="font-medium text-amber-700">原文已改（{{ staleRows.length }}）</h3>
          <ul class="flex flex-col divide-y divide-slate-100">
            <li
              v-for="row in staleRows"
              :key="row.id"
              data-test="translate-stale-row"
              class="flex flex-col gap-0.5 py-1"
            >
              <p class="break-words text-[11px] text-slate-400">
                原文：{{ row.source }}
              </p>
              <div class="flex items-start gap-2">
                <span class="min-w-0 flex-1 break-words leading-relaxed text-amber-700">
                  {{ row.translation.label }}
                </span>
                <button
                  type="button"
                  data-test="translate-one"
                  class="shrink-0 rounded border border-amber-300 px-1.5 py-0.5 text-[11px] text-amber-800 hover:bg-amber-50 disabled:opacity-40"
                  :disabled="store.translateBusy"
                  title="只重译这一条（后端 node_ids=[这一个]）"
                  @click="retranslate(row.id)"
                >
                  重译这一条
                </button>
              </div>
            </li>
          </ul>
        </section>

        <section v-if="restRows.length" class="flex flex-col gap-1" aria-label="其余译文">
          <h3 class="font-medium text-slate-500">其余译文（{{ restRows.length }}）</h3>
          <ul class="flex flex-col divide-y divide-slate-100">
            <li
              v-for="row in shownRest"
              :key="row.id"
              data-test="translate-row"
              class="flex flex-col gap-0.5 py-1"
            >
              <p class="break-words text-[11px] text-slate-400">原文：{{ row.source }}</p>
              <span class="break-words leading-relaxed text-slate-700">
                {{ row.translation.label }}
              </span>
            </li>
          </ul>
          <button
            v-if="restRows.length > REST_LIMIT"
            type="button"
            class="self-start text-[11px] text-slate-500 hover:text-slate-900"
            @click="restOpen = !restOpen"
          >
            {{ restOpen ? '收起' : `展开全部 ${restRows.length} 条` }}
          </button>
        </section>

        <p
          v-if="!rows.length && !store.translateBusy"
          data-test="translate-empty"
          class="leading-relaxed text-slate-500"
        >
          这条语向下还没有译文。点「翻译」译一次——
          <span class="text-slate-400">没改过的条目以后会被跳过，重译一条不必重翻整张图。</span>
        </p>

        <div class="flex flex-wrap items-center gap-2 pt-1">
          <button
            type="button"
            data-test="translate-force"
            class="rounded border border-slate-200 px-2 py-1 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-40"
            :disabled="store.translateBusy"
            title="连没过期的也重译一遍：模型调用次数 = 当前节点数 / 每批条数，是这里最贵的一个动作"
            @click="forceTranslate"
          >
            全部重译
          </button>
          <button
            type="button"
            data-test="translate-reload"
            class="rounded border border-slate-200 px-2 py-1 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-40"
            :disabled="store.translateBusy"
            title="按后端现在的内容重新算一次 stale（读时算，所以只有重读才知道现在是什么样）"
            @click="store.loadTranslations(lang)"
          >
            重新读一次
          </button>
          <button
            type="button"
            data-test="translate-check-langs"
            class="rounded border border-slate-200 px-2 py-1 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-40"
            :disabled="store.translateBusy"
            title="逐节点语言检测：不花钱、不落库（纯码点统计）"
            @click="checkLanguages"
          >
            看一眼语言
          </button>
        </div>

        <p v-if="detected" data-test="translate-detected" class="text-[11px] text-slate-500">
          检测结果：{{ detected }}
        </p>
      </template>
    </div>
  </section>
</template>
