<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue';

import type { SaveModelSettingsRequest, TestModelSettingsRequest } from '../api/types';
import { useAuthStore } from '../stores/auth';
import {
  SETTING_SOURCE_PUBLIC,
  SETTING_SOURCE_UNBOUND,
  apiKeyPlaceholder,
  settingSourceLabel,
  useSettingsStore,
} from '../stores/settings';

/**
 * 模型设置面板：在页面里配好模型服务，**不碰环境变量、不重启**。
 *
 * 这个面板存在的理由：之前换一把密钥要 ssh 上服务器改 `.env` 再重启进程，而重启会
 * 打断正在跑的长图（一次生成可能几十秒）。有了它，改完立刻生效——后端每次调用都
 * 重新读一次配置，没有进程内缓存。
 *
 * 四件必须做对的事，每一件都对应一种"看起来能用、实际是错的"界面：
 *
 * 1. **密钥框留空 = 不改**。框里显示的是打码值（`…abcd`），用户不动它就提交空串；
 *    后端把空串当"不改"，要清空必须显式点「清除密钥」。反过来做（空串=清空）的话，
 *    每次改个模型名就会把密钥抹掉一次，而界面上只显示"已保存"。
 * 2. **只发改过的字段**。表单一打开就用"当前生效值"填好，那些值可能来自环境变量。
 *    把整张表原样 PUT 回去，等于把环境变量里的值搬进库里——之后改环境变量不再生效，
 *    而用户什么都没做。所以脏字段在这里算。
 * 3. **`demo` 模式要说出来**。`MINDMAP_LLM_MODE=demo` 时 agent 走占位内容、视觉
 *    提取直接拒绝：面板里填什么都不会调模型。不说的话用户会以为是密钥或地址填错了。
 * 4. **密钥永不明文回显**。只有打码值；用户新打的那一段只活在这个组件的局部状态里，
 *    保存成功就丢掉。
 *
 * 「测试连接」发的是 `max_tokens=1` 的一次 ping——验地址/密钥/模型名，花费大约一个
 * token。它也可以用**还没保存**的值，所以"填了先测、测通了再存"是通的。
 *
 * 思考档位是**用户自己管的那份列表**（默认五档 off/low/medium/high/max 起步），
 * 不再向供应商探测——垃圾值探测只对 Command Code 有效、换别家直接报错
 * （2026-11-28 实测，已废弃）。平时是下拉；点「编辑」全部变成输入框，
 * 改值、清空一格即删，按下面的「保存」退出编辑。
 */

const settingsStore = useSettingsStore();
const authStore = useAuthStore();

/** 面板是覆盖式浮层：`fixed` 挂在最上面，不参与主区 flex，开合不改变画布宽度。 */
const emit = defineEmits<{ close: [] }>();

/** 表单三个可编辑字段。初值来自"当前生效值"（可能来自环境变量）。 */
const baseUrl = ref('');
const apiKey = ref('');
const model = ref('');
/** 登录用户挑的思考档位；空串 = 沿用服务商默认（不发键）。 */
const reasoningEffort = ref('');
/** 打开面板时的快照，用来算"改了哪几个字段"。 */
const initial = ref({ base_url: '', model: '', reasoning_effort: '' });

/**
 * 档位编辑态：`effortDraft` 是编辑中的列表副本（空格子 = 删除该档位）。
 * 编辑只改这份副本，按「保存」才整表提交——否则一格手滑就真改了生效配置。
 */
const editingEfforts = ref(false);
const effortDraft = ref<string[]>([]);

/**
 * "按下 + 松开都在遮罩上"才算点遮罩。只看 click 会把从卡片里拖出去的松手当成
 * 关闭——那次 click 的目标恰好是遮罩（见模板上的注释）。卡片里的任何按下都把
 * 这个标志清掉，防止一次没消费掉的真遮罩按下替后来的拖拽背书。
 */
const backdropPressed = ref(false);

function onBackdropClick(): void {
  if (backdropPressed.value) emit('close');
  backdropPressed.value = false;
}

const baseUrlInput = ref<HTMLInputElement | null>(null);

const view = computed(() => settingsStore.settings);

/**
 * 游客的只读视图。
 *
 * 游客额度（每人每天 3 次）走的是**部署方**的密钥与免费模型，面板里那四个输入框
 * 对他全是"填了也用不上"的假入口：改地址改不动免费档的选取，填密钥没有意义还
 * 可能把自己的值存进库里顶掉兜底。与其给一片会误导的表单，不如只读模型名加一句
 * 说明——需要配置能力的出口是注册，不是乱填。
 */
const guestOnly = computed(() => authStore.kind === 'guest');

/**
 * 免费模式：这次生成借的是**本站的公共密钥**（`api_key_source === 'public'`）。
 *
 * 判据只用密钥来源这一条。早先判 `model_source === 'free'`，但那个来源已废除——
 * 后端不再做"免费模型发现/替换"，借用者的模型名与思考强度都钉死为本站共享配置，
 * `model_source` 不会再出现 `'free'`（按旧判据写，这一整块免费档 UI 会全部失灵）。
 * 界面上只显示、不提供编辑：档位是共享配置钉死的。
 */
const isFreeTier = computed(() => view.value?.api_key_source === SETTING_SOURCE_PUBLIC);

/**
 * 「先用免费额度」开关（2026-12-04）。
 *
 * 只有**已经存了自己密钥**的人需要这个开关：没存密钥的人本来就只有免费档一个
 * 选项，给他一个"关掉"的开关只会关出一个生成不了的配置。游客干脆没有表单
 * （见 `guestOnly`），所以开关挂在密钥那一栏下面，不另起一块。
 *
 * `prefer_free` 是偏好本身，`api_key_source === 'public'` 是它**这一次生效**的
 * 结果——两者在"今天额度用完、这次回落到自己的密钥"时分叉：开关还开着（明天
 * 继续用免费），而这次实际用的是自己的配置。界面必须同时显示这两件事，否则
 * "余额 0 却生成成功"会被当成计数坏了。
 */
const preferFree = computed(() => view.value?.prefer_free === true);
/** 自己那把密钥还在库里（免费档下它不被使用，但也没被删掉）。 */
const keySaved = computed(() => view.value?.api_key_saved === true);
/** 本站公共免费档配好了没有；没配好时这个开关没有落点。 */
const freeTierAvailable = computed(() => view.value?.free_tier_available === true);
/** 今天还剩几次；`null` = 这次没有免费档（不是"0 次"，0 次会说"用完了"）。 */
const freeQuotaRemaining = computed(() => view.value?.free_quota_remaining ?? null);
/** 每人每天几次：由后端给（部署方可能把 `MINDMAP_FREE_QUOTA_LIMIT` 改成别的数），
 *  写死 3 会得到"剩余 5/每天 3 次"。 */
const freeQuotaLimit = computed(() => view.value?.free_quota_limit ?? null);
const freeQuotaUsedUp = computed(
  () => freeTierAvailable.value && (freeQuotaRemaining.value ?? 0) <= 0,
);
/** 只有两种情况值得显示这个开关：有自己密钥、且本站有免费档。 */
const preferFreeVisible = computed(() => keySaved.value && freeTierAvailable.value);
/**
 * 开关什么时候点不动：保存中；或者今天已经用完、而用户正想**打开**它。
 *
 * 已经开着、余额变成 0 的那种状态允许关掉——不让人关，等于把人锁在一个
 * 注定回落的状态里，只能等第二天。
 */
const preferFreeLocked = computed(
  () => settingsStore.saving || (freeQuotaUsedUp.value && !preferFree.value),
);
const preferFreeHint = computed(() => {
  if (freeQuotaUsedUp.value && !preferFree.value) return '今天次数已用完，明天恢复。';
  if (preferFree.value) return '当前用本站免费额度，你的密钥已保存但未启用。用完额度会自动改用你的密钥。';
  return '开启后优先用本站免费额度，用完自动改用你自己的密钥。';
});

/** 切换偏好：单独一次 PUT，不混进下面的 dirty 表单（那个表单只发改过的字段）。 */
async function togglePreferFree(): Promise<void> {
  if (preferFreeLocked.value) return;
  const saved = await settingsStore.save({
    clear_api_key: false,
    prefer_free: !preferFree.value,
  });
  if (saved) fillFrom(saved);
}

/**
 * 下拉的选项就是后端 `GET` 给的 `reasoning_effort_options`：非免费档是用户自己
 * 管的那份（没自定义过 = 内置默认五档），免费档是共享配置钉死的那份（只读）。
 * 空数组 = 界面不显示下拉（别自己编）。
 */
const effortOptions = computed(() => view.value?.reasoning_effort_options ?? []);

/** 下拉里每个档位的人话。`none` 排在最前（目录声明了它就能关思考）。 */
function effortLabel(word: string): string {
  const labels: Record<string, string> = {
    none: '关闭思考（最省）',
    minimal: '极简',
    low: '较低',
    medium: '中等',
    high: '较高',
    xhigh: '很高',
    max: '最大（最费）',
  };
  return labels[word] ?? word;
}

const canClearKey = computed(() => view.value?.api_key_set === true);

/**
 * 密钥还在库里，但它是给**旧地址**存的（后端判据在 `store._binding_of`）。
 *
 * 这时后端不交出这把密钥，`api_key_set` 是 `false`、占位符里也没有打码值。界面上
 * 如果只说"未配置"，用户会去供应商后台重开密钥。要在这里说清"重新粘一次就行"。
 */
const keyUnbound = computed(() => view.value?.api_key_source === SETTING_SOURCE_UNBOUND);

/**
 * 当前这个人能不能写**全站共享配置**（部署方 = 这台机器上第一个注册的账号）。
 *
 * 只有他能看到那一块。给所有人显示一个点了就 403 的按钮，比看不见更糟——用户会
 * 以为是网络问题。
 */
const canEditInstance = computed(() => view.value?.can_edit_instance === true);
/** 共享那一行现在配好没有。没配好时借它兜底的人（游客、新账号）根本生成不了。 */
const instanceConfigured = computed(() => view.value?.instance?.configured === true);

/** 有哪几个字段真被改过。空对象 = 什么都不用发。 */
const dirty = computed(() => {
  const body: SaveModelSettingsRequest = { clear_api_key: false };
  const start = initial.value;
  if (guestOnly.value) return body;
  if (baseUrl.value.trim() !== start.base_url) body.base_url = baseUrl.value.trim();
  if (model.value.trim() !== start.model) body.model = model.value.trim();
  if (reasoningEffort.value !== start.reasoning_effort) {
    body.reasoning_effort = reasoningEffort.value;
  }
  if (apiKey.value.trim()) body.api_key = apiKey.value.trim();
  return body;
});

/** 有没有实质改动。判据不含 `clear_api_key` 这个恒定键。 */
const changeCount = computed(
  () => ['base_url', 'api_key', 'model', 'reasoning_effort']
    .filter((key) => key in dirty.value).length,
);

const nothingToSave = computed(() => changeCount.value === 0);

/** 三项齐了没有（用于保存按钮的提示文案，不用于禁用——用户可能只想先存地址）。 */
const incomplete = computed(() => view.value?.configured !== true);

function fillFrom(next: typeof view.value): void {
  baseUrl.value = next?.base_url ?? '';
  model.value = next?.model ?? '';
  // 档位：`null` = 后端这次本来就不发键，界面上按"沿用默认"（空串）显示。
  reasoningEffort.value = next?.reasoning_effort ?? '';
  apiKey.value = '';
  initial.value = {
    base_url: baseUrl.value.trim(),
    model: model.value.trim(),
    reasoning_effort: reasoningEffort.value,
  };
  // 载入的新视图就是编辑基准：编辑态若还开着（保存成功会走到这里），一起收掉，
  // 免得草稿还指着已被覆盖的旧列表。
  editingEfforts.value = false;
}

onMounted(async () => {
  // 每次打开都重拉：别的标签页/别的浏览器可能刚改过，而这里显示的是"生效值"，
  // 不该是上一次打开时的快照。
  await settingsStore.load();
  fillFrom(settingsStore.settings);
  await nextTick();
  baseUrlInput.value?.focus();
});

/** 测试请求体：**优先用表单里的值**（含还没保存的关键改动），空字段回落生效值。 */
function testBody(): TestModelSettingsRequest {
  const body: TestModelSettingsRequest = {};
  if (baseUrl.value.trim()) body.base_url = baseUrl.value.trim();
  if (apiKey.value.trim()) body.api_key = apiKey.value.trim();
  if (model.value.trim()) body.model = model.value.trim();
  return body;
}

/** 手动「测试连接」：空表单也发，让后端把"三项没配齐"说清，而不是静默不动作。 */
async function runTest(): Promise<void> {
  await settingsStore.test(testBody());
}

/**
 * 进入档位编辑态：把当前生效的列表抄进草稿。列表没自定义过（选项=默认五档）
 * 也照抄——第一格想改成自己模型的真档位时，改的就是这一格。
 *
 * 没有单独的「取消」按钮：误入编辑态的出路是直接按「保存」——什么都不改时
 * 提交上去的列表与生效值相同，后端判 `changed=false`，什么都不会变。
 */
function startEditing(): void {
  effortDraft.value = effortOptions.value.length
    ? [...effortOptions.value]
    : ['off', 'low', 'medium', 'high', 'max'];
  editingEfforts.value = true;
}

/**
 * 提交档位列表并退出编辑。
 *
 * 后端按"改完之后的列表"校验档位，所以这次提交要带上档位本身：改完的列表里
 * 已经没有当前选中值时，把选中值落到一个真实存在的档位上（用户拍板的默认：
 * low，没有 low 就挑第一档，全空就清掉）——不发它，整个 PUT 会被 400 拒掉。
 */
async function saveEffortOptions(): Promise<void> {
  // 空白格 = 删除（后端同样丢弃，但这里要**先**算，选中值才有依据）。
  const next = effortDraft.value.map((word) => word.trim()).filter(Boolean);
  const body: SaveModelSettingsRequest = { clear_api_key: false, effort_options: next };
  if (reasoningEffort.value && !next.includes(reasoningEffort.value)) {
    body.reasoning_effort = next.includes('low')
      ? 'low'
      : (next[0] ?? '');
  }
  const saved = await settingsStore.save(body);
  if (saved) fillFrom(saved);
}

async function runSave(): Promise<void> {
  const body = dirty.value;
  if (nothingToSave.value) {
    // 什么都没改：不发请求，也不假装保存过。
    return;
  }
  const saved = await settingsStore.save(body);
  if (saved) fillFrom(saved);
}

/** 显式清空已保存的密钥。走 `clear_api_key`，不是"提交空串"。 */
async function clearKey(): Promise<void> {
  const saved = await settingsStore.clearApiKey();
  if (saved) fillFrom(saved);
}

/**
 * 把上面填的这份存成**全站共享配置**（只有部署方看得到这个按钮）。
 *
 * 语义是整个覆盖，不是合并："共享配置 = 这一份"。所以这里有的两项都带上——
 * `base_url` / `model` 用当前表单值（空串就是清掉），密钥只有用户真打了才带
 * （空串在后端是"不改"，所以没打字时共享那份的密钥原样留着）。
 *
 * 面板上已经不再提供「深度思考用的模型名」这个输入，所以这里也不发 `deep_model`：
 * 后端对省略字段的语义是"不改"，库里若还留着旧值就保持原样，不用一个界面上看不见
 * 的表单值把它覆盖掉。
 *
 * 为什么不给所有人一个"保存到哪一行"的单选：绝大多数人只有自己那一份，多一个选择
 * 只会让他们犹豫；而写共享行是部署时才做一次的动作。
 */
async function saveAsInstance(): Promise<void> {
  const body: SaveModelSettingsRequest = {
    clear_api_key: false,
    scope: 'instance',
    base_url: baseUrl.value.trim(),
    model: model.value.trim(),
  };
  // 部署方在共享行上挑的档位也一起存（空串 = 不发键）。目录没给档位时下拉不显示、
  // `reasoningEffort` 保持快照值，存什么都不会变。
  body.reasoning_effort = reasoningEffort.value;
  if (apiKey.value.trim()) body.api_key = apiKey.value.trim();
  const saved = await settingsStore.save(body);
  if (saved) fillFrom(saved);
}

/** `result.message` 的类型：`ok` 决定颜色，`status` 决定要不要补一句"HTTP 码"。 */
const resultTone = computed(() => {
  const result = settingsStore.result;
  if (!result) return '';
  return result.ok ? 'text-emerald-700' : 'text-rose-700';
});

/**
 * 测试结论的展示文本。
 *
 * 后端那句话是给排障的人写的（「服务端原话：…」）；面板上读它的是用户，所以只把
 * 内部口吻换掉，**内容一个字不删**——那段正文正是判断"密钥、地址还是模型名错了"
 * 的唯一线索。
 */
const resultMessage = computed(
  () => (settingsStore.result?.message ?? '').replace(/服务端原话/g, '服务端说明'),
);

/**
 * 状态码最多出现一次。
 *
 * 后端常见形态是句子里已经写了「HTTP 400」，模板外面再补一遍就成了
 * 「…（HTTP 400）。（HTTP 400）」。重复的那个不提供任何新信息，只是噪音。
 */
const resultStatusSuffix = computed(() => {
  const result = settingsStore.result;
  if (!result?.status) return '';
  if (resultMessage.value.includes(`HTTP ${result.status}`)) return '';
  return `（HTTP ${result.status}）`;
});

/**
 * `updated_at` 是带 `Z` 的 ISO 串（UTC）。直接摆出来的话用户要自己在脑子里换算
 * 时区，所以按**本地时区**格式化成 `YYYY-MM-DD HH:mm`；解析不了就原样显示——
 * 显示一个瞎猜的时间比显示原始串更坏。
 */
function formatSavedAt(value: string): string {
  const when = new Date(value);
  if (Number.isNaN(when.getTime())) return value;
  const pad = (part: number) => String(part).padStart(2, '0');
  return `${when.getFullYear()}-${pad(when.getMonth() + 1)}-${pad(when.getDate())} `
    + `${pad(when.getHours())}:${pad(when.getMinutes())}`;
}

/** 面板根节点，给焦点圈定用。 */
const panel = ref<HTMLElement | null>(null);

/**
 * 把 Tab 圈在面板里。
 *
 * `role="dialog" aria-modal="true"` 告诉读屏"这之外的东西不可达"，但键盘 Tab 不会
 * 读 aria：不接住的话焦点会跑到遮罩背后的画布与顶栏，用户看着面板还在、按键却已
 * 经操作别处了。与知识库抽屉（`App.vue` 的 `trapLibraryFocus`）同一套做法。
 */
function trapFocus(event: KeyboardEvent): void {
  if (event.key !== 'Tab') return;
  const root = panel.value;
  if (!root) return;
  const focusable = Array.from(root.querySelectorAll<HTMLElement>(
    'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])',
  )).filter(element => !element.hasAttribute('disabled'));
  if (focusable.length === 0) return;
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  const active = document.activeElement;
  const inside = active instanceof HTMLElement && root.contains(active);
  if (event.shiftKey && (!inside || active === first)) {
    event.preventDefault();
    last.focus();
    return;
  }
  if (!event.shiftKey && (!inside || active === last)) {
    event.preventDefault();
    first.focus();
  }
}
</script>

<template>
  <!--
    遮罩 + 居中卡片。点遮罩关闭，`@click.stop` 挡住卡片内部的冒泡——
    少了那个 stop，点任何输入框都会把面板关掉。

    关闭还要求**按下也发生在遮罩上**：从卡片里按住拖到遮罩上松手（选词、拖动
    文本都可能这么干），浏览器把 click 派发到按下/松开两目标的公共祖先——恰好
    是遮罩。只看 click 会把这次拖拽当成"点遮罩"，面板在用户不想关的时候消失。
  -->
  <div
    class="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/30 p-4"
    data-test="settings-backdrop"
    @mousedown.self="backdropPressed = true"
    @click.self="onBackdropClick"
  >
    <section
      ref="panel"
      role="dialog"
      aria-modal="true"
      aria-label="模型设置"
      data-test="settings-panel"
      class="relative max-h-full w-full max-w-lg overflow-auto rounded-lg border border-slate-200 bg-white p-4 text-sm shadow-xl"
      @click.stop
      @mousedown="backdropPressed = false"
      @keydown="trapFocus"
    >
      <!--
        测试加载态：点「测试连接」期间盖住整面板——测的就是表单里的值，这期间
        再改输入只会测到一半新一半旧。盖住 + 不可编辑 + `aria-busy`，
        一句话说清在等什么。
      -->
      <div
        v-if="settingsStore.testing"
        data-test="settings-detecting"
        aria-busy="true"
        class="absolute inset-0 z-10 flex items-center justify-center rounded-lg bg-white/70"
      >
        <span class="rounded-md bg-white/90 px-3 py-1.5 text-xs text-slate-500 shadow">
          检测模型可用性…
        </span>
      </div>
      <header class="mb-3 flex items-start justify-between gap-2">
        <div>
          <h2 class="text-base font-semibold text-slate-900">模型设置</h2>
          <p class="mt-0.5 text-xs text-slate-500">改完即生效。</p>
        </div>
        <button
          type="button"
          data-test="settings-close"
          class="rounded-md border border-slate-200 px-2 py-1 text-xs text-slate-600 hover:bg-slate-50"
          aria-label="关闭模型设置"
          @click="emit('close')"
        >✕</button>
      </header>

      <!--
        demo 模式的提示必须比"未配置"更靠上：这两种情况在界面上长得一样（都会生成
        一张占位图），但原因完全不同，改的地方也不同。
      -->
      <p
        v-if="settingsStore.isDemoMode"
        data-test="settings-demo-hint"
        class="mb-3 rounded-md bg-amber-50 px-2 py-1.5 text-xs leading-relaxed text-amber-800"
      >
        当前后端是演示模式（<code>MINDMAP_LLM_MODE=demo</code>）：即使下面填好了，生成仍会用占位内容、
        图片提取也会被拒绝。要真正调用模型，需要把它设为 <code>model</code> 并重启一次后端。
      </p>

      <p v-if="settingsStore.error" data-test="settings-error" class="mb-3 rounded-md bg-rose-50 px-2 py-1.5 text-xs text-rose-700">
        {{ settingsStore.error }}
      </p>

      <!-- 保存成功、但有件事该说：通常是地址刚被改过，上次「测试连接」的结论
           对新地址不成立。用中性色而不是红色——保存本身是成功的。 -->
      <p
        v-if="settingsStore.notice"
        data-test="settings-notice"
        class="mb-3 rounded-md bg-sky-50 px-2 py-1.5 text-xs leading-relaxed text-sky-800"
      >
        {{ settingsStore.notice }}
      </p>

      <p v-if="settingsStore.loading" class="mb-3 text-xs text-slate-400">正在读取当前配置…</p>

      <!--
        游客是只读的：免费额度走部署方的密钥与免费模型，下面四个输入框对他全是
        "填了也用不上"的假入口。只读模型名加一句说明，出口是注册而不是乱填。
      -->
      <section
        v-if="guestOnly"
        data-test="settings-guest"
        class="flex flex-col gap-2"
      >
        <div class="flex flex-col gap-1">
          <span class="flex items-baseline justify-between gap-2">
            <span class="text-xs font-medium text-slate-600">当前使用的模型</span>
            <span class="text-[11px] text-slate-400">{{ settingSourceLabel(view?.model_source ?? 'unset') }}</span>
          </span>
          <span
            data-test="settings-guest-model"
            class="rounded-md border border-slate-200 bg-slate-50 px-2 py-1.5 text-xs text-slate-700"
          >{{ view?.model || '（还没配好，请联系部署方）' }}</span>
        </div>
        <p class="text-[11px] leading-relaxed text-slate-500" data-test="settings-guest-hint">
          注册后可配置模型
        </p>
      </section>

      <template v-else>
      <div class="flex flex-col gap-3">
        <label class="flex flex-col gap-1">
          <span class="flex items-baseline justify-between gap-2">
            <span class="text-xs font-medium text-slate-600">服务地址</span>
            <span class="text-[11px] text-slate-400">{{ settingSourceLabel(view?.base_url_source ?? 'unset') }}</span>
          </span>
          <input
            ref="baseUrlInput"
            v-model="baseUrl"
            type="url"
            inputmode="url"
            autocomplete="off"
            spellcheck="false"
            data-test="settings-base-url"
            placeholder="https://api.deepseek.com/v1"
            class="rounded-md border border-slate-300 px-2 py-1.5 text-xs text-slate-800 outline-none focus:border-slate-500"
          />
          <!-- 一句话说清地址该填到哪一层：填到 /v1 那一层，实际请求的是它 + 
               `/chat/completions`。 -->
          <span class="text-[11px] leading-relaxed text-slate-500" data-test="settings-base-url-hint">
            请求格式：<code class="text-slate-600">&lt;服务地址&gt; + /chat/completions</code>
          </span>
        </label>

        <label class="flex flex-col gap-1">
          <span class="flex items-baseline justify-between gap-2">
            <span class="text-xs font-medium text-slate-600">密钥</span>
            <span class="text-[11px] text-slate-400">{{ settingSourceLabel(view?.api_key_source ?? 'unset') }}</span>
          </span>
          <!--
            `type="password"`：即使打的是新密钥也不明文留在屏幕上。
            `autocomplete="off"`：否则浏览器的密码管理器会把它当成登录框去填。
          -->
          <input
            v-model="apiKey"
            type="password"
            autocomplete="off"
            spellcheck="false"
            data-test="settings-api-key"
            :placeholder="apiKeyPlaceholder(view)"
            class="rounded-md border border-slate-300 px-2 py-1.5 text-xs text-slate-800 outline-none focus:border-slate-500"
          />
          <!-- 「清除已保存的密钥」这个按钮本身就说明了留空的含义，不再多写一行说明。
               免费档下它是禁用的：库里那把密钥还在、只是当前不生效（公共密钥在跑），
               这时点"清除"删的是一把用户可能明天还想用的密钥，而界面上看不出区别。 -->
          <span v-if="canClearKey" class="flex flex-col items-end gap-1">
            <span :title="isFreeTier && keySaved ? '当前在用免费额度，密钥已保存但未启用' : ''">
              <button
                type="button"
                data-test="settings-clear-key"
                class="rounded border border-rose-200 px-2 py-0.5 text-[11px] text-rose-700 hover:bg-rose-50 disabled:opacity-40"
                :disabled="settingsStore.saving || (isFreeTier && keySaved)"
                @click="clearKey"
              >清除已保存的密钥</button>
            </span>
            <span
              v-if="isFreeTier && keySaved"
              data-test="settings-clear-key-hint"
              class="text-[11px] text-slate-400"
            >当前在用免费额度，密钥已保存但未启用</span>
          </span>
          <!--
            密钥与地址是绑定的：库里那把只为**存它时的那个地址**保存。地址一改，
            那把密钥就不再交出——这时的正确动作是重新粘一次，而不是去供应商后台
            重开一把（库里那把一直是好的）。这句话必须说在这里，因为界面上别的
            地方只会显示"未配置"，那读起来像密钥丢了。
          -->
          <span
            v-if="keyUnbound"
            data-test="settings-key-unbound"
            class="rounded-md bg-amber-50 px-2 py-1.5 text-[11px] leading-relaxed text-amber-800"
          >
            当前生效的地址与这把密钥当初保存时的地址不同——站点切换共享配置或地址被改过都会这样。确认当前地址可信后，把密钥重新粘贴一次即可。
          </span>
        </label>

        <!--
          「优先使用本站免费额度」开关（2026-12-04）。
          要点：余额按**每天 3 次**说（不按 IP/设备说，用户不关心桶的键）；
          用完时开关置灰并说"明天恢复"；已经开着的人仍允许关掉。
        -->
        <div
          v-if="freeTierAvailable"
          data-test="settings-prefer-free-row"
          class="flex flex-col gap-1 rounded-md border border-slate-200 bg-slate-50 px-2 py-1.5"
        >
          <div v-if="preferFreeVisible" class="flex items-center justify-between gap-2">
            <span class="text-xs text-slate-700">优先使用本站免费额度</span>
            <button
              type="button"
              role="switch"
              data-test="settings-prefer-free"
              class="relative h-5 w-9 shrink-0 rounded-full border transition-colors disabled:opacity-40"
              :class="preferFree ? 'border-emerald-500 bg-emerald-500' : 'border-slate-300 bg-slate-200'"
              :aria-checked="preferFree ? 'true' : 'false'"
              :aria-label="preferFree ? '关闭免费额度优先' : '开启免费额度优先'"
              :disabled="preferFreeLocked"
              @click="togglePreferFree"
            >
              <span
                class="absolute top-0.5 h-4 w-4 rounded-full bg-white shadow"
                :class="preferFree ? 'left-4' : 'left-0.5'"
              />
            </button>
          </div>
          <p data-test="settings-free-remaining" class="text-[11px] text-slate-500">
            剩余免费次数：{{ freeQuotaRemaining ?? 0 }}/每天 {{ freeQuotaLimit ?? 0 }} 次<span v-if="freeQuotaUsedUp">；今天已用完，明天恢复</span>
          </p>
          <p
            v-if="preferFreeVisible"
            data-test="settings-prefer-free-hint"
            class="text-[11px] leading-relaxed"
            :class="freeQuotaUsedUp && !preferFree ? 'text-amber-700' : 'text-slate-500'"
          >{{ preferFreeHint }}</p>
        </div>

        <label class="flex flex-col gap-1">
          <span class="text-xs font-medium text-slate-600">模型名</span>
          <!--
            免费模式下置为 disabled：框里显示的是共享配置钉死的模型名，改它不会生效
            （后端对借用者忽略 model）。不禁用的话用户会以为自己改成了——这个"保存了
            却没生效"被当成 bug 报过。非免费模式一个属性都不加。
            **部署方例外**（2026-12-05）：部署方没有"关掉免费开关"这条路——开关只在
            存了自己的密钥后才出现，而部署方恰恰可以不存。可他对免费档用的就是自己
            那份共享配置：这个表单就是共享配置的编辑器，模型名必须让他改（改完走
            「存为共享配置」发布到全站）。借用者照旧禁用。
          -->
          <input
            v-model="model"
            type="text"
            autocomplete="off"
            spellcheck="false"
            data-test="settings-model"
            placeholder="deepseek-chat"
            :disabled="isFreeTier && !canEditInstance"
            class="rounded-md border border-slate-300 px-2 py-1.5 text-xs text-slate-800 outline-none focus:border-slate-500"
          />
          <!-- 免费模式说明：借用者读到的是"这个名字不归你改"；部署方读到的则是
               "你改的就是全站那份"。同一处两个说法，因为两边对同一个框的预期不同。 -->
          <span
            v-if="isFreeTier"
            data-test="settings-model-free-hint"
            class="text-[11px] leading-relaxed text-slate-500"
          >
            {{ canEditInstance
              ? '这是本站共享配置的模型名；改完用「存为共享配置」发布到全站。'
              : '借用本站共享配置，模型名由共享配置决定；思考强度跟随「深度思考」开关。' }}
          </span>
        </label>

        <!--
          思考强度。选项是**用户自己管的那份列表**（默认五档起步），不是问供应商
          要的——垃圾值探测只对 Command Code 有效，已废弃。平时是下拉；「编辑」
          把所有档位变成输入框，改值、清空一格即删，按下面的「保存」退出。
        -->
        <label v-if="isFreeTier" class="flex flex-col gap-1">
          <span class="text-xs font-medium text-slate-600">思考强度</span>
          <span
            data-test="settings-effort-free"
            class="rounded-md border border-slate-200 bg-slate-50 px-2 py-1.5 text-xs text-slate-700"
          >免费模式：思考强度跟随「深度思考」开关（关闭 = none，开启 = low）</span>
        </label>
        <div v-else class="flex flex-col gap-1">
          <span class="flex items-baseline justify-between gap-2">
            <span class="text-xs font-medium text-slate-600">思考强度（可选）</span>
            <button
              v-if="!editingEfforts"
              type="button"
              data-test="settings-effort-edit"
              class="text-[11px] text-slate-500 underline decoration-dotted hover:text-slate-700"
              title="编辑档位"
              @click="startEditing"
            >编辑</button>
          </span>
          <select
            v-if="!editingEfforts && effortOptions.length > 0"
            v-model="reasoningEffort"
            data-test="settings-effort"
            class="rounded-md border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-800 outline-none focus:border-slate-500"
          >
            <option value="" data-test="settings-effort-default">沿用服务商默认</option>
            <option
              v-for="word in effortOptions"
              :key="word"
              :value="word"
            >{{ effortLabel(word) }}</option>
          </select>
          <template v-if="editingEfforts">
            <div class="flex flex-col gap-1">
              <input
                v-for="(_, index) in effortDraft"
                :key="index"
                v-model="effortDraft[index]"
                type="text"
                autocomplete="off"
                spellcheck="false"
                data-test="settings-effort-input"
                placeholder="档位值"
                class="rounded-md border border-slate-300 px-2 py-1.5 text-xs text-slate-800 outline-none focus:border-slate-500"
              />
            </div>
            <span class="text-[11px] leading-relaxed text-slate-400">
              空列表恢复默认
            </span>
            <button
              type="button"
              data-test="settings-effort-save"
              class="self-start rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-40"
              :disabled="settingsStore.saving"
              @click="saveEffortOptions"
            >{{ settingsStore.saving ? '保存中…' : '保存' }}</button>
          </template>
          <p
            v-else-if="effortOptions.length === 0"
            data-test="settings-effort-unknown"
            class="text-[11px] text-slate-400"
          >
            使用服务商默认档位
          </p>
          <span v-if="!editingEfforts && effortOptions.length > 0" class="text-[11px] text-slate-400">
            思考强度过高可能导致生成时间大幅变长，建议 low。
          </span>
        </div>
      </div>
      </template>

      <!--
        全站共享配置：只有部署方看得到。

        它是游客与"还没填自己密钥的人"生成时用的那一份。不显示的话，部署方看不到
        自己配的是什么，而"游客说用不了"时无从对照。
      -->
      <section
        v-if="canEditInstance"
        data-test="settings-instance"
        class="mt-4 rounded-md border border-slate-200 bg-slate-50/60 px-3 py-2.5"
      >
        <div class="flex items-baseline justify-between gap-2">
          <h3 class="text-xs font-medium text-slate-700">本站共享配置</h3>
          <span
            class="text-[11px]"
            :class="instanceConfigured ? 'text-slate-500' : 'text-amber-700'"
            data-test="settings-instance-state"
          >
            {{ instanceConfigured ? '已配置' : '还没配好' }}
          </span>
        </div>
        <p class="mt-1 text-[11px] leading-relaxed text-slate-500">
          游客与还没配自己模型的账号，生成时用这一份。填好后点下面的按钮保存。
        </p>
        <dl class="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-[11px] text-slate-600">
          <dt class="text-slate-400">地址</dt>
          <dd class="truncate" data-test="settings-instance-base-url">{{ view?.instance?.base_url || '（空）' }}</dd>
          <dt class="text-slate-400">密钥</dt>
          <dd data-test="settings-instance-key">{{ view?.instance?.api_key_set ? view?.instance?.api_key_masked : '（空）' }}</dd>
          <dt class="text-slate-400">模型</dt>
          <dd class="truncate">{{ view?.instance?.model || '（空）' }}</dd>
        </dl>
        <button
          type="button"
          data-test="settings-save-instance"
          class="mt-2 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-40"
          :disabled="settingsStore.saving"
          :title="'保存为共享配置'"
          @click="saveAsInstance"
        >存为共享配置</button>
      </section>

      <div class="mt-4 flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-test="settings-save"
          class="rounded-md bg-slate-900 px-3 py-1.5 text-xs text-white hover:bg-slate-800 disabled:opacity-40"
          :disabled="settingsStore.saving || nothingToSave"
          :title="nothingToSave ? '没有改动' : '保存并立即生效'"
          @click="runSave"
        >{{ settingsStore.saving ? '保存中…' : '保存' }}</button>
        <button
          type="button"
          data-test="settings-test"
          class="rounded-md border border-slate-300 px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-40"
          :disabled="settingsStore.testing"
          @click="runTest"
        >{{ settingsStore.testing ? '测试中…' : '测试连接' }}</button>
        <span v-if="incomplete" class="text-[11px] text-slate-400">三项填齐即已配置</span>
      </div>

      <!-- 测试结论：成功绿、失败红。`status` 是**对端**的 HTTP 码，便于对照服务商文档；
           后端那句话里已经写了状态码时不再补一遍。 -->
      <p
        v-if="settingsStore.result"
        data-test="settings-result"
        class="mt-3 rounded-md px-2 py-1.5 text-xs leading-relaxed"
        :class="[resultTone, settingsStore.result.ok ? 'bg-emerald-50' : 'bg-rose-50']"
      >
        {{ resultMessage }}
        <span v-if="resultStatusSuffix" class="text-[11px] opacity-70">{{ resultStatusSuffix }}</span>
      </p>

      <footer class="mt-4 border-t border-slate-100 pt-2 text-[11px] leading-relaxed text-slate-400">
        <p>留空则用服务器默认配置。</p>
        <p v-if="view?.updated_at" class="mt-1" data-test="settings-updated-at">上次保存：{{ formatSavedAt(view.updated_at) }}</p>
      </footer>
    </section>
  </div>
</template>
