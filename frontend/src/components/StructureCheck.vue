<script setup lang="ts">
import { computed, ref } from 'vue';

import {
  structureSummaryLine,
  type SuggestionNote,
} from '../mindmap/diagnostics';
import { CHANGE_LIMIT, repairPlanLine } from '../mindmap/repair';
import { useMindMapStore } from '../stores/mindmap';
import { useSourcesStore } from '../stores/sources';
import { useStructureStore } from '../stores/structure';

/**
 * 结构检查面板：诊断逐条 + 候选建议（带「应用 / 忽略」）。
 *
 * ## 它住在右抽屉里，不是一个新浮层
 *
 * 上一轮刚解决掉的是"诊断/建议不许挡住画布"。右抽屉是**覆盖式**的（`absolute` 挂在
 * `<main>` 上，不参与主区 flex 布局），于是它出现与消失时画布宽度一点都没变，也不会
 * 触发一次自动 fitView。再造一个居中浮层或者一条常驻横幅，等于把刚拆掉的东西装回去。
 *
 * ## 渲染规则：按 `code` / `kind` 通用，不硬编码
 *
 * 界面对后端返回的每条诊断只做三件事：取人话标题（`diagnosticLabel`，认不出来就显示
 * 码本身）、取颜色（`diagnosticTone`）、显示 `message`。**没有任何 `if (code === …)`**
 * ——后端加码时这里一行都不用改，用户看到的是 `NEAR_DUPLICATE_BRANCH` 加后端那句
 * 中文。这是这个面板能跟上后端演进的全部机制。
 *
 * ## info 默认折叠
 *
 * `SINGLE_CHILD` 在一棵正常的树上是结构常态（任何链式子结构都命中），一张 43 节点的
 * 图能有十几条。把它们和"同级重名"并排铺开，用户学会的是无视整块面板——那这个功能
 * 就废了。所以：`warn` / `error` 默认展开，info 折进一个写着"不影响使用"的开关里，
 * 状态行上一个数字都不给它（判据在 `structureHint`）。
 *
 * ## 原码默认收起，但随时展开得开
 *
 * 诊断码（`DUPLICATE_LABEL`）是内部标识：已知码已经有中文标题，把它留在卡片正文里
 * 是给写代码的人看的。但它又是排查时唯一能对上后端日志的东西，所以**不删**：每条
 * 卡片收一个「查看原码」，面板底部再给一个总开关一次全露出来。未知码不受影响——
 * 它的标题就是原码本身，藏不掉。
 */
const store = useMindMapStore();
const sources = useSourcesStore();
const check = useStructureStore();

/**
 * 本机导图（游客/离线保存的那张）：id 以 `local-` 开头。
 *
 * 用户反馈：右抽屉四块在本机图上都去问服务端，被 404 打成一片红字「导图不存在」。
 * 这一块同理不发请求，只留一句话说明；与「还没检查过」是两种状态，不能混用同一句。
 */
const isLocalMap = computed(() => store.mapId?.startsWith('local-') === true);

/** info 那一段展开没有。默认收起——理由见文件头。 */
const hintsOpen = ref(false);

/**
 * 一次默认铺开几条。
 *
 * 数字来自实测，不是拍的：库里那张 561 节点的「机器学习的主要方向」跑一次 check 拿到
 * **45 条** `DUPLICATE_LABEL`；跑 suggest 就是 45 条几乎一样的「合并重复」建议。
 * 一次全铺开，抽屉里除了这 45 行什么都看不见，而它们要做的事其实只有一件。
 *
 * 所以两段各有一个上限 + 一条「展开全部 N 条」的出路（`hiddenAttention` /
 * `hiddenSuggestions`）。**上限只是折叠，不是丢弃**：剩下的永远点得到。
 */
const ATTENTION_LIMIT = 6;
const SUGGESTION_LIMIT = 5;

const attentionOpen = ref(false);
const suggestionsOpen = ref(false);

/**
 * 原码显示策略：默认藏起来，能按条展开，也能一下全展开。
 *
 * 已知码有中文标题（`diagnosticLabel`），`DUPLICATE_LABEL` 这种内部码留在卡片正文里
 * 是给写代码的人看的；但它又是排查时唯一能对上后端日志的东西，所以不能删——收进
 * 「查看原码」，再给一个面板级的总开关（排障时一次全露出来，不用逐条点）。
 *
 * 未知码不受影响：它的标题**就是**原码（见 `diagnosticLabel`），藏不掉也不该藏。
 */
const showCodes = ref(false);
const openedCodes = ref<string[]>([]);

function codeVisible(key: string): boolean {
  return showCodes.value || openedCodes.value.includes(key);
}

function toggleCode(key: string): void {
  openedCodes.value = openedCodes.value.includes(key)
    ? openedCodes.value.filter(item => item !== key)
    : [...openedCodes.value, key];
}

const attention = computed(() => check.visibleDiagnostics.filter(item => item.level !== 'info'));
const hints = computed(() => check.visibleDiagnostics.filter(item => item.level === 'info'));

const shownAttention = computed(
  () => (attentionOpen.value ? attention.value : attention.value.slice(0, ATTENTION_LIMIT)),
);
const hiddenAttention = computed(() => attention.value.length - shownAttention.value.length);

const shownSuggestions = computed(
  () => (suggestionsOpen.value
    ? check.visibleSuggestions
    : check.visibleSuggestions.slice(0, SUGGESTION_LIMIT)),
);
const hiddenSuggestions = computed(
  () => check.visibleSuggestions.length - shownSuggestions.value.length,
);

/**
 * 建议的 `evidence` 能不能读。
 *
 * 后端把 `link` 类建议的调试载荷整个塞进 `evidence`（`json.dumps` 后的
 * `{"what":…,"candidates":[…]}`，见 `backend/app/optimization/link.py`），
 * 那是给排查用的，界面上就是一坨花括号。这里只放行**人能读的**那种：
 * 短、且不是 JSON 字面量。长文本也不放——`message` 已经把结论说全了。
 *
 * 注意这层过滤放在组件里而不是 `mindmap/diagnostics.ts`：那层是契约镜像，
 * 只照抄后端字段；"什么该显示给人看"是界面判断。
 */
const EVIDENCE_LIMIT = 120;

function readableEvidence(evidence: string): string {
  const text = (evidence ?? '').trim();
  if (!text) return '';
  // JSON 对象 / 数组开头就是调试载荷，整段不显示。
  if (text.startsWith('{') || text.startsWith('[')) return '';
  if (text.length > EVIDENCE_LIMIT) return '';
  return text;
}

/**
 * 标题行那句摘要。**没有发现时是空串**：正文那一行已经在说「没有发现问题」，
 * 标题上再说一遍就成了同一个面板里说两次同一句话。
 */
const summary = computed(() => {
  const counts = check.counts;
  if (!counts.attention && !counts.suggestions && !counts.hints) return '';
  return structureSummaryLine(counts);
});

/**
 * 收起来时，标题本身就是这块的状态灯（样板 07 的 `.fold--diag`）。
 *
 * 不给 data-state 时标题是普通墨色——"没什么要看的"应该看起来就是普通的；
 * 有要处理的事才染色。只按"要不要人动手"分两档：结构性问题（后端直接报错）
 * 最重，其余（诊断/建议/可自动修复）都是"可以看一眼"。
 */
const diagState = computed<'warn' | 'error' | null>(() => {
  // 本机图不看服务端结论：标题也不染上一张图留下的颜色。
  if (isLocalMap.value) return null;
  if (check.error) return 'error';
  if (attention.value.length || check.visibleSuggestions.length || check.repairableCount > 0) return 'warn';
  return null;
});

/**
 * 按钮文案。
 *
 * 「检查与建议」而不是「检查结构」：这条路径打的是 `/optimization/suggest`，而它
 * 返回的是**三样东西**——结构诊断（`SuggestResponse.diagnostics`，就是 `/check` 的
 * 那一条）、修改建议（dedupe / expand / add_detail）、补关系那一层，带上材料时还有
 * 引用核验。叫「检查结构」只说了第一样，用户点完看到建议列表会以为界面多给了东西。
 *
 * 它也是**唯一**会带材料全文去后端的那条路，所以不是自动的：材料可能上万字，用户
 * 没点的时候不该发。
 */
const runLabel = computed(() => {
  if (check.busy) return '正在检查…';
  if (check.neverRun) return '检查与建议';
  if (check.stale) return '图改过了，重新检查';
  return '重新检查';
});

/**
 * 展开状态。默认收起——与样板 07 的"三块折叠全收"一致：抽屉的头等任务是节点详情，
 * 检查结论是"要不要管"的提示，先给一行，要看再点开。
 *
 * 用 `:open` + `@toggle` 而不是让浏览器自己管：`structure-run` 在标题行上点完要
 * 保持原来的开合状态（用户可能就是在收起状态下点的"跑一次"），受控才能保证这一点。
 */
const panelOpen = ref(false);

/** 跑一趟检查与建议（入口在标题行上，见模板里的 `.stop.prevent`）。 */
function run(): void {
  // 本机导图不发请求：它没有服务端身份，也不做结构检查（见 `isLocalMap`）。
  if (isLocalMap.value) return;
  void check.runFull(sources.readySources);
}

/** 一条建议点了「应用」之后，界面要能指出它做了什么——文案来自 store 的 status。 */
function apply(note: SuggestionNote): void {
  check.applySuggestion(note);
}

function dismiss(key: string): void {
  check.dismiss(key);
}

/**
 * 「补关系」这一层的一句话（`kind="link"`，计划书 3.3.2 那类"这两个分支有因果关系、
 * 建议连一条线"）。
 *
 * 只在**真的跑过但没给建议**时说：有建议时用户看到的是建议本身，再说一句"补关系跑了"
 * 是纯噪音；这次没跑它（`linkStatus === null`，自动路径从不跑）时也什么都不说。
 *
 * 它存在的唯一理由是把"一条都没有"与"根本没跑"分开——link 是唯一可能一条建议都不给
 * 的类型（要挑目标、逐目标一次模型调用），没有这句话时，用户看到空列表面板会以为功能
 * 又没接上。
 *
 * 话必须短：用户反馈原来是后端 `detail` 原文（「补关系这一层问过了：模型认为这几处现在
 * 挂得都对。」），又长又像说明书——「这一层」「问过了」「模型认为」讲的都是过程，用户
 * 只想知道"关系有没有问题"。所以已知状态在界面这一侧换成短句，后端原文不动（它还有别的
 * 消费者，也留作排查依据）；未知状态没有等价短句，仍念 `detail`，不猜。
 */
const LINK_NOTE: Record<string, string> = {
  already_best: '关系都挂得对',
  no_targets: '这张图没有可补关系的分点',
  no_choices: '这几处没有别的挂法',
  no_candidates: '这次没有可用的挂法',
  model_failed: '模型这次没给结果，稍后再检查',
  failed: '这部分出错了，其余建议不受影响',
  disabled: '补关系没启用',
};

const linkNote = computed(() => {
  const status = check.linkStatus;
  if (!status || status.status === 'ok') return '';
  return LINK_NOTE[status.status] ?? status.detail;
});

/** 有没有任何可显示的东西。空面板不渲染——抽屉里多一块"什么都没有"只是噪音。 */
const visible = computed(
  () => isLocalMap.value || check.busy || check.neverRun || check.ran || !!check.error
    || attention.value.length > 0
    || hints.value.length > 0 || check.visibleSuggestions.length > 0,
);

// ---------------------------------------------------------------- 一键修复

/**
 * "可自动修复"那一行：`同级重名 2 处、单子节点 3 处`。
 *
 * 数字与分组来自 `stores/structure.ts::repairablePlan`（判据在 `mindmap/repair.ts`），
 * 这里只负责排版——面板里一个字都不该判"哪个码能修"。
 */
const planLine = computed(() => repairPlanLine(check.repairablePlan));

/** 改完之后逐条说"改了什么"时，默认铺开几条（超出的折起来，不是丢掉）。 */
const changesOpen = ref(false);

const report = computed(() => check.repairReport);
const shownChanges = computed(() => {
  const changes = report.value?.changes ?? [];
  return changesOpen.value ? changes : changes.slice(0, CHANGE_LIMIT);
});
const hiddenChanges = computed(() => (report.value?.changes.length ?? 0) - shownChanges.value.length);

/** 没修的那几条，同类合并成一句：504 条里跳过的 3 条不该铺成三行。 */
const skipLine = computed(() => {
  const groups = new Map<string, number>();
  for (const item of report.value?.skipped ?? []) {
    const label = item.label || '未知';
    groups.set(label, (groups.get(label) ?? 0) + 1);
  }
  return [...groups].map(([label, count]) => `${label} ${count} 处`).join('、');
});

/**
 * 「一键修复」。**只有这里会改图**，而且改完是**一步**撤销。
 *
 * 不自动跑：这份面板在生成落地后会自动出现（那是免费的 `check`），但修复会改用户的
 * 作品。后端也没有自动应用接口——`/optimization/repair` 只交回修好的树。
 */
function repair(): void {
  void check.applyRepair();
}

</script>

<template>
  <!--
    与样板 07 一致：这块是**一条折叠**，收起时只有一行、标题本身当状态灯
    （`.fold--diag` 的 `data-state`）。抽屉里已经有三块内容，这一块再整片铺开
    就是用户抱怨的"密密麻麻"——他的诉求是"先告诉我要不要管"，要看再点开。
  -->
  <details
    v-if="visible"
    data-test="structure-check"
    aria-label="检查与建议"
    class="fold fold--diag"
    :data-state="diagState ?? undefined"
    :open="panelOpen"
    @toggle="panelOpen = ($event.target as HTMLDetailsElement).open"
  >
    <summary>
      <span>检查与建议</span>
      <span v-if="!isLocalMap && check.ran && summary" data-test="structure-summary" class="fold-count">
        · {{ summary }}
      </span>
      <!--
        跑一次的那个按钮放在标题行上：它是这块的**入口**，收起时也得点得到。
        `.stop.prevent` 必须留着——按钮在 `<summary>` 里，不拦的话点它除了发请求
        还会把这块展开/收起一次，看起来像"点了没反应却抖了一下"。
      -->
      <button
        v-if="!isLocalMap"
        type="button"
        data-test="structure-run"
        class="ml-auto shrink-0 rounded border border-line-strong px-2 py-0.5 text-[11px] text-ink-soft hover:bg-hover disabled:opacity-40"
        :disabled="check.busy || !store.content"
        @click.stop.prevent="run"
      >{{ runLabel }}</button>
    </summary>

    <div class="fold-body">
    <p v-if="isLocalMap" data-test="structure-empty" class="leading-relaxed text-ink-mute">
      本机导图不做结构检查。
    </p>
    <!--
      本机图只留上一句：下面那些块读的是 `check` 里的上一张图的结论，本机图上不该
      露面。用 `<template>` 包一层不产生新元素，布局与没有它时一样。
    -->
    <template v-if="!isLocalMap">
    <p v-if="check.neverRun" data-test="structure-empty" class="leading-relaxed text-ink-mute">
      还没检查过。点「检查与建议」跑一次。
    </p>
    <p v-else-if="check.ran && !attention.length && !hints.length && !check.visibleSuggestions.length"
      data-test="structure-clean" class="leading-relaxed text-ink-mute">
      没有发现问题
    </p>

    <!-- 过期：报告说的已经不是眼前这张图。说出来比悄悄重跑好——用户改掉了那个
         重名之后，看到一句"同级重名"而没有这个标记，他会以为界面在说他没改过。
         样式不再画卡片：折叠体里全是小字，一层嵌套卡片只会让"一条一条读"更难。 -->
    <p
      v-if="check.stale && !check.busy"
      data-test="structure-stale"
      class="text-[11px] leading-relaxed text-ink-mute"
    >
      这张图在检查之后又改过，下面的结论可能不准了。
    </p>

    <p v-if="check.error" data-test="structure-error" role="alert"
      class="text-[11px] leading-relaxed text-warn">
      {{ check.error }}
    </p>

    <!--
      可自动修复：后端那三条"修法唯一"的规则（同级重名 / 单子链 / 只有标题的分支）。

      **与下面那串建议是两条路**：建议是"一条建议 → 一个节点的动作"，这里是"三条规则
      跑到不动点 → 整棵树整体替换"。所以它有自己的按钮，不走 `APPLIERS` 那套白名单。
      只有点了才改图；改完按一次 Ctrl+Z 整体退回（粒度是"点了一次"，不是"改了几处"）。

      解释只留一句：这里原本写了三类规则各自的修法，那是后端的规格，不是用户要
      拿来做决定的依据（用户只要知道"点了会改什么、能不能退"）。
    -->
    <div
      v-if="check.repairableCount > 0"
      data-test="repair-block"
      class="flex flex-col gap-1"
    >
      <p class="flex items-center gap-1.5">
        <span class="rounded bg-accent-wash px-1 text-[10px] text-accent-deep">可自动修复</span>
        <span data-test="repair-plan" class="min-w-0 flex-1 break-words leading-relaxed text-ink-soft">
          {{ planLine }}，共 {{ check.repairableCount }} 处
        </span>
      </p>
      <div class="flex items-center gap-2">
        <button
          type="button"
          data-test="repair-apply"
          class="rounded bg-accent-deep px-2 py-0.5 text-[11px] text-white disabled:opacity-40"
          :disabled="check.busy || check.repairing"
          title="一次修到底；改完按一次 Ctrl+Z 就能整体退回"
          @click="repair"
        >{{ check.repairing ? '正在修…' : '一键修复' }}</button>
        <!-- 说清"点了会怎样"：步骤数在点之前是从诊断数来的，点之后以后端为准。 -->
        <span class="text-[11px] text-ink-mute">改完可整体撤销</span>
      </div>
    </div>

    <!-- 修完之后：改了什么（逐条，可展开）、没修什么（原因）、怎么反悔。 -->
    <div
      v-if="report"
      data-test="repair-report"
      class="flex flex-col gap-1"
    >
      <p class="flex items-center gap-1.5">
        <span class="rounded bg-accent-wash px-1 text-[10px] text-accent-deep">已修复</span>
        <span data-test="repair-summary" class="min-w-0 flex-1 break-words leading-relaxed text-ink-soft">
          {{ report.summary || `改了 ${report.steps} 处` }}
        </span>
      </p>
      <!-- 树在那之后又变过：这份清单说的是修复当时那一棵。说起来比悄悄留着准确。 -->
      <p
        v-if="!check.repairReportCurrent"
        data-test="repair-report-stale"
        class="leading-relaxed text-[11px] text-warn"
      >这张图在修复之后又改过（或者撤销了），下面这份清单说的是修复当时那一棵。</p>
      <ul v-if="shownChanges.length" data-test="repair-changes" class="flex flex-col gap-0.5">
        <li
          v-for="(item, index) in shownChanges"
          :key="index"
          data-test="repair-change"
          class="flex flex-wrap items-baseline gap-x-1 break-words text-[11px] leading-relaxed text-ink-soft"
        >
          <span class="rounded bg-hover px-1 text-[10px] text-ink-mute">{{ item.label }}</span>
          <span class="min-w-0 flex-1">{{ item.message }}</span>
        </li>
      </ul>
      <button
        v-if="hiddenChanges > 0 || changesOpen"
        type="button"
        data-test="repair-changes-expand"
        class="self-start text-[11px] text-ink-mute underline decoration-dotted underline-offset-2 hover:text-ink"
        :aria-expanded="changesOpen"
        @click="changesOpen = !changesOpen"
      >{{ changesOpen ? '收起改动' : `展开全部 ${report.changes.length} 处改动（还有 ${hiddenChanges} 处）` }}</button>
      <!-- 没修的那几条必须说出来：静默跳过会让"点了一键修复却没变"变成查不出来的状态。 -->
      <p v-if="report.skipped.length" data-test="repair-skipped" class="leading-relaxed text-[11px] text-warn">
        有 {{ report.skipped.length }} 处没修（{{ skipLine }}）。
      </p>
      <p class="leading-relaxed text-[11px] text-ink-mute">
        按一次 Ctrl+Z 回到修复之前。
      </p>
    </div>

    <!-- 建议：**只有点了「应用」才改图**，而且走的是 store 的编辑路径（可撤销）。 -->
    <ul v-if="shownSuggestions.length" class="flex flex-col gap-1">
      <li
        v-for="note in shownSuggestions"
        :key="note.key"
        data-test="suggestion-item"
        class="diag"
      >
        <span class="bar" aria-hidden="true"></span>
        <div class="min-w-0 flex-1">
          <p class="flex flex-wrap items-baseline gap-x-1.5">
            <!-- 徽标写 kind 的人话；未知 kind 显示原 kind（同诊断码的规则）。 -->
            <span
              data-test="suggestion-kind"
              class="rounded bg-hover px-1 text-[10px] text-ink-mute"
            >{{ note.kindLabel }}</span>
            <span class="min-w-0 flex-1 break-words leading-relaxed text-ink-soft">{{ note.message }}</span>
          </p>
          <!--
            这里原来直接打 `依据：{{ note.evidence }}`。`link` 类建议的 evidence 是后端
            整段 `json.dumps`（what / line / candidates / history…），界面上就是一大坨
            花括号——那是调试载荷，不是给用户看的东西，人话后端已经写进 `message` 了。
            非 JSON 的 evidence（引文、节点 id）仍然照原样显示：那些是能读的。
          -->
          <p v-if="readableEvidence(note.evidence)" class="mt-0.5 break-words text-[11px] text-ink-mute">
            {{ readableEvidence(note.evidence) }}
          </p>
          <div class="mt-1 flex items-center gap-2">
            <button
              v-if="note.applicable"
              type="button"
              data-test="suggestion-apply"
              class="rounded bg-ink px-2 py-0.5 text-[11px] text-white disabled:opacity-40"
              :disabled="check.busy"
              title="按这条建议改图；改完可以 Ctrl+Z 撤销"
              @click="apply(note)"
            >应用</button>
            <button
              type="button"
              data-test="suggestion-dismiss"
              class="rounded border border-line-strong bg-white px-2 py-0.5 text-[11px] text-ink-soft hover:bg-hover"
              title="这次会话里不再显示这条"
              @click="dismiss(note.key)"
            >忽略</button>
            <!-- 没有应用动作时**不给灰按钮**：灰着会让人一直去试它。给一句原因。 -->
            <span v-if="!note.applicable" data-test="suggestion-blocked" class="text-[11px] text-ink-mute">
              {{ note.blockedReason }}
            </span>
          </div>
        </div>
      </li>
    </ul>

    <!-- 折叠之后必须留一条**能走到全部**的路：只写"还有 N 条"等于把后面那几条锁起来。 -->
    <button
      v-if="hiddenSuggestions > 0 || suggestionsOpen"
      type="button"
      data-test="suggestion-expand"
      class="self-start text-[11px] text-ink-mute underline decoration-dotted underline-offset-2 hover:text-ink"
      :aria-expanded="suggestionsOpen"
      @click="suggestionsOpen = !suggestionsOpen"
    >{{ suggestionsOpen ? '收起建议' : `展开全部 ${check.visibleSuggestions.length} 条建议（还有 ${hiddenSuggestions} 条）` }}</button>

    <!-- 「补关系」这一层：跑了但没给建议时，说清是哪一环停的（见 `linkNote`）。
         不再加「补关系：」前缀：短句本身已经把自己说清（「关系都挂得对」），
         兜底走 `detail` 时后端原文也常以「补关系这一层…」开头，加前缀只会重复。 -->
    <p
      v-if="linkNote"
      data-test="link-note"
      class="text-[11px] leading-relaxed text-ink-mute"
    >{{ linkNote }}</p>

    <!--
      诊断：warn / error 直接铺开（默认上限 6 条，其余给一条出路）。
      一条一行、左侧 2px 色条，**不画卡片**——样板 07 的原话是"卡片会让 6 条读起来像
      6 个待办"，它们只是同一份检查里的几条结论。
    -->
    <ul v-if="shownAttention.length" data-test="diagnostic-list" class="flex flex-col">
      <li
        v-for="note in shownAttention"
        :key="note.key"
        data-test="diagnostic-item"
        class="diag"
        :data-tone="note.tone === 'slate' ? undefined : note.tone"
      >
        <span class="bar" aria-hidden="true"></span>
        <div class="min-w-0 flex-1">
          <p class="flex items-baseline gap-1.5">
            <span class="min-w-0 flex-1 break-words leading-relaxed text-ink-soft">
              <span class="text-ink-mute">{{ note.label }}</span>
              {{ note.message }}
            </span>
            <button
              type="button"
              data-test="diagnostic-dismiss"
              class="shrink-0 text-[11px] text-ink-mute hover:text-ink"
              title="这次会话里不再显示这条"
              @click="dismiss(note.key)"
            >忽略</button>
          </p>
        <!--
          原码默认收起：已知码已经有中文标题，`DUPLICATE_LABEL` 这种内部码留在正文里
          是给写代码的人看的。但它又是排查时唯一能对上后端日志的东西，所以不能删——
          收进「查看原码」，并用面板级的总开关（`showCodes`）一次全露出来。
          未知码不受影响：它的标题**就是**原码（`diagnosticLabel` 的 `?? code`）。
        -->
        <p class="mt-0.5 flex flex-wrap items-baseline gap-x-1 break-words text-[10px] text-ink-mute">
          <code v-if="codeVisible(note.key)" data-test="diagnostic-code">{{ note.code || '（无码）' }}</code>
          <!-- 单条开关在总开关打开时就不出现了：那时"收起"归总开关管，两条路互不打架。 -->
          <button
            v-if="!showCodes"
            type="button"
            data-test="diagnostic-code-toggle"
            class="underline decoration-dotted underline-offset-2 hover:text-ink"
            :title="`原码：${note.code || '（无码）'}`"
            :aria-expanded="codeVisible(note.key)"
            @click="toggleCode(note.key)"
          >{{ codeVisible(note.key) ? '收起原码' : '查看原码' }}</button>
          <!--
            这里原来还有一句 `依据：{{ note.evidence }}`。诊断的 evidence 是节点 id /
            引文原文，属于"从来历追到后端日志"的排查材料，不是在读结论时要看的字；
            它已经能从「查看原码」那条路走（原码本身就把范围指到了具体规则）。
          -->
        </p>
        </div>
      </li>
    </ul>

    <button
      v-if="hiddenAttention > 0 || attentionOpen"
      type="button"
      data-test="diagnostic-expand"
      class="self-start text-[11px] text-ink-mute underline decoration-dotted underline-offset-2 hover:text-ink"
      :aria-expanded="attentionOpen"
      @click="attentionOpen = !attentionOpen"
    >{{ attentionOpen ? '收起诊断' : `展开全部 ${attention.length} 条诊断（还有 ${hiddenAttention} 条）` }}</button>

    <!--
      info：结构常态，默认收起。
      「不影响使用」这句不是安慰——它说清了这一堆为什么被折起来，否则收起这件事
      看起来就是"还有东西没给我看"。
    -->
    <div v-if="hints.length" data-test="diagnostic-hints">
      <button
        type="button"
        data-test="diagnostic-hints-toggle"
        class="text-[11px] text-ink-mute underline decoration-dotted underline-offset-2 hover:text-ink"
        :aria-expanded="hintsOpen"
        @click="hintsOpen = !hintsOpen"
      >{{ hintsOpen ? '收起提示' : `展开 ${hints.length} 条提示（结构常态，不影响使用）` }}</button>
      <ul v-if="hintsOpen" class="mt-1 flex flex-col">
        <li
          v-for="note in hints"
          :key="note.key"
          data-test="diagnostic-hint-item"
          class="diag"
        >
          <span class="bar" aria-hidden="true"></span>
          <div class="min-w-0 flex-1">
            <span class="mr-1 text-ink-mute">{{ note.label }}</span>
            <span class="break-words">{{ note.message }}</span>
            <code
              v-if="codeVisible(note.key)"
              data-test="diagnostic-hint-code"
              class="ml-1 text-[10px] text-ink-mute"
            >{{ note.code || '（无码）' }}</code>
            <button
              v-else-if="!showCodes"
              type="button"
              data-test="diagnostic-hint-code-toggle"
              class="ml-1 text-[10px] text-ink-mute underline decoration-dotted underline-offset-2 hover:text-ink"
              :title="`原码：${note.code || '（无码）'}`"
              @click="toggleCode(note.key)"
            >查看原码</button>
          </div>
        </li>
      </ul>
    </div>

    <!--
      原码总开关：排查时一次全露出来，不用逐条点。放在最底下，正常使用时它不挡路；
      没有诊断时整块不渲染。
    -->
    <button
      v-if="attention.length || hints.length"
      type="button"
      data-test="diagnostic-code-all"
      class="self-start text-[11px] text-ink-mute underline decoration-dotted underline-offset-2 hover:text-ink"
      :aria-pressed="showCodes"
      @click="showCodes = !showCodes"
    >{{ showCodes ? '隐藏原码' : '显示原码' }}</button>
    </template>
    </div>
  </details>
</template>
