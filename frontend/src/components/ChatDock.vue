<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';

import { Globe, ListChecks, Network, Paperclip, SlidersHorizontal } from '@lucide/vue';

import ComposerBox from './composer/ComposerBox.vue';
import type { DockMetrics } from './dock-clearance';
import MaterialPanel from './MaterialPanel.vue';
import VoicePress from './VoicePress.vue';
import { FILE_ACCEPT, mergedCharCount, SHORT_MATERIAL_CHARS, materialTitle, SOURCE_LABELS, sourceWarning } from '../sources/input';
import { INITIAL_STATUS, useMindMapStore } from '../stores/mindmap';
import { useChatStore } from '../stores/chat';
import { useGenerationOptions, DIAGRAM_TYPE_OPTIONS, THINKING_MODEL_OPTIONS } from '../stores/options';
import { usePrefsStore, DIAGRAM_PREF_KEY, EXTERNAL_SEARCH_PREF_KEY, GRAPH_INGEST_PREF_KEY, THINKING_PREF_KEY } from '../stores/prefs';
import { SETTING_SOURCE_PUBLIC, useSettingsStore } from '../stores/settings';
import { useSourcesStore } from '../stores/sources';
import { useStructureStore } from '../stores/structure';
import type { DiagramTypeChoice, SourceKind } from '../api/types';
import { agentDetailVisible, diagnosticCount, diagnosticsHint } from '../mindmap/run-status';
import { runStepLine } from '../mindmap/run-step';
import { structureHint } from '../mindmap/diagnostics';

/**
 * 底部对话框：**唯一**说一句话的地方。
 *
 * 它接管了原来"画布右上角那个框"的全部职责（输入、拆解方式、图型、联网检索、提交），
 * 并且把状态机显式化了——这是这一版的核心交互：
 *
 *   空闲      完整对话框（缩略图 + 输入 + 按钮行）
 *   生成中    **同一张卡片**（输入框只读、顶沿扫光 + 思考标签、提示行变进度）
 *   生成完    淡出，只剩画布 + 悬浮球（结果进消息流）
 *   选中节点  节点旁浮出小工具条；点「改」把对话框叫回来并预填
 *   语音      输入框换成「按住说话」，右侧图标变 ⌨
 *
 * **为什么"生成完就淡出"要留三条刹车**（`shouldKeep`）：输入框里还有没发出去的字、
 * 这次失败了、或者画布上根本还没有图——这三种时候把对话框收走，用户下一步就不知道
 * 该点哪儿了。前两种是"他要接着改"，第三种是"他还什么都没做"。只有"成功且有图"
 * 那一种才真的只剩画布。
 */

const store = useMindMapStore();
const sources = useSourcesStore();
const options = useGenerationOptions();
const prefs = usePrefsStore();
const chat = useChatStore();
const structure = useStructureStore();
const settingsStore = useSettingsStore();

const emit = defineEmits<{
  detail: [];
  submit: [goal: string];
  /**
   * 坞这一刻在屏幕上的位置：高度让位量 + 卡片左右缘。
   *
   * 三个数一起报（而不是只报高度）是因为**要不要让位**与**让多少**是两个问题：
   * 宽屏下卡片只占中间一段，角落浮层与它不相交，就不该被抬；窄屏下相交了才抬。
   * 只报高度会让消费方只能无条件抬，宽屏上就成了"飘在半空"。
   * `null` = 这一刻没有可见的坞（欢迎页、淡出之后）。
   */
  dock: [dock: DockMetrics | null];
  /**
   * 一次性提示（左下角 ToastStack）。坞自己不持有 toast 队列——那套数组、计时器与
   * `ToastStack` 的接线全在 `AppView`（`flash`），这里只把"有一句话要弹"报上去，
   * 由父层走同一条出口，避免两套提示样式。
   */
  notice: [kind: 'ok' | 'error', text: string];
}>();

/**
 * 摆放方式。默认 `dock`：贴视口底部、`absolute`（工作页）。
 *
 * 欢迎页必须有 `inline`：那一屏的组合器在**文档流里**（垂直居中的卡片位），
 * 而 `absolute` 会把它从流里摘出去、锚到最近的一个定位祖先上——那里最近的正是
 * `.welcome`（整屏），于是卡片会跑到屏幕最底下，正好与"居中"相反。
 *
 * 两种形态共用同一个组件是"下沉无缝"的前提（见 `WelcomeView` 的文件头），
 * 所以这里只换外层的定位类，里面一个字节不变。
 */
const props = defineProps<{ inline?: boolean; minimal?: boolean }>();

/** 生成成功之后停多久再淡出。2 秒够看清"已落到画布"，又不至于一直挡着画布底部。 */
const FADE_DELAY_MS = 2000;

type IntentState = 'create' | 'edit-all' | 'edit-selected';

// ---------------------------------------------------------------- 输入

const intentText = ref('');
const stickyDiagram = ref(false);
const stickyThinking = ref(false);

/**
 * 偏好 → 预填。`prefs.defaults` 一变就重新填（面板里改一条，下拉跟着变）。
 *
 * `applyDefaults` 内部只填"用户没手动改过"的那两个——用户刚选过的值是他的意图，
 * 不能被一条偏好顶回去。`prefs.load()` 在 `App.onMounted` 里发起，这里跟着它的结果填。
 */
watch(() => prefs.defaults, defaults => options.applyDefaults(defaults),
  { immediate: true, deep: true });

/**
 * 「以后都这样」写进偏好。
 *
 * 必须在**发请求之前**完成：这一次请求的 `prefs_applied` 要能记上它，否则用户刚勾完
 * 就看到面板上写着"尚未生效"。
 */
async function syncStickyPrefs(): Promise<void> {
  const writes: Promise<boolean>[] = [];
  if (stickyThinking.value) {
    writes.push(prefs.save(THINKING_PREF_KEY, options.thinkingModel));
  }
  if (stickyDiagram.value && options.diagramType !== 'auto') {
    writes.push(prefs.save(DIAGRAM_PREF_KEY, options.diagramType));
  }
  if (!writes.length) return;
  await Promise.all(writes);
  stickyThinking.value = false;
  stickyDiagram.value = false;
  // `forget()` + `applyDefaults()` 这两步不能省：不调的话，用户手动选了流程图、勾了
  // "以后都这样"，而 `prefilled` 还是 false——这次生成的 `prefs_applied` 就是空的，
  // 面板上那条偏好显示"尚未生效"，明明它刚刚生效过。顺序是"先写、再让选项回到
  // 跟随偏好、最后算 appliedKeys"。
  //
  // 只在**真的写了**的时候做：没有勾选时这一步会清掉 `touched`，把用户刚刚手选的
  // 图型顶回偏好值——"用户显式选了之后偏好不再覆盖"那条性质就是这么坏的。
  options.forget();
  options.applyDefaults(prefs.defaults);
}

const intentState = computed<IntentState>(() => {
  if (!store.content) return 'create';
  return store.selectedIds.length ? 'edit-selected' : 'edit-all';
});

/**
 * 选区大小。只认 `content` 里真实存在的节点：`selectedIds` 可能残留着上一次的
 * 选中，而那时树已经换了一张——徽标说"已选 3 个"、请求里却是空，用户没法察觉。
 */
const selectionCount = computed(() => (store.content ? store.selectedIds.length : 0));

/** 材料那边的闸门（解析中、有失败项、超长）。没有材料时它是空串——材料是可选的。 */
const materialProblem = computed(() => sources.materialProblem);

/** 只给材料、不给主题时的备选主题。判据在 `materialTitle` 里，这里只取结果。 */
const materialTopicChoice = computed(() => materialTitle(sources.readySources));

const runBlocked = computed(() => store.busy || store.agentRunning);
const typed = computed(() => intentText.value.trim());

/**
 * 这次点下去会发什么；空串 = 还发不出去（按钮禁用，原因写在下面那行提示里）。
 *
 * 「只给材料」的那条路在这里落地：`mindmap_generate_deep` 只需要一个 topic 字符串，
 * 而模型看不见文件名，所以标题必须**写进 goal** 才真的算"用了它当主题"。
 */
const submitGoal = computed(() => {
  if (typed.value) return typed.value;
  if (intentState.value !== 'create') return '';
  const topic = materialTopicChoice.value.topic;
  return topic ? `用材料标题「${topic}」当主题，把材料整理成导图` : '';
});

const canSubmit = computed(() => {
  if (runBlocked.value || !submitGoal.value) return false;
  // 材料没准备好时**任何**一处入口都不发：编辑请求照样带 `sources`，正在解析或解析
  // 失败的那几份会被请求体静默漏掉（用户看到的是"改了，但新材料没算进去"）。
  // 这条闸门以前只挂在新建那条路上，改图那条提前 return true 把它跳过去了。
  if (materialProblem.value || sources.recording) return false;
  return true;
});

/** 材料够长到"这次一定不走外部检索"没有。 */
const materialLongEnough = computed(
  () => mergedCharCount(sources.readySources) >= SHORT_MATERIAL_CHARS,
);

/**
 * 这个开关**这一次**真的会起作用：新建、且材料不够长。
 *
 * 只用来算 `prefs_applied`（写了偏好却没走这条路，不能记成"上次生效"）。
 * **不拿它决定按钮可不可点**：开关写的是偏好，此刻点了也是给以后用的。早先把它
 * 绑成 `:disabled`，于是改图或带材料时那颗胶囊是死的——用户的原话是"智能
 * 搜索点击后无法启用"，它看起来就是坏了。
 */
const externalSearchApplies = computed(
  () => intentState.value === 'create' && !materialLongEnough.value,
);

/**
 * 勾选即落库。写失败时把勾**拨回去**：`:checked` 绑的是 store，而 store 没变就等于
 * 绑定的值没变、Vue 不会重渲染这个 prop——不手动复原的话，界面上显示"已关闭"、
 * 后端还是"开"，下一次生成照样联网。
 */
async function toggleExternalSearch(next: boolean, event: Event): Promise<void> {
  if (await prefs.save(EXTERNAL_SEARCH_PREF_KEY, next ? 'true' : 'false')) return;
  (event.target as HTMLInputElement).checked = prefs.externalSearchEnabled;
}

/**
 * 图谱构建这一次会怎么走。判据与文案只有这一份（渲染点是胶囊的 `title`——
 * 联网检索那句有两处是因为它有"这次生不生效"的区分，图谱没有那个分支），
 * 与 `externalSearchState` 同一条规矩。
 *
 * 它压在联网检索之下：入图吃的材料来自外部检索（`_intake` 里 `external` 非 None
 * 才有这一步），所以"智能搜索关着"是排在开关之前的一个态——否则用户关了搜索、
 * 开着图谱，看到的却是"会入图"。
 */
type GraphState = {
  kind: 'edit' | 'no-search' | 'search-off' | 'deploy-off' | 'off' | 'on';
  line: string;
};

const graphIngestState = computed<GraphState>(() => {
  if (intentState.value !== 'create') {
    return { kind: 'edit', line: '这次是改图，不入图' };
  }
  if (materialLongEnough.value) {
    // 排在开关之前，与 `externalSearchState` 同一条次序：材料够长时这一轮根本
    // 不做外部检索，入图也就没有任何材料可吃——说"已关闭"会把原因指到开关上。
    return { kind: 'no-search', line: '材料够长，这次不联网检索，也就没有材料可入图' };
  }
  if (!prefs.externalSearchEnabled) {
    return { kind: 'search-off', line: '「智能搜索」关着时没有材料可入图' };
  }
  if (prefs.graphIngestDeployEnabled === false) {
    // 部署闸（`MINDMAP_GRAPH_INGEST`）关着：偏好开着也什么都不发生。这一句必须
    // 存在——原来是把它画成"已开启"，用户勾着绿色、等十几秒、什么也没多出来。
    // 点亮与否读 `graphIngestAvailable`，与这句话是同一个判据。
    return { kind: 'deploy-off', line: '这台机器没有开图谱：勾上也不会入图（由部署方控制）' };
  }
  if (!prefs.graphIngestEnabled) {
    return { kind: 'off', line: '已关闭：检索材料不进图谱' };
  }
  return { kind: 'on', line: '检索材料会收进图谱（约 17 秒），骨架更能贴着材料' };
});

const graphIngestHint = computed(() => graphIngestState.value.line);

async function toggleGraphIngest(next: boolean, event: Event): Promise<void> {
  if (await prefs.save(GRAPH_INGEST_PREF_KEY, next ? 'true' : 'false')) return;
  (event.target as HTMLInputElement).checked = prefs.graphIngestEnabled;
}

/**
 * 材料缩略块左边那个小徽标的形状：有品牌图标的（图片 / 语音）用遮罩图标，
 * 其余（文本 / 文档 / 网页 / 论文）用两三个字的缩写——给它们各造一个图标，
 * 认起来比字还慢。
 */
function chipIcon(kind: SourceKind): string | null {
  if (kind === 'image') return 'ico-image';
  if (kind === 'audio') return 'ico-mic';
  return null;
}

/** 徽标底色：只有文件类（文档 / 论文 / 网页 / Markdown）用淡底，文本类不抢眼。 */
function chipKindClass(kind: SourceKind): string {
  return chipIcon(kind) ? '' : 'is-text';
}

/** 这一次运行**实际带着哪些偏好**（与 `stores/options.ts` 同一口径，多两条开关）。 */
function appliedKeys(): string[] {
  const keys = options.appliedKeys();
  if (externalSearchApplies.value && prefs.value(EXTERNAL_SEARCH_PREF_KEY) !== null) {
    keys.push(`${EXTERNAL_SEARCH_PREF_KEY}=${prefs.externalSearchEnabled ? 'true' : 'false'}`);
  }
  // 入图压在联网检索之下：检索没走，图谱偏好谈不上"生效"。
  if (externalSearchApplies.value && prefs.value(GRAPH_INGEST_PREF_KEY) !== null) {
    keys.push(`${GRAPH_INGEST_PREF_KEY}=${prefs.graphIngestEnabled ? 'true' : 'false'}`);
  }
  return keys;
}

const wantedIntent = computed<'create' | 'edit'>(
  () => (intentState.value === 'create' ? 'create' : 'edit'),
);

const intentButton = computed(() => {
  // 只认**这一个入口**发起的那一轮：展开在跑的时候，「改这张图」不该显示「改中…」。
  const busyHere = store.agentRunning && store.runIntent === wantedIntent.value;
  if (busyHere) return wantedIntent.value === 'create' ? '生成中…' : '改中…';
  if (intentState.value === 'create') return '生成导图';
  if (intentState.value === 'edit-all') return '改这张图';
  return selectionCount.value === 1 ? '改这个节点' : `改这 ${selectionCount.value} 个节点`;
});

const intentPlaceholder = computed(() => {
  // 欢迎页的占位文案是**邀请**，不是工作页那种"发消息或写一个主题…"的指令：
  // 这一屏没有上一条消息可"发"，也没有既有的图要"改"。
  if (props.minimal && intentState.value === 'create') return '把你想弄清楚的事写在这儿…';
  if (intentState.value === 'create') return '发消息或写一个主题…';
  if (intentState.value === 'edit-all') return '说说你想怎么改';
  return selectionCount.value === 1 ? '改选中的这个节点…' : `改选中的这 ${selectionCount.value} 个节点…`;
});

/**
 * 「拆解方式与图型」那一层开没开。
 *
 * 它原来是一段常驻的 `<details>`，一张卡片里多占两三行，而它默认收起时那行摘要
 * 既是标题又是开关，读起来像"这里还有一堆东西"。现在收成按钮行里的一颗胶囊，
 * 点开才在卡片上方浮出一层——**它不改卡片高度**，因此不会把提交按钮顶走。
 *
 * 用 `v-show` 而不是 `v-if`：关着的时候那两个 `<select>` 仍在 DOM 里，只是
 * `display: none`（浏览器把它整棵子树从可访问性树和无障碍 Tab 序列里摘掉，效果
 * 与不渲染相同），但**上一轮的选择不会因为收起而丢**，`wrapper.get('#diagram-type')`
 * 这类"按 id 取当前值"的读法也不用先点开。整块仍由 `intentState === 'create'`
 * 决定在不在：编辑路径不消费这两个值，那边连 DOM 都不进。
 */
const optionsOpen = ref(false);

/**
 * 触发胶囊上显示的那几个字。
 *
 * 不写「选项」两个字的理由：一颗只说"这里有东西"的按钮，等于把发现成本留给用户；
 * 而"通用 · 自动判断"直接答了"我现在按什么拆、画成什么"，点开是去改它。
 * 两个 label 都来自 `stores/options.ts`（`thinkingLabel` / `diagramLabel`），
 * 与浮层里那两个 `<select>` 读的是同一份，不会各说各的。
 */
const optionsChipLabel = computed(() => `${options.thinkingLabel} · ${options.diagramLabel}`);

/** 收起那一层。提交、跑起来、切到编辑态都要收——它只是这一次的旋钮。 */
function closeOptions(): void {
  optionsOpen.value = false;
}

/** 点卡片外面 / 按 Esc 收起。按钮自己 toggle，所以这两个入口都不用在内部再判。 */
function onDocumentPointerDown(event: PointerEvent): void {
  if (!optionsOpen.value) return;
  const target = event.target as HTMLElement | null;
  if (target?.closest('[data-test="composer-options-panel"]') || target?.closest('[data-test="composer-options"]')) {
    return;
  }
  closeOptions();
}

function onDocumentKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && optionsOpen.value) closeOptions();
}

const selectionLabel = computed(
  () => (selectionCount.value > 0 ? `已选 ${selectionCount.value} 个节点` : ''),
);

/**
 * 按钮灰着时**悬停**给出的原因（`submitTitle`）。
 *
 * 它以前同时还是版面上的一整行说明：空闲时说"写一个主题，或者添加材料。"、说
 * "会带上这里附的材料一起生成。会先联网搜一轮，资料会变成能点回原文的引用（约
 * 4 秒）"。用户对那一行的原话是"把可能出现在这里的说明全部删掉"——提交按钮、
 * 主题框的占位符、材料芯片已经把这一屏要说的说完了，剩下的都是复述。
 *
 * 留在 `:title` 里是因为**灰按钮需要一句"为什么"**，而 tooltip 不出现在版面上：
 * 不悬停的人看到的是一张干净的卡片，悬停的人得到原因。
 */
const intentHint = computed(() => {
  if (runBlocked.value) {
    return store.agentRunning ? '正在跑，等这一次结束。' : '正在生成，等这一次跑完再改。';
  }
  // 材料那道闸门对**改图**同样成立（见 `canSubmit`）：灰按钮的 tooltip 必须说原因，
  // 否则改图时鼠标停上去得到的还是按钮名。
  if (sources.recording) return '正在录音：先松开「按住说话」，再提交。';
  if (materialProblem.value) return materialProblem.value;
  if (pastedMaterial.value && !typed.value) {
    // **粘贴进来的正文没有文件名**，`materialTitle` 从它身上抽不出主题，所以
    // 「不写主题」这条路在这一支上走不通——后端 `AgentRunRequest.goal` 是
    // `min_length=1`，空 goal 会在开流之前被 422 拒掉。
    return '正文已经当材料了，但它没有标题：写一句主题才能生成（比如「会议纪要」）。';
  }
  if (intentState.value === 'create') {
    if (typed.value) return '生成导图';
    if (materialTopicChoice.value.topic) {
      return `没写主题：用材料标题「${materialTopicChoice.value.topic}」当中心主题。`;
    }
    return materialTopicChoice.value.reason
      ? `${materialTopicChoice.value.reason}——写一个主题，或者换一份标题像样的材料。`
      : '写一个主题，或者添加材料。';
  }
  if (intentState.value === 'edit-all') return '先在画布上选中节点，或直接描述要改哪里。';
  return selectionCount.value === 1
    ? '优先改这个节点及其子分支。'
    : `优先改这 ${selectionCount.value} 个节点及其子分支。`;
});


/**
 * 悬停提示：**能用就说这次会做什么，不能用就说差什么才能点。**
 *
 * 曾经这里只有按钮名（`:title="intentButton"`），于是灰按钮悬停得到的还是"生成导图"
 * ——同一个词，什么也没解释。验收记录 §四.1 的现场就是它：材料已就绪、主题空，
 * 按钮灰着，用户找不出缺哪一样（手册还写着"主题可以不写"）。
 */
const submitTitle = computed(() => (canSubmit.value ? intentButton.value : intentHint.value));

/** 状态行只在"有一件事要讲"时出现。 */
const showStatus = computed(() => store.status !== INITIAL_STATUS);

/**
 * 「深度思考」：**就是**模型设置里那个「思考强度」。
 *
 * 早先它是组件里的一个 `ref(false)`：一次性的选择，用完不复位。问题不在"一次性"，
 * 而在它**和设置面板各说各的**——同一个概念（这次想不想让它多想）在两处各存一份，
 * 于是面板里把强度调到「关闭」，按钮还是亮的；按钮点亮，面板还写着「沿用服务商默认」。
 * 用户看到的是"这两个开关互不相干"，而它们本该是同一个旋钮的两个面。
 *
 * 现在只留一个来源：`settings.reasoning_effort`。
 *
 *   - `off`            → 关
 *   - 其它档位 / 未设置 → 开（**默认开**，与"档位默认 low"是同一句话）
 *
 * 「未设置」也算开：那表示没人在面板里表过态，默认该是它有用的那一档。反过来把
 * 空值读成"关"，等于把"没表态"偷偷当成"关掉了"——用户从没关过，按钮却是灰的。
 */
const effortWord = computed(() => (settingsStore.settings?.reasoning_effort ?? '').trim());
const deepThinking = computed(() => effortWord.value !== 'off');

/**
 * 免费模式：这次生成借的是**本站的公共密钥**（`api_key_source === 'public'`）。
 *
 * 判据只用这一条：早先还看 `model_source === 'free'`，但那个来源已废除——后端不再
 * 做"免费模型发现/替换"，借用者的模型名与思考强度都钉死为本站共享配置。密钥来源
 * 才是"这次要不要扣部署方的次数"的真正载体（见 `stores/settings.ts` 的
 * `SETTING_SOURCE_PUBLIC`）。
 */
const freeMode = computed(
  () => settingsStore.settings?.api_key_source === SETTING_SOURCE_PUBLIC,
);

/**
 * 点一下要写进去的档位。
 *
 * 开启写 `low` 而不是"保持原档位"：按钮只回答"开不开"，具体多深由面板那个下拉决定。
 * 若当前是 `medium` 而被关掉过，再开时回到 `low` 是**可以预期**的默认值；保持或记住
 * 上一次的档位需要再存一个地方，而那正是这次要消掉的东西。
 *
 * 档位表可能被部署方改成不含 `low` 的自定义列表，那时写 `low` 会被后端 400
 * （`settings_effort_invalid`）。所以取"列表里第一个不是 off 的档位"兜底。
 */
const deepOnWord = computed(() => {
  const words = settingsStore.settings?.reasoning_effort_options ?? [];
  const open = words.filter(word => word && word !== 'off');
  return open.includes('low') ? 'low' : (open[0] ?? 'low');
});

/**
 * 切换。写库而不是只改本地：下一次打开页面、另一个标签页、以及生成请求，
 * 读的都是同一处。失败时 `settings` 不变，按钮就停在原处——不谎报"已切换"。
 *
 * 免费模式挡在写库之前：借公共密钥的人对档位**没有任何表决权**（后端把思考强度
 * 钉死为本站共享配置，写下去也不会生效），产品决定这一档关不掉深度思考。所以点击
 * 只弹一句提示就返回——不写库、不发请求。历史 bug 形态正是"点了没任何反馈"：
 * 请求发出去被后端忽略，按钮永远亮着，用户不知道为什么。
 */
async function toggleDeepThinking(): Promise<void> {
  if (runBlocked.value) return;
  if (freeMode.value) {
    // `error` 不是说"出故障了"，是说"这次点击没有生效"：alert 角色让读屏立即播报，
    // 文案按产品口径固定。
    emit('notice', 'error', '免费模式下无法关闭深度思考');
    return;
  }
  await settingsStore.save({
    clear_api_key: false,
    reasoning_effort: deepThinking.value ? 'off' : deepOnWord.value,
  });
}

/**
 * 材料没有"面板"，只有一条缩略图行 + 回形针。**这里是那条行的全部入口。**
 *
 * 早先它是一块挂在卡片下面、能长到视口 60% 的下拉（粘贴正文 / 上传文件 / 录音添加 /
 * 来源列表四件事挤在里面）。样板里没有这块：材料在框里是一个 chip、上传是回形针、
 * 录音是麦克风，而"管理这份材料"就是 chip 上的 ✕。面板把这三件事各做了一遍，还顺手
 * 挡掉了半张画布——所以整块删掉，能力一条不减地并回回形针与缩略 chip。
 *
 * `fileInput` 必须**常驻 DOM**：它现在是回形针唯一的下游，挂进任何 `v-if` / `v-show`
 * 包起来的分支，那些分支不成立时点回形针就什么都不会发生。
 */
const fileInput = ref<HTMLInputElement | null>(null);

async function submitIntent() {
  if (!canSubmit.value) return;
  const goal = submitGoal.value;
  if (!goal) return;
  // 选区随状态**显式**带上：徽标说「已选 3 个」时，请求里就正好是这三个。
  const selection = intentState.value === 'create' ? [] : [...store.selectedIds];
  const intent = intentState.value === 'create' ? 'create' : 'edit';
  const wanted = goal;
  intentText.value = '';
  // 主动收走焦点：组合输入与焦点都算"他正在写"的刹车，而提交之后他不再在写。
  // 不显式失焦的话，某些浏览器对 `disabled` 的 textarea 不发 blur，`focused` 会一直
  // 为真——那一轮成功之后对话框就再也不淡出了。
  (document.activeElement as HTMLElement | null)?.blur?.();
  // 这句话发出去之后，"用户要求留着"这件事就结束了：输入框已经空出来，
  // 接下来该按状态判（生成中就收起、成功就淡出）。
  pinned.value = false;
  // 那句"这段正文已放进材料"的提示随着这一轮发出去就过期了：材料进了请求体，
  // 再摆一个"放回输入框"只会把用户已提交的东西又抄回框里。
  pastedMaterial.value = null;
  // 浮层只是这一次的旋钮：发出去之后它就与这次请求无关了。留着的话，下一轮
  // 生成时它会盖在卡片上方——用户还没看清新卡片，先看到上次那两个下拉。
  closeOptions();
  // 发出去的那一刻就把这句话记进时间线："我说了什么"不能只活在输入框里——
  // 框马上要清空，而运行中它是只读的。
  emit('submit', wanted);
  await syncStickyPrefs();
  await store.runGeneration(
    goal, intent, sources.readySources,
    options.thinkingModel, options.diagramType,
    { selection, prefsApplied: appliedKeys(), deepThinking: deepThinking.value },
  );
}

/**
 * Enter 提交、Shift+Enter 换行。
 *
 * 输入法候选框里的回车**不是**提交：中文主题几乎都要经过那一步，而老写法
 * （`@keydown.enter.prevent`）会在组词过程中就把半截主题发出去。
 */
function onIntentKeydown(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return;
  if (event.key !== 'Enter' || event.shiftKey || event.ctrlKey || event.metaKey) return;
  event.preventDefault();
  void submitIntent();
}

// ---------------------------------------------------------------- 粘贴 = 材料
//
// 「粘贴正文」以前只有一条路：点回形针 → 面板展开 → 点里面那个粘贴框 → Ctrl+V →
// 点「添加文本到来源」→ 收起面板，五步，而且藏在"上传附件"的图标后面。入口分类错了：
// 回形针是**传文件**，粘贴是**另一种输入**，它不是附件的子类。
//
// 处置：长正文直接由那个"唯一说一句话的地方"接住。粘进来超过 `PASTE_AS_MATERIAL_CHARS`
// 的，就地变成一份材料，不进主题框；同时给一条能一键放回去的提示——自动分流必须是
// 可反悔的，否则它就从"少点四步"变成"抢走了我刚粘的东西"。

/** 粘到主题框里的正文多长就不再当"主题"。 */
const PASTE_AS_MATERIAL_CHARS = 120;

/**
 * 整段只有一个 http(s) 链接时的形状。
 *
 * 不允许任何空白：主题框里的粘贴是**整段**内容，含空格的多半是"标题 + 链接"或一整句
 * 话，那些该按原来的规则走。尾部标点是常见的复制残留（`…/a。`），剥掉再判一次。
 */
const URL_ONLY = /^https?:\/\/[^\s<>"']+$/i;

/** 这段粘贴是一个链接就返回它（已去首尾空白与尾部标点），否则 null。 */
function pastedLink(text: string): string | null {
  const trimmed = text.trim().replace(/[，。、；：）】」』]+$/u, '');
  if (!trimmed || /\s/.test(trimmed)) return null;
  return URL_ONLY.test(trimmed) ? trimmed : null;
}

/** 刚被自动分流的那一段正文 / 那一个链接（记着它落在哪一份材料里，才能撤回）。 */
const pastedMaterial = ref<{
  key: string; text: string; chars: number; link: boolean;
} | null>(null);

function onIntentPaste(event: ClipboardEvent): void {
  const text = event.clipboardData?.getData('text/plain') ?? '';
  // **链接优先于"长正文"**，理由是三件事叠在一起：
  //   1. 把 URL 当**主题**去生成一棵树是这份输入最坏的归宿——树会长成一棵以网址为
  //      中心的图，用户要的那篇内容一个字都没进来；
  //   2. 而 URL 通常不到 120 字，正好落进"当主题"那一支；
  //   3. 带一长串查询参数的 URL 会落进"当材料"那一支，那同样是一份没有内容的材料
  //      （正文就是一串百分号编码）。
  // 所以判据放在最前面、且与长度无关。读不到正文时**回退**到原来的分流，不吞内容。
  const link = pastedLink(text);
  if (link) {
    event.preventDefault();
    void attachLink(link);
    return;
  }
  const chars = text.trim().length;
  if (chars < PASTE_AS_MATERIAL_CHARS) return;   // 短的就是主题，照常粘进输入框
  event.preventDefault();
  const key = sources.addPastedText(text);
  // 加不进去（超上限、合并后超长）时 store 里已经有错误提示；正文没丢，仍在剪贴板。
  if (!key) return;
  pastedMaterial.value = { key, text, chars, link: false };
}

/**
 * 把一个链接读成材料，成功之后给一条可撤回的提示。
 *
 * **失败不弹提示条**：那一行材料自己的 `error` 里已经是后端给的原因（没打开 / 没配
 * key / 抓不到），再在输入框下面重复一句会让用户以为发生了两件事。同时这个链接
 * **不回填输入框**——它读不出来，放回去也还是读不出来；用户该做的是换一个链接或者
 * 直接贴正文，而那正是错误提示在那一行上说的话。
 */
async function attachLink(url: string): Promise<void> {
  const key = await sources.addFetchedUrl(url);
  if (!key) return;
  const item = sources.items.find(entry => entry.key === key);
  if (!item || item.state !== 'ready') return;
  pastedMaterial.value = { key, text: url, chars: url.length, link: true };
}

/** 把这段正文放回输入框，并撤掉刚建的那份材料。 */
function undoPastedMaterial(): void {
  const pasted = pastedMaterial.value;
  if (!pasted) return;
  sources.remove(pasted.key);
  intentText.value = pasted.text;
  pastedMaterial.value = null;
}

// 材料在别处被移除（缩略图上的 ✕、「清空来源」）时提示跟着走：它指的是**那一行**。
watch(() => sources.items.map(item => item.key), keys => {
  if (pastedMaterial.value && !keys.includes(pastedMaterial.value.key)) pastedMaterial.value = null;
});

// ---------------------------------------------------------------- 语音

const voiceMode = ref(false);

function toggleVoice(): void {
  voiceMode.value = !voiceMode.value;
  if (voiceMode.value) {
    // 切进语音就先把输入框的焦点交出去：移动端键盘会顶起半个屏幕，
    // 而「按住说话」期间根本不需要它。
    (document.activeElement as HTMLElement | null)?.blur?.();
  }
}

function onRecorded(file: File): void {
  void sources.addFiles([file]);
}

// ---------------------------------------------------------------- 状态行

type StatusKind = 'running' | 'error' | 'warn' | 'ok' | 'conflict';

const agentPartial = computed(
  () => store.agentWarnings.find(item => item.kind === 'partial') ?? null,
);

/**
 * 这次有几条诊断。
 *
 * 判据与抽屉里那份明细共用（`run-status.ts`）：状态行说"有 2 条诊断"、按钮上写着
 * "2 条诊断"，点开必须正好是那两条。两处各数一次的话，某一天它们会开始不一样。
 */
const diagnostics = computed(() => diagnosticCount(store.agentWarnings));

/**
 * 结构检查（`/optimization/check`）的那半句结论。
 *
 * 它与上面那个 `diagnostics` **不是同一个东西**：那个来自生成链上工具回的
 * `result_summary.diagnostics`（说的是"这次产出缺了什么"），这个来自只读的
 * `/optimization/check`（说的是"这棵树现在有什么结构问题"）。两个来源各自演化，
 * 合并成一个会立刻出现"这句话到底在说哪一次"的问题。
 */
const structureLine = computed(() => structureHint(structure.counts));

/**
 * 结构检查那边**需要人动手**的条数：warn / error 诊断 + 候选建议。
 *
 * **不含 info**。这一条同时决定两件事：状态行上显不显示数字，以及对话框会不会淡出。
 * 让 info 参与任何一件，"生成完只剩下画布"这条性质就当场失效——`SINGLE_CHILD` 在
 * 一棵正常的树上恒有十几条（任何链式子结构都命中），对话框将永远淡不出去。
 * 判据在 `mindmap/diagnostics.ts::structureHint`，这里只是取那个数。
 */
const structureAlert = computed(
  () => structure.counts.attention + structure.counts.suggestions,
);

/**
 * 状态行上那个按钮的文字。
 *
 * 优先说生成链自己的诊断（那是"这次生成有问题"），其次说结构检查的条数，都没有时
 * 退回「明细」——按钮本身仍然要在场，抽屉里还有改动清单与生成中的预览。
 */
const detailLabel = computed(() => {
  if (diagnostics.value > 0) return `${diagnostics.value} 条诊断`;
  if (structure.counts.suggestions > 0) return `${structure.counts.suggestions} 条建议`;
  if (structure.counts.attention > 0) return `${structure.counts.attention} 处要注意`;
  return '明细';
});

const detailTitle = computed(() => {
  if (diagnostics.value > 0) return `打开右侧抽屉：${diagnostics.value} 条诊断逐条列出`;
  if (structureAlert.value > 0) {
    return '打开右侧抽屉：结构检查的建议与诊断逐条列出';
  }
  return '打开右侧抽屉：改动清单、结构检查、生成中的预览';
});

/**
 * 生成落地 → **自动跑一次只读结构检查**。
 *
 * 为什么自动：它零成本（后端 docstring：“只读诊断”，不落库、不改树、不调模型），
 * 而"检查"一旦变成一件用户要记得去做的事，就等于没做。结果只并进状态行的一句话，
 * 点进去才看详情——不新增任何常驻界面，也不挡画布。
 *
 * 它**只跑 check，不跑 suggest**：suggest 现在是纯规则，但后端正在给它加模型层，
 * 那时"每次生成完自动跑"就变成"每次生成完自动花一次模型调用"。界线画在"用户点了
 * 才发"，后端加成本时前端不用改。
 *
 * 新一轮开始（`generatedSummary` 被置回 null——`runGeneration` 开头、换图、撤销生成
 * 都走这一步）时整份报告作废：它说的还是上一棵树。
 */
watch(() => store.generatedSummary, (now, before) => {
  if (now && !before) {
    structure.checkAfterGenerate();
    return;
  }
  if (!now && before) structure.reset();
});

/**
 * 「检查与建议」按钮：手动跑一次 `/optimization/suggest`，**带上材料**。
 *
 * 打的**只有** suggest 一个接口，不是 check + suggest 两个：后端的 `SuggestResponse`
 * 里就带着 `diagnostics = check(content, sources)`，再补一次 `/check` 是同一份结论
 * 算两遍。按钮以前叫「检查结构」，那是**低报**了它换回来的东西——一次请求同时给
 * 结构问题、修改建议、补关系、以及第三层引用核验。
 *
 * 只有这条路径带 sources：后端拿到原文才会跑引用核验（"点引用跳回原文"的依据就是
 * 它），而材料全文可能上万字——用户没点的时候不该发这么大的请求体。自动那次不带，
 * 只做结构三件套。
 */
function runStructureCheck(): void {
  structure.runFull(sources.readySources);
  // 结果在右抽屉里，所以顺手把它打开：点了按钮却什么都不出现，用户只会以为坏了。
  // 抽屉是覆盖式浮层，开合不改画布宽度（与 `emit('detail')` 走同一个出口）。
  emit('detail');
}

/**
 * 输入法组合中 / 焦点在主题框里。
 *
 * **为什么需要这两个**：`v-model` 在组合期间**不更新**——中文用户打「机器学习」四个字
 * 时，`intentText` 一直是空的，直到上屏那一刻才变成四个字。淡出计时器只看 `typed`，
 * 于是"他正在打字"与"他什么都没写"在代码里长得一模一样：2 秒到点，对话框连同他
 * 正在打的字一起淡出，上屏之后又淡回来——一次肉眼可见的闪烁，而且窗口期里他
 * 根本看不到自己打的东西。
 *
 * 焦点单独也要认：组合结束到松手之间还有一个空窗（`compositionend` 先到、字的
 * `input` 事件后到），只盯 `composing` 会在那一瞬间漏掉。
 */
const composing = ref(false);
const focused = ref(false);

/**
 * 这一行现在在说什么。**优先级从上到下**，同一时刻只说一件。
 *
 * 冲突排第一：它要用户在两个都会丢东西的选择里做决定，压住它就是丢数据。
 * 运行中排第二：进度要压过上一次的结果。异常排第三：失败不能因为"上次成功过"就不显示。
 *
 * 「上次没接住的结果」（`resumableRun`）**不在这张表里**：它是一份独立的待办，
 * 不是"此刻的状态"。塞进来就排在 `ok` 后面——刚生成成功那一次，上一次没保存的结果
 * 被这条状态行遮住、跟着对话框一起淡出，用户再没机会点「载入」。
 */
const statusKind = computed<StatusKind | null>(() => {
  if (store.conflictDraft) return 'conflict';
  if (store.busy || store.agentRunning) return 'running';
  if (store.agentError) return 'error';
  if (agentPartial.value) return 'warn';
  if (store.generatedSummary) return 'ok';
  return null;
});

/**
 * 上次那次运行的结果还等着处理：**独立一条**，与状态行并存。
 *
 * 两个"不显示"各有理由：
 *   - 运行中：那会儿进度才是他要看的，而这条提示不会因为这一轮结束而消失；
 *   - **就是刚刚这一次**（`run_id === store.pendingRunId`）：那棵树已经落到画布上、
 *     用户正看着它。此时再说一句"上次生成完的导图还没保存"，说的是他自己刚做的事，
 *     既没有信息量，也会在成功态下多出一条永不消失的提示。服务端确实会把这一次也
 *     列进 `pending()`（它只看到"有一条没保存的结果"），所以过滤只能放在这一层。
 */
const resumable = computed(() => {
  if (statusKind.value === 'running') return null;
  const run = store.resumableRun;
  if (!run) return null;
  if (run.run_id === store.pendingRunId) return null;
  return run;
});

/** 这条提示的那句话。文案与"被中断"分开——"完成了没保存"与"中途断了"不是一回事。 */
const resumableText = computed(() => {
  const run = resumable.value;
  if (!run) return '';
  const date = new Date(run.updated_at);
  const clock = Number.isNaN(date.getTime())
    ? ''
    : date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
  const when = clock ? `（${clock}）` : '';
  // 第三种形态：跑完了但它只交出半棵树（`partial`）。说成"生成完的"是撒谎——用户
  // 载入之后才发现某几支是空的，那时画布已经是他的作品了。`partial === true` 才
  // 算数：缺字段是"这条记录没记过"，不是"确定完整"。
  //
  // 检查点（`checkpointed_at`）单独一档、排在 `partial` 前面：它交出来的**不是**
  // 半棵树，是完整结构 + 空的说明。说成"只完成了一部分"会让用户以为要重跑，而实际
  // 上他载入之后直接改就是一棵能用的树——两者下一步完全不同。
  // `node_count` 用 `!= null` 判而不是真值判：0 个节点是**合法**的（检查点落在裁剪
  // 之后、恰好一棵空树），`run.node_count ?` 会把它悄悄吞成"没存下节点"。
  const count = run.node_count != null ? `，已保存 ${run.node_count} 个节点` : '';
  const what = run.checkpointed_at
    ? `上次${when}生成在写说明之前断了，结构还在${count}`
    : run.status === 'cancelled'
      ? `上次${when}那次生成被中断了，已经生成的部分还留着`
      : run.partial === true
        ? `上次${when}生成只完成了一部分，没长完的树还留着`
        : `上次${when}生成完的导图还没保存`;
  return run.goal ? `${what}：「${run.goal}」` : `${what}。`;
});

const runningVerb = computed(() => {
  if (store.runIntent === 'expand') return '正在展开这一支';
  if (store.runIntent === 'edit') return '正在改这张图';
  return '正在生成';
});

/**
 * 提示行的业务进度。
 *
 * 这里曾经有一条 `/\d+\s*个工具可用/` 的正则，专门滤掉后端 `准备` 帧里那句
 * `edit 意图，9 个工具可用`。现在那句话带 `model_facing`，store 根本不会把它写进
 * `stageText`——判据回到**帧上**，组件这边不需要再认一遍文案。第二份判据最坏的
 * 下场是两边各滤各的：`no_progress` 与 `demo` 就是这样漏到用户眼前的。
 */
const userStageText = computed(() => store.stageText);

/** 卡片上沿那条步骤行此刻显示什么（规则在 `mindmap/run-step.ts`）。 */
const stepLine = computed(() => runStepLine(store.runStep, store.thinkingTail, store.waitedMs));

/**
 * 这一刻该不该把步骤行"抽出来"。
 *
 * 它比 `stepLine` 多一个 `running`：一轮跑完之后 `store.runStep` 要等 `finally` 才复位，
 * 这中间标签若还挂着，用户会看到"结束了但还写着思考中"。而**元素本身不随之卸载**——
 * 标签的收起动画靠 `.composer-think` 去掉 `is-open` 之后那 280ms 的 `translateY`
 * 过渡，元素一 `v-if` 掉就什么都没了（这是这条动效以前一次都没播过的另一半原因）。
 */
const thinkShown = computed(() => (running.value ? stepLine.value : null));

/**
 * 已经跑了多少秒。**只用于状态行**，不写进 store：它是纯展示计时器，放进 store
 * 会让每一下心跳都触发一轮与数据无关的重算。
 */
const elapsedSec = ref(0);
let elapsedTimer: ReturnType<typeof setInterval> | null = null;

function stopElapsed(): void {
  if (elapsedTimer) clearInterval(elapsedTimer);
  elapsedTimer = null;
  elapsedSec.value = 0;
}

watch(
  () => store.busy || store.agentRunning,
  running => {
    if (!running) {
      stopElapsed();
      return;
    }
    if (elapsedTimer) return;
    elapsedSec.value = 0;
    elapsedTimer = setInterval(() => { elapsedSec.value += 1; }, 1000);
  },
  { immediate: true },
);

const statusText = computed(() => {
  switch (statusKind.value) {
    case 'conflict':
      return '生成期间你改过这张图：两棵树都还在，选一个';
    case 'running': {
      const parts = [runningVerb.value];
      // 业务进度（`stageText`）优先：写了"正在给 33 个节点写说明"就说明模型跑到
      // 哪一步了，比"它在动"信息量大。秒数是墙钟，照常跟在后面。
      //
      // 这里**不再**按 `waitedMs` 把阶段文案换成「模型正在思考，已等 N 秒」。
      // 那句兜底原本有两个落点（提示行与步骤行），两处口径还是相反的：提示行丢掉
      // 业务进度、换成一句"在等"，而步骤行保留进度、把"已等"追加在后面——同一次
      // 静默，界面上是两种说法。现在只剩步骤行那一个落点（`run-step.ts` 的
      // `runStepLine`，静默超过 `SILENT_HINT_SECONDS` 才追加），提示行只说事实。
      if (userStageText.value) parts.push(userStageText.value);
      if (elapsedSec.value > 0) parts.push(`${elapsedSec.value} 秒`);
      return parts.join(' · ');
    }
    case 'error':
      return `生成失败：${store.agentError}`;
    case 'warn':
      return `部分完成：${agentPartial.value?.message ?? '有几支没能生成'}`;
    case 'ok': {
      const summary = store.generatedSummary;
      if (!summary) return '';
      const nodes = summary.nodes ? `${summary.nodes} 个节点` : '';
      const changes = summary.changes == null ? '' : `，改了 ${summary.changes} 处`;
      // 两处结论共用**一个**提示位：状态行只有一行，两段同时挂上去就是一句读不完的
      // 话。生成链自己的诊断优先（"这次产出不完整"更紧急），没有它才轮到结构检查。
      const hint = diagnosticsHint(diagnostics.value) || structureLine.value;
      const tail = hint ? ` · ${hint}` : '';
      return `已落到画布${nodes ? `（${nodes}${changes}）` : changes}${tail} · 还没保存`;
    }
    default:
      return '';
  }
});

interface StatusAction { key: string; label: string; test: string; run: () => void }

const statusActions = computed<StatusAction[]>(() => {
  switch (statusKind.value) {
    case 'conflict':
      return [
        { key: 'use', label: '用模型的结果', test: 'run-status-use',
          run: () => store.resolveConflict('generated') },
        { key: 'keep', label: '保留我的', test: 'run-status-keep',
          run: () => store.resolveConflict('mine') },
      ];
    case 'running':
      return [
        { key: 'cancel', label: '取消', test: 'run-status-cancel', run: () => store.cancel() },
      ];
    case 'ok':
      return store.canUndoGenerate
        ? [{ key: 'undo', label: '回到生成之前', test: 'run-status-undo',
            run: () => store.undoGenerate() }]
        : [];
    default:
      return [];
  }
});

/**
 * 「上次没接住的结果」那几个动作：捡回来，或者这次会话里不要再问。
 *
 * 检查点上多一个「补齐说明」：那种结果的结构是完整的、缺的只是节点说明，而补说明
 * 是一条独立的、更便宜的往返（只发写说明那几次调用，不重跑骨架与结构）。没有这个
 * 按钮，用户唯一的补救办法是重跑一次生成——既换出一棵可能不一样的树，也多花三倍
 * 的调用。
 *
 * **判据是"这行还能被重开"，不是 `checkpointed_at`**：那个时间戳只在收尾时交出
 * 候选的那一刻被清（`runs.finish`），而补说明失败那一轮照样会交出 edit 的快照，
 * 于是失败一次之后入口就永久消失了——用户明明还缺说明，按钮却没了，文案也退化成
 * "生成完的导图还没保存"。能重开（cancelled / failed）才是"这次点下去真的会跑"的
 * 判据：`runs.begin()` 对这两个状态是重开同一行，对 `done` 是幂等重放（点了也不会
 * 补，只会把旧结果再放一遍）。何况树上没有可补的节点时，工具本身零调用返回
 * `nothing_to_fill`，多摆一个按钮不花任何额度。
 */
const resumableActions = computed<StatusAction[]>(() => {
  const actions: StatusAction[] = [
    { key: 'load', label: '载入', test: 'run-status-load', run: () => void store.resumeRun() },
  ];
  const status = resumable.value?.status;
  if (status === 'cancelled' || status === 'failed') {
    actions.push({
      key: 'fill',
      label: '补齐说明',
      test: 'run-status-fill',
      // 先载入再补：补说明要的是"画布上是这棵树"，而后端那条路要求带 `snapshot`。
      // 载入失败（换过图 / 服务端没了）就不该继续发补写请求——那会在另一张图上跑。
      run: () => void fillDetailsAfterLoad(),
    });
  }
  actions.push({ key: 'skip', label: '不用了', test: 'run-status-skip', run: () => store.ignoreResumable() });
  return actions;
});

/**
 * 「补齐说明」：载入检查点，再让模型只补 `detail`。
 *
 * 两步而不是一步：补说明那条路的输入是**画布上的树**（后端按 `snapshot` 走
 * `edit`），所以要先把检查点装进画布。`resumeRun()` 返回布尔——换图、服务端没
 * 内容这两种情况它自己已经提示过，这里不该在同一件事上再叠一句。
 *
 * `run_id` 必须在载入**之前**取：载入成功会清 `resumableRun`，之后再读只会拿到
 * null，于是补说明会悄悄新开一个身份，台账上同一次生成变成两次运行。
 */
async function fillDetailsAfterLoad(): Promise<void> {
  const runId = resumable.value?.run_id;
  const loaded = await store.resumeRun();
  if (!loaded) return;
  await store.fillMissingDetails(runId);
}

const statusTone = computed(() => {
  switch (statusKind.value) {
    case 'error':
      return 'border-rose-300 bg-rose-50 text-rose-900 ring-1 ring-rose-200';
    case 'warn':
    case 'conflict':
      return 'border-amber-300 bg-amber-50 text-amber-900 ring-1 ring-amber-200';
    case 'ok':
      return 'border-line bg-white text-ink-soft';
    default:
      return 'border-line bg-white text-ink-soft';
  }
});

const statusDot = computed(() => {
  switch (statusKind.value) {
    case 'running': return 'bg-accent';
    case 'error': return 'bg-rose-500';
    case 'warn':
    case 'conflict': return 'bg-amber-500';
    case 'ok': return 'bg-emerald-500';
    default: return 'bg-accent-edge';
  }
});

const showDetailAction = computed(
  () => statusKind.value !== null,
);

/** 抽屉里有没有东西可展开（判据与 `AgentPanel` 共用）。 */
const agentHasDetail = computed(() => agentDetailVisible(store));

// ---------------------------------------------------------------- 状态机

/**
 * 强制把对话框叫回来（选中节点点「改」、点回形针、点悬浮球里的一条）。
 *
 * 它只压住"淡出"这一件事，不改生成中的形态：正在跑的时候点「改」仍然只看到进度条，
 * 因为那会儿改不了任何东西。
 */
const pinned = ref(false);
const dismissed = ref(false);
let dismissTimer: ReturnType<typeof setTimeout> | null = null;

function clearDismiss(): void {
  if (dismissTimer) clearTimeout(dismissTimer);
  dismissTimer = null;
}

/**
 * 生成成功后"只剩画布"这一件事，什么时候该让位。
 *
 * 刹车（缺一条都会让用户下一步不知道点哪儿）：
 *   1. 画布上还没有图——他从没成功过，收走对话框等于收走了唯一的入口；
 *   2. 输入框里还有没发出去的字，或者**正在用输入法打**（组合中 `v-model` 是空的）、
 *      或者焦点还在框里——都是"他正在写"，收走就丢了；
 *   3. 材料粘贴框里还有没点「添加」的正文——同上，而且它住在一个会因为淡出而
 *      看不到的面板里（草稿本身在 store 里，不丢；但看不见 = 以为丢了）；
 *   4. 这一次失败了 / 部分完成 / 有冲突——这几种都在等他做决定。
 *
 * **「上次没保存的结果」不在这张表里**，理由与它独立成行是同一条：它只在
 * `statusKind === 'ok'` 时才可能多挡住一次淡出，而那恰好是"刚生成成功"——用户
 * 正要看的是新结果，"上次"这件事此刻并不需要他做决定。实测把它当刹车之后，
 * 只要历史里有一条没保存的结果，**每一次生成完的对话框都再也不淡出**，产品那条
 * "生成完只剩画布"直接失效。它靠独立那一行 + 悬浮球的回程入口保持可达。
 */
const shouldKeep = computed(() => {
  if (pinned.value) return true;
  if (!store.content) return true;
  if (typed.value) return true;
  if (composing.value || focused.value) return true;
  if (sources.draftText.trim()) return true;
  const kind = statusKind.value;
  if (kind && kind !== 'ok' && kind !== 'running') return true;
  if (kind === 'running') return true;
  // 有诊断＝**该看的东西还没看**。它是第 4 条刹车（失败 / 部分完成 / 冲突）的延伸：
  // 结果是成功了，但有几条"某支没展开 / 有重复节点"等着人处理，两秒后连入口一起
  // 淡掉就是把它变成一句谁也找不到的提示（实测：用户找不到"诊断"在哪）。
  if (diagnostics.value > 0) return true;
  // 结构检查的 warn / 建议同理，但**只认需要人动手的那一档**：info 不刹车。
  // 让它刹车的话，任何一张正常的树上都有十几条 `SINGLE_CHILD`，对话框将永远淡不出去
  // ——那正是"生成完只剩画布"这条产品性质的反面。
  if (structureAlert.value > 0) return true;
  return false;
});

/**
 * 这一刻"成功且有图、没有任何东西正在被写"——只有这种才安排淡出。
 *
 * 单独成 computed 而不是让 watch 里去重算 `shouldKeep`：`shouldKeep` 含 `pinned`，
 * 而定时器到点时要把 `pinned` 松开（见下面）。两件事混在一个布尔里，淡出要么永远
 * 等不到（pinned 被当成刹车），要么把"用户刚点开输入框"也淡出去。
 */
const canFade = computed(() => statusKind.value === 'ok'
  && !!store.content
  && !typed.value
  && !composing.value
  && !focused.value
  && !sources.draftText.trim()
  // 有诊断就不安排淡出（同 `shouldKeep` 最后那条）：这一轮的结论里还有一笔没算完。
  && diagnostics.value === 0
  // 结构检查同理，且同样**只认 warn / 建议**（见 `structureAlert`）。
  && structureAlert.value === 0);

watch(
  () => [canFade.value, store.nodeCount] as const,
  ([fadeable]) => {
    clearDismiss();
    dismissed.value = false;
    if (!fadeable) return;
    dismissTimer = setTimeout(() => {
      // 定时器到点时把 `pinned` 一并松开：用户点过「改」把对话框叫回来之后，
      // 那一轮结束后它仍然该按状态判（否则它再也淡不出去）。
      pinned.value = false;
      dismissed.value = true;
    }, FADE_DELAY_MS);
  },
  { immediate: true },
);

const running = computed(() => statusKind.value === 'running');
/**
 * 生成完淡出：**opacity 归零而不是 v-if**，DOM 留着——「继续说一句」要能把它原样
 * 叫回来，`v-if` 会把输入框状态一起扔掉。
 *
 * 但"留着"不等于"还能操作"：淡出时整块要 `inert`。只给 `opacity-0` +
 * `pointer-events-none` + `aria-hidden` 挡得住鼠标和读屏，挡不住 Tab——焦点会走进
 * 一个用户根本看不见的对话框，接着再按 Enter 就是对着空气提交。
 *
 * 生成中**不许**淡出：那一轮还没结束就把卡片收走，用户既看不到进度也按不到停止。
 */
const faded = computed(() => dismissed.value && !shouldKeep.value && !running.value);

function openComposer(prefill?: string): void {
  pinned.value = true;
  dismissed.value = false;
  clearDismiss();
  if (prefill !== undefined) intentText.value = prefill;
  void nextTick(() => {
    const el = document.getElementById('intent') as HTMLTextAreaElement | null;
    el?.focus();
  });
}

/**
 * 取走"还没发出去的那句话"并清空输入框；返回它（空串表示本来就空）。
 *
 * 「新对话」用它做两件事：把草稿一起清掉（否则点了 + 之后输入框里还留着上一轮的
 * 半句话，用户会以为新对话没生效），以及把这段文字交给撤销按钮——清掉的东西必须
 * 能原样放回来。
 */
function takeDraft(): string {
  const draft = intentText.value;
  intentText.value = '';
  return draft;
}

/**
 * 回形针 = **只弹系统文件框**，一次动作一件事。
 *
 * 它以前顺手把材料面板也展开（`openMaterial()` 再 `nextTick` 点文件框）。于是"点附件"
 * 的观感变成"弹出一整块面板"，而面板又把输入框推上去、把画布盖住一半。样板里回形针
 * 就是纯上传、材料是框里的 chip，所以这里只剩一次 `click()`。
 */
function pickFiles(): void {
  fileInput.value?.click();
}

/** 回形针选完文件：走同一条上传链路，结果落成缩略图行里的 chip。 */
async function onPickMaterials(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const selected = Array.from(input.files ?? []);
  // 再选同一个文件也要触发 change。
  input.value = '';
  await sources.addFiles(selected);
}

/**
 * 卡片这一刻占了多大一块，报给页面：右下角那条缩放（`.app-zoom`）与左下角那列提示
 * （`ToastStack`）都贴在画布底沿，而这张卡片是**底对齐、往上长**的。
 *
 * 报的是三样东西：**高度 + 下沿到画布底的间距**（缩放条要抬到卡片上沿之外，得知道
 * 两者之和），以及**卡片的左右缘**（决定两个角落浮层到底该不该让）。
 *
 * 为什么还要报左右缘：坞是底部居中的 760 卡片，视口一宽它就只占中间一段。1440 下
 * 缩放条在 `1256..1368`、卡片在 `340..1100`——两者根本不接触，缩放条不该被抬起来。
 * 只报"高度"就会让宽屏也悬在半空，那正是上一版留下的毛病。
 *
 * `inline`（欢迎页）不报：那一屏的坞在文档流里、不在画布上压着，画布也不存在。
 */
const card = ref<HTMLElement | null>(null);
const cardHeight = ref(0);
const cardBox = ref<{ left: number; right: number } | null>(null);
let cardObserver: ResizeObserver | null = null;

function measureCard(): void {
  const el = card.value;
  if (!el) return;
  // `offsetHeight` 而不是 `getBoundingClientRect().height`：后者含 `translate-y-2`
  // 的位移（淡出那 300ms 里会虚高 8px），这里要的是布局高度。
  cardHeight.value = el.offsetHeight;
  const rect = el.getBoundingClientRect();
  cardBox.value = { left: rect.left, right: rect.right };
}

watch(
  [cardHeight, cardBox, faded, () => props.inline],
  () => {
    // 淡出之后卡片`opacity-0 pointer-events-none`，虽然还占着布局，但**看不见**——
    // 这时候不该再让角落浮层为它让位，否则右下角会一直空着一块。
    const visible = !props.inline && !faded.value;
    const box = cardBox.value;
    // 量不到左右缘（jsdom 里全是 0）时退化成"不报横向"，让消费方按"不相交"处理。
    if (!visible || !box || box.right <= box.left) {
      emit('dock', null);
      return;
    }
    emit('dock', { clearance: cardHeight.value + 16, left: box.left, right: box.right });
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  cardObserver?.disconnect();
  cardObserver = null;
  stopElapsed();
  clearDismiss();
  document.removeEventListener('pointerdown', onDocumentPointerDown);
  document.removeEventListener('keydown', onDocumentKeydown);
  window.removeEventListener('beforeunload', guardUnload);
});

/**
 * 关页面提醒：材料还没传完、材料框里还有没随这次提交的草稿、或者正在录音。
 *
 * **挂在 `ChatDock` 而不是材料入口**：材料多选一次就散，草稿只活在内存里，而"草稿还在、
 * 关掉就丢"恰恰发生在用户最可能离开的时候。`ChatDock` 只淡出不卸载，是这个提醒
 * 唯一站得住的挂载点。
 */
function guardUnload(event: BeforeUnloadEvent): void {
  if (!sources.items.length && !sources.draftText.trim() && !sources.recording) return;
  event.preventDefault();
  event.returnValue = '';
}

onMounted(() => {
  window.addEventListener('beforeunload', guardUnload);
  // 浮层的两个关闭入口。挂在 `document` 上而不是卡片上：点画布、点顶栏都该收起，
  // 而卡片自己只有 `pointerdown` 会冒到 `document`（`capture: false` 就够）。
  document.addEventListener('pointerdown', onDocumentPointerDown);
  document.addEventListener('keydown', onDocumentKeydown);
  // 「深度思考」那颗按钮读的是模型设置里的档位，所以这里必须拉一次——不拉的话，
  // 刷新页面后按钮显示的是"开"（空档位的默认），而用户在面板里设的 `off` 要等到
  // 他打开面板才生效。同一个旋钮在刷新前后显示两个状态，是比多一次请求更糟的事。
  // 用 `loaded` 守住：欢迎页与工作页各挂一个 `ChatDock`，不该拉两次。
  if (!settingsStore.loaded && !settingsStore.loading) void settingsStore.load();
  // 卡片高度变化（材料行出现、状态行展开、窄屏换行）都要重报一次，否则右下角
  // 那条缩放会停在上一轮的让位上。`ResizeObserver` 在 jsdom 里没有，所以先判存在
  // ——量不到高度就退化成"不抬"，界面上少一次让位，不是错误。
  if (card.value && typeof ResizeObserver !== 'undefined') {
    measureCard();
    cardObserver = new ResizeObserver(measureCard);
    cardObserver.observe(card.value);
  }
});

defineExpose({
  openComposer, focusInput: () => openComposer(), takeDraft,
  // 欢迎页的示例主题要"填字 + 提交"走同一条路：它们不能自己调 `runGeneration`，
  // 那会绕过材料合法性闸门、选区与 `prefs_applied` 的计算。
  submit: submitIntent,
});
</script>

<template>
  <!--
    定位容器。`pr` 三档，各让开一样东西：

    - 窄屏（<900px）：**让开右下那颗消息球**。球是 `bottom-4 right-4` 的 48×48、
      `z-40`，坞是 `z-20`；而卡片宽度是 `min(760px, 100% - 32px)`——只要视口窄于
      888，卡片右边缘就一定压进球里，提交按钮被整个盖住（390 宽实测：`elementFromPoint`
      打在提交按钮正中，命中的是球，点下去打开的是消息面板）。球的 48 加 8 的缝，
      右侧就得留 72。
    - 宽屏、消息面板关：`pr-4`，卡片按 760 居中。
    - 宽屏、消息面板开：整块左移，两者并排。宽度与间隙取自 `--side-panel-*`，不写死 404。

    窄屏那档**必须写在 `chat.open` 那档之外**：抽屉在窄屏是整屏覆盖
    （`MessageFab.vue`），开着的时候比的不是并排，而是"卡片让到哪儿"。

    容器 `z-20` 是 `--z-composer` 的值：组合器在画布之上、两个抽屉之下。
  -->
  <div
    :class="props.inline
      ? 'relative flex w-full justify-center'
      : 'pointer-events-none absolute inset-x-0 bottom-0 z-(--z-composer) flex justify-center pb-4 pl-4 pr-4 transition-[padding] duration-300 max-[899px]:pr-[calc(1rem+3.5rem)]'
        + (chat.open ? ' min-[900px]:pr-[calc(1rem+var(--side-panel-width)+var(--side-panel-gap))]' : '')"
  >
    <div
      ref="card"
      data-test="chat-dock"
      :data-faded="faded ? 'true' : 'false'"
      class="pointer-events-auto w-full max-w-[760px] transition-all duration-300"
      :class="faded ? 'pointer-events-none translate-y-2 opacity-0' : 'translate-y-0 opacity-100'"
      :aria-hidden="faded ? 'true' : undefined"
      :inert="faded ? true : undefined"
    >
      <!-- 生成中**也是这张卡片**：输入框留着（只读）、顶沿扫光、提示行改成进度。
           早先这里换成了一条细进度条，整个对话框被它取代——用户看到的是"我的输入框
           没了"，而样板要的是"东西没变，只是它正在跑"。 -->
      <ComposerBox>
        <!--
          卡片上沿运行中的两件东西（都不参与布局，所以按钮不动）：
          - `.composer-progress`：顶沿一道 2px 的扫光，表示"在跑"。
          - `.composer-think`：从卡片上沿顶出来的标签，写的是此刻在做哪一步。
          包一层 `div` 是因为一个具名插槽只能出现一次；这层里两个子元素都是绝对定位，
          所以它自己高度为 0，不吃卡片的排布。
        -->
        <template #leading>
          <!--
            这一层**常驻**（两个子元素都是绝对定位，它自己高度为 0，不吃卡片排布）：
            只有容器一直挂着，下面那条标签的"顶出来 / 收回去"才有起点和终点可走。
            包一层 `div` 是因为一个具名插槽只能出现一次。
          -->
          <div>
            <i v-if="running" class="composer-progress" aria-hidden="true"></i>
            <!--
              步骤行：写的是此刻在做哪一步（思考、哪个工具、哪个阶段）。模型不出
              reasoning 时它照样有内容，因为步骤名来自工具帧与阶段帧。

              **它必须常驻（`v-show` 而不是 `v-if`）**：标签是从卡片上沿"顶出来"的，
              收起时压回卡片背后（`.composer-think` 的 `clip-path` + panel 的
              `translateY`）。原来写的是 `v-if` 且类里写死 `is-open`——挂载那一刻就是
              终态，那段 280ms 过渡一帧都没播过，真页面上根本看不到样板里的抽出/收起。
              常驻之后 `is-open` 由"这一轮还在跑、且这一帧有内容"驱动，动画才有两端。

              为什么不留一个空壳：它不带可读内容（`aria-hidden`）、不接点击
              （`pointer-events: none`）、绝对定位不参与布局，收起时 panel 落在被
              `clip-path` 剪掉的那块区域里，看不见也点不到。
            -->
            <div
              :class="['composer-think', { 'is-open': !!thinkShown }]"
              :data-kind="thinkShown?.tone"
              aria-hidden="true"
            >
              <div class="panel">
                <span class="kind" data-test="run-status-step">{{ thinkShown?.label }}</span>
                <span class="txt" data-test="run-status-thinking">{{ thinkShown?.text }}</span>
                <i class="caret"></i>
              </div>
            </div>
          </div>

          <!-- 材料缩略图区。`flex-nowrap` + `overflow-x-auto`：材料多了就**横向滚**，
               不换行也不撑宽——换行会把对话框一层层顶高，直到把画布盖住。 -->
          <div v-if="sources.items.length" class="flex items-center gap-2 pr-2">
            <div data-test="thumbs" class="composer-materials min-w-0 flex-1">
              <span
                v-for="item in sources.items"
                :key="item.key"
                class="material-chip"
                :data-state="item.state"
                :title="item.source && sourceWarning(item.source)
                  ? `${item.label}：${sourceWarning(item.source)}`
                  : item.label"
              >
                <span class="kind" :class="chipKindClass(item.kind)">
                  <i v-if="chipIcon(item.kind)" :class="['ico', chipIcon(item.kind)]" aria-hidden="true"></i>
                  <template v-else>{{ SOURCE_LABELS[item.kind] }}</template>
                </span>
                <span class="name">{{ item.label }}</span>
                <span v-if="item.state === 'failed'" class="meta" role="alert">{{ item.error }}</span>
                <span v-else-if="item.state === 'parsing'" class="meta" aria-live="polite">
                  解析中…{{ item.seconds }} 秒
                </span>
                <span v-else-if="item.state === 'queued'" class="meta">等待解析…</span>
                <!-- 缺页 / 被截断的提醒挂在 chip 上，不挂面板：这一行会省略，全文在 title 里。
                     材料面板删了，这些提醒不能跟着消失——它们是"这份材料不完整"的唯一提示。 -->
                <span
                  v-else-if="item.source && sourceWarning(item.source)"
                  class="meta is-warn"
                  role="alert"
                >{{ sourceWarning(item.source) }}</span>
                <span v-else-if="item.source" class="meta">
                  {{ Array.from(item.source.text?.trim() ?? '').length }} 字
                </span>
                <button
                  v-if="item.state === 'failed'"
                  type="button"
                  class="x text-2xs underline"
                  :disabled="store.busy"
                  @click="sources.retry(item.key)"
                >重试</button>
                <button
                  type="button"
                  class="x"
                  :aria-label="`移除 ${item.label}`"
                  :disabled="store.busy"
                  @click="sources.remove(item.key)"
                >✕</button>
              </span>
            </div>
            <!-- 芯片行答不了"这份缺了几页""它被哪些节点用上了""删了会不会连库里
                 一起删"。那些问题的答案在这个折叠面板里（入口只在这儿，不另开一路）。 -->
            <MaterialPanel class="shrink-0" />
          </div>
        </template>

        <div class="flex flex-col gap-1.5 p-2.5">
          <!--
            `minimal`：欢迎页只留三件东西——输入框、回形针、提交按钮。

            那一屏要回答的是"这是干什么的、从哪儿开始"，而工作页这套开关里的每一个都
            要人来读一遍才知道要不要点（「拆解方式」「图型」「检查与建议」全都预设好了，
            摆在第一屏只是让人犹豫）。所以它们在欢迎页**整块不渲染**，不是视觉隐藏：
            `v-if` 让它们连 DOM 都不进，Tab 也就走不到。
          -->
          <!-- 选区徽标：原来挂在「主题或要求」那一行右侧。标题行删掉之后它单独一行
               会占掉一整行高度，所以并到输入框上方右端，与输入框共享一行呼吸。

               标题行本身删掉的理由：卡片里已经有 placeholder 说"写什么"、有提示行
               说"会发生什么"，再加一行名词标签是把同一件事说第三遍；而它占的那一行
               高度，在底对齐的坞里等于把提交按钮往上顶。 -->
          <div v-if="selectionLabel" class="flex justify-end">
            <span
              data-test="edit-selection"
              class="shrink-0 rounded bg-accent-wash px-1 py-0.5 text-2xs text-accent-deep"
            >{{ selectionLabel }}</span>
          </div>

          <!-- 语音态：输入框换成「按住说话」。右侧那个按钮把键盘输入换回来。 -->
          <VoicePress
            v-if="voiceMode"
            :disabled="runBlocked"
            @recorded="onRecorded"
            @active="sources.recording = $event"
            @failed="() => {}"
          />

          <textarea
            v-if="!voiceMode"
            id="intent"
            v-model="intentText"
            rows="2"
            aria-label="主题或修改指令"
            class="composer-input"
            :readonly="runBlocked"
            :placeholder="intentPlaceholder"
            @keydown="onIntentKeydown"
            @paste="onIntentPaste"
            @compositionstart="composing = true"
            @compositionend="composing = false"
            @focus="focused = true"
            @blur="focused = false"
          />

          <!-- 自动分流是可反悔的：这段正文去哪了、怎么放回去，就在原地写着。 -->
          <div
            v-if="pastedMaterial"
            data-test="paste-material"
            class="flex items-center gap-2 rounded-control border border-accent-edge bg-accent-wash px-2 py-1 text-2xs text-accent-deep"
          >
            <span class="min-w-0 flex-1">
              <template v-if="pastedMaterial.link">
                这个链接已经读成材料，主题框里说要它做什么。
              </template>
              <template v-else>
                这段正文（{{ pastedMaterial.chars }} 字）已经放进材料，主题框里说要它做什么。
              </template>
            </span>
            <button
              type="button"
              data-test="paste-material-undo"
              class="shrink-0 underline underline-offset-2 hover:text-accent-deep"
              @click="undoPastedMaterial"
            >放回输入框</button>
          </div>

          <!--
            拆解方式与图型只在**新建**那一次生效：后端的编辑路径既不消费
            `thinking_model`，也不生成骨架。摆一个选了不起作用的控件比不摆更糟。

            这一块原本是常驻的 `<details>`，占卡片里两三行。现在收成按钮行那颗
            「选项」胶囊弹出的一层浮层：**浮层绝对定位在卡片上方**，不参与卡片的
            高度计算，所以开合时提交按钮纹丝不动（底对齐的坞里，卡片每长一行就是把
            按钮往上顶一行）。

            `bottom: calc(100% + 6px)`：卡片本身是 `position: relative`，这层贴在
            它的上沿外侧 6px，与卡片同宽。收起时 `v-show` 走 `display: none`——
            `#thinking-model` / `#diagram-type` 仍在 DOM 里（读得到当前值），但不在
            无障碍树、也 Tab 不到。
          -->
          <div
            v-show="optionsOpen"
            v-if="intentState === 'create' && !props.minimal"
            data-test="composer-options-panel"
            class="absolute bottom-[calc(100%+6px)] left-0 right-0 z-10 flex flex-col gap-2 rounded-card border border-line bg-white p-2.5 shadow-panel"
          >
            <div class="flex flex-col gap-1">
              <div class="flex items-center gap-1.5 text-2xs text-ink-mute">
                <label for="thinking-model" class="w-14 shrink-0">拆解方式</label>
                <select
                  id="thinking-model"
                  :value="options.thinkingModel"
                  :disabled="runBlocked"
                  title="按这种方式拆解主题"
                  class="min-w-0 flex-1 rounded-control border border-line-strong px-1 py-1 text-2xs outline-none focus:border-accent-deep disabled:opacity-50"
                  @change="options.chooseThinking(($event.target as HTMLSelectElement).value)"
                >
                  <option v-for="item in THINKING_MODEL_OPTIONS" :key="item.value" :value="item.value">{{ item.label }}</option>
                </select>
              </div>
              <div class="flex items-center justify-between gap-2 text-2xs">
                <p class="leading-tight text-ink-mute">
                  按这种方式拆解主题
                  <span v-if="options.prefilled.thinking" class="text-accent-deep">（来自偏好：{{ options.thinkingLabel }}）</span>
                </p>
                <label class="flex shrink-0 items-center gap-1 text-ink-mute">
                  <input
                    v-model="stickyThinking"
                    type="checkbox"
                    :disabled="runBlocked"
                    data-test="sticky-thinking"
                  />
                  以后都这样
                </label>
              </div>
              <div class="flex items-center gap-1.5 text-2xs text-ink-mute">
                <label for="diagram-type" class="w-14 shrink-0">图型</label>
                <select
                  id="diagram-type"
                  :value="options.diagramType"
                  :disabled="runBlocked"
                  title="这张图要画成什么形状"
                  class="min-w-0 flex-1 rounded-control border border-line-strong px-1 py-1 text-2xs outline-none focus:border-accent-deep disabled:opacity-50"
                  @change="options.chooseDiagram(($event.target as HTMLSelectElement).value as DiagramTypeChoice)"
                >
                  <option v-for="item in DIAGRAM_TYPE_OPTIONS" :key="item.value" :value="item.value">{{ item.label }}</option>
                </select>
              </div>
              <div class="flex items-center justify-between gap-2 text-2xs">
                <p class="leading-tight text-ink-mute">
                  {{ options.diagramHint }}
                  <span v-if="options.prefilled.diagram" class="text-accent-deep">（来自偏好：{{ options.diagramLabel }}）</span>
                </p>
                <label class="flex shrink-0 items-center gap-1 text-ink-mute">
                  <input
                    v-model="stickyDiagram"
                    type="checkbox"
                    :disabled="runBlocked"
                    data-test="sticky-diagram"
                  />
                  以后都这样
                </label>
              </div>
            </div>
            <!-- 这一层里**不放 <button>**：`[data-test="intent-box"] button` 的文档顺序
                 第一个必须还是提交按钮（`ComposerBox` 的契约）。收起靠三件事：再点一次
                 触发胶囊、点卡片外、按 Esc。 -->
          </div>

          <!--
            进度行：**只在运行中出现**，空闲时整块不渲染。

            它以前是"空闲说这次会发生什么 / 运行中就地变成进度"的双面行，用户对这一面
            的原话是"把可能出现在这里的说明全部删掉"。删掉之后空闲态不再有一行复述，
            原因改挂在提交按钮的 `:title` 上（见 `intentHint`）——灰按钮仍能回答"为什么"，
            但它不再占版面。

            位置固定在按钮行之上：换行不换位置，按钮就不会跳。**这一行里不放按钮**：
            `[data-test="intent-box"] button` 取文档顺序第一个当提交按钮，而这一行排在
            按钮行之前。运行中的"停止"就是提交按钮自己换的那副样子
            （`.composer-submit.is-running`），不在这里另起一颗。
          -->
          <p
            v-if="running && !props.minimal"
            data-test="run-status"
            class="composer-hint"
            aria-live="polite"
          >
            <span data-test="run-status-text">{{ statusText }}</span>
          </p>

          <!-- 按钮行。视觉顺序靠 `order`，DOM 顺序靠"提交在最前"——后者是测试契约。 -->
          <div class="composer-actions">
            <!--
              提交按钮就是"停止"按钮：运行中换一副样子（同一个位置、同一颗 DOM，方块图标，
              由 `.composer-submit.is-running` 画），点下去中止这一轮。样板里"停止的落点"
              写的就是这一句——换位置或另起一颗都会把用户的肌肉记忆打散。

              `data-test` 留在外面这层：`run-status-cancel` 是既有入口契约，禁改的用户
              路径用例按它取"取消"。
            -->
            <button
              type="button"
              class="composer-submit"
              :class="running ? 'is-running' : ''"
              :data-test="running ? 'run-status-cancel' : undefined"
              :disabled="!canSubmit && !running"
              :aria-label="running ? '停止生成' : intentButton"
              :title="running ? '停止生成' : submitTitle"
              @click="running ? store.cancel() : submitIntent()"
            >
              <!-- 箭头是品牌资产 `submit.svg` 的遮罩，天然居中；不再用伪元素画 `↑`：
                   字形有一份 baseline，垂直居中要手工配 `line-height`，换字体就偏。 -->
              <i class="ico ico-submit" aria-hidden="true"></i>
              <span class="sr-only">{{ running ? '停止生成' : intentButton }}</span>
            </button>
            <!-- 欢迎页只留"上传 + 提交"：开关组整块不渲染（理由见上面 `minimal` 那段）。 -->
            <div v-if="!props.minimal" class="composer-switches">
              <!-- 「深度思考」：**就是**设置面板里那个「思考强度」（见上面 `deepThinking`）。 -->
              <button
                type="button"
                data-test="deep-thinking"
                class="composer-pill"
                :aria-pressed="deepThinking"
                :disabled="runBlocked"
                title="与模型设置里的「思考强度」是同一处：关＝off，开＝low"
                @click="toggleDeepThinking()"
              >
                <i class="ico ico-reasoning" aria-hidden="true"></i>
                <span class="pill-lbl">深度思考</span>
              </button>
              <!--
                「智能搜索」：这颗开关写的是**偏好**，不是这一次生不生效。所以它只有
                "正在跑"、"偏好正在存"、"图已经在了（再搜也没有地方放引用）"三种情形下
                不可点。

                早先 `:disabled` 绑了 `externalSearchApplies`，于是带材料或改图时这颗
                胶囊是死的——用户点它没反应、绿框也不出现，读起来就是"智能搜索无法启用"。
                反过来，生成完之后它又一直亮着可点：那时整张图已经落地，再开一次也
                不会有任何一次外网往返，那颗亮着的胶囊是空的。

                `title` 只写开关自己的意思。原来它挂过一整句"会先联网搜一轮，资料会变成
                能点回原文的引用（约 4 秒）"——那是版面说明，被用户划掉的那一类。
              -->
              <label
                class="composer-pill"
                :aria-pressed="prefs.externalSearchEnabled"
                title="没有附材料时，先去网上搜一轮资料"
              >
                <input
                  type="checkbox"
                  class="sr-only"
                  :checked="prefs.externalSearchEnabled"
                  :disabled="runBlocked || intentState !== 'create' || prefs.saving === EXTERNAL_SEARCH_PREF_KEY"
                  data-test="external-search"
                  @change="toggleExternalSearch(($event.target as HTMLInputElement).checked, $event)"
                />
                <Globe :size="13" :stroke-width="1.9" aria-hidden="true" />
                <span class="pill-lbl">智能搜索</span>
              </label>
              <!--
                「图谱」：同样是写偏好的开关，判据压在联网检索之下——入图吃的材料
                来自外部检索，搜索关着时这一步根本不会跑（见 `graphIngestState`）。
                部署方在环境变量里关掉 `MINDMAP_GRAPH_INGEST` 时它也改不动任何东西，
                那一层由后端裁决（`/api/health` 的 `graph_ingest`），界面上如实说明。
                所以"点亮"读的是 `graphIngestAvailable`（两半取与），不是偏好本身：
                原来读偏好，部署闸关着时它是一颗绿色的"已开启"，而用户勾着它等十几秒
                什么也没多出来——那是这条界面里最坏的一种谎。
              -->
              <label
                class="composer-pill"
                data-test="graph-ingest-pill"
                :aria-pressed="prefs.graphIngestAvailable"
                :title="graphIngestHint"
              >
                <input
                  type="checkbox"
                  class="sr-only"
                  :checked="prefs.graphIngestEnabled"
                  :disabled="runBlocked || prefs.saving === GRAPH_INGEST_PREF_KEY"
                  data-test="graph-ingest"
                  @change="toggleGraphIngest(($event.target as HTMLInputElement).checked, $event)"
                />
                <Network :size="13" :stroke-width="1.9" aria-hidden="true" />
                <span class="pill-lbl">图谱</span>
              </label>
              <!--
                拆解方式与图型的入口。原来这一整行是常驻的 `<details>`，现在收成一颗
                胶囊：常态只显示当前选的是哪两样（如 `通用 · 自动判断`），点开才浮出
                那一层。

                触发胶囊用 `data-test="composer-options"`，浮层用 `composer-options-panel`：
                点外收起要判"落在自己身上了吗"，两者都得认，所以两个名字都留着。
              -->
              <button
                v-if="intentState === 'create'"
                type="button"
                data-test="composer-options"
                class="composer-pill"
                :aria-expanded="optionsOpen"
                :disabled="runBlocked"
                title="选拆解方式与图型"
                @click="optionsOpen = !optionsOpen"
              >
                <SlidersHorizontal :size="13" :stroke-width="1.9" aria-hidden="true" />
                <span class="pill-lbl">{{ optionsChipLabel }}</span>
              </button>
              <!--
                「检查与建议」：手动跑一次 `/optimization/suggest`（它内部就调 `check`，
                响应对里带 `diagnostics`，所以不需要再打一遍 `/check`）。

                名字与返回值对齐：它给回来的**不只是结构问题**——还有 dedupe / expand
                那几类建议、补关系那一层，以及带上材料之后的引用核验。叫「检查结构」
                是低报，用户会以为点了只得到"结构对不对"。

                自动那次（生成落地之后）只跑 check、不带材料；这里**带上材料**，所以
                后端会连第三层引用核验一起做——那是"点引用能跳回原文"的依据。

                **只在画布上有图时出现**：没有图就没有检查对象，摆一个点了没反应的按钮
                比不摆更糟。数字只在有 warn / 建议时出现。
              -->
              <button
                v-if="store.content"
                type="button"
                data-test="structure-check-run"
                class="composer-pill"
                :class="structureAlert > 0 ? 'is-warn' : ''"
                :disabled="runBlocked || structure.busy"
                :title="structureAlert > 0
                  ? `有 ${structureAlert} 处值得看一眼，打开右侧逐条看`
                  : '检查结构、引用与可改进处，只读'"
                @click="runStructureCheck"
              >
                <ListChecks :size="13" :stroke-width="1.9" aria-hidden="true" />
                <span class="pill-lbl">{{ structure.busy ? '检查中…' : structureAlert > 0 ? `检查与建议 · ${structureAlert}` : '检查与建议' }}</span>
              </button>
            </div>
            <button
              type="button"
              data-test="attach"
              class="composer-icon attach"
              :disabled="runBlocked"
              aria-label="上传文件"
              title="上传文件"
              @click="pickFiles"
            >
              <!-- 纸夹不是品牌资产，用图标库。尺寸与描边由 `.composer-icon > svg` 统一。 -->
              <Paperclip :size="18" :stroke-width="1.75" aria-hidden="true" />
            </button>
            <!--
              回形针弹的就是它。**常驻 DOM**（不再挂在材料面板里）：放进去的那一刻面板没了，
              若还一起没掉，`fileInput.value` 永远是 `null`，回形针就变成一个点了没反应的图标。
            -->
            <input
              ref="fileInput"
              type="file"
              multiple
              class="hidden"
              :accept="FILE_ACCEPT"
              aria-hidden="true"
              tabindex="-1"
              data-test="attach-input"
              @change="onPickMaterials"
            />
            <button
              type="button"
              data-test="voice-toggle"
              class="composer-icon voice"
              :aria-pressed="voiceMode"
              :disabled="runBlocked"
              :aria-label="voiceMode ? '切回键盘输入' : '语音输入'"
              :title="voiceMode ? '切回键盘输入' : '语音输入（按住说话）'"
              @click="toggleVoice"
            >
              <template v-if="voiceMode">⌨</template>
              <i v-else class="ico ico-mic" aria-hidden="true"></i>
            </button>
          </div>

          <!--
            状态行：失败 / 部分完成 / 冲突 / 成功。**运行中不渲染**——那一轮的进度写在
            上面的提示行里，同一个位置不摆两块"正在进行中"。

            **欢迎页不渲染它。** 它排在按钮行**之后**，而容器是底对齐的，所以它一出现
            就把提交按钮往上顶——实测顶了 271.6px（卡片从 133 涨到 281）。方案 §5.2 的
            原话是"提交按钮就是用户眼睛跟着的那个东西，它不动"；而这一屏的状态最多只活
            600ms，之后就切到工作页，那边有完整的状态行与提示条。让一行只存在半秒的
            文字把按钮顶上去，是把"无缝"换成了"看得见进度"——这两者里这一屏只要前者。
          -->
          <div
            v-if="statusKind && statusKind !== 'running' && !props.minimal"
            data-test="run-status"
            aria-live="polite"
            class="composer-note flex items-center gap-2 rounded-control border px-2 py-1.5 text-xs"
            :class="statusTone"
          >
            <span class="h-2 w-2 shrink-0 rounded-full" :class="statusDot" aria-hidden="true" />
            <span class="min-w-0 flex-1 truncate font-medium" :title="statusText" data-test="run-status-text">
              {{ statusText }}
            </span>
            <button
              v-for="action in statusActions"
              :key="action.key"
              type="button"
              :data-test="action.test"
              class="shrink-0 rounded-control border border-line-strong bg-white px-2 py-0.5 text-2xs hover:bg-hover"
              @click="action.run()"
            >{{ action.label }}</button>
            <button
              v-if="showDetailAction && agentHasDetail"
              type="button"
              data-test="run-status-detail"
              class="shrink-0 rounded-control px-2 py-0.5 text-2xs underline decoration-dotted underline-offset-2 hover:bg-white/60"
              :title="detailTitle"
              @click="emit('detail')"
            >{{ detailLabel }}</button>
          </div>

          <!--
            「上次没接住的结果」：**独立一条**，与上面那行状态并存。

            它以前是 `statusKind` 里的 `info`，排在 `ok` 后面。于是"刚生成成功、
            上一次的结果还没保存"这种最普通的情形下，它被状态行遮住，随后跟着对话框
            一起淡出——`runs` 表里那份结果从"该被捡回来"变成"没人知道它在"。
            它是一件**等用户做决定**的待办（载入 / 不用了），不是"此刻的状态"，
            所以不能被抢位。但它**不**参与淡出判定：那是实测之后放弃的。
          -->
          <div
            v-if="resumable && !props.minimal"
            data-test="resumable-notice"
            aria-label="上次的生成结果"
            aria-live="polite"
            class="composer-note flex items-center gap-2 rounded-control border border-accent-edge bg-accent-wash px-2 py-1.5 text-xs text-accent-deep"
          >
            <span class="h-2 w-2 shrink-0 rounded-full bg-accent" aria-hidden="true" />
            <span class="min-w-0 flex-1 truncate font-medium" :title="resumableText">
              {{ resumableText }}
            </span>
            <button
              v-for="action in resumableActions"
              :key="action.key"
              type="button"
              :data-test="action.test"
              class="shrink-0 rounded-control border border-accent-edge bg-white px-2 py-0.5 text-2xs hover:bg-accent-wash"
              @click="action.run()"
            >{{ action.label }}</button>
          </div>

          <!-- `role="status"` 只该有一个来源：这一行。生成中不渲染——进度已经写在提示行。 -->
          <p
            v-if="showStatus && statusKind !== 'running' && !props.minimal"
            role="status"
            class="composer-note text-2xs leading-tight text-ink-mute"
          >{{ store.status }}</p>
        </div>
      </ComposerBox>
    </div>
  </div>
</template>
