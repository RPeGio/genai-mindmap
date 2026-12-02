<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';

import { Trash2, X } from '@lucide/vue';

import AuthPanel from './AuthPanel.vue';
import ImportMindmap from './ImportMindmap.vue';
import PrefsPanel from './PrefsPanel.vue';
import { exportLabel, type ExportFormat } from '../api/client';
import { useAuthStore } from '../stores/auth';
import { useMindMapStore } from '../stores/mindmap';
import { usePrefsStore } from '../stores/prefs';

/**
 * `☰` 打开的左抽屉：历史导图 + 原来顶栏那一排按钮。
 *
 * 顶栏从十来个按钮瘦成三件东西（`☰` / 标题 / `+`），代价是"保存、打开、导入、导出、
 * 演示、知识库、偏好、节点详情"必须有一个新家。它们全在这里，一件不少——每一条都
 * 有 `data-test` 或原有文案，便于逐个点一遍（改版最容易出的事就是某个功能被收进
 * 抽屉之后再也没人找得到）。
 *
 * 抽屉用 `v-show` **常驻挂载**而不是 `v-if`：偏好浮层、导入按钮、导出下拉都在里面，
 * 收起来只是看不见，DOM 与键盘顺序都还在（Esc/焦点归还由 `App` 管）。
 */
const props = defineProps<{
  open: boolean;
  /** 有未保存修改时，导入会问一句——判据与行为都留在 `App`。 */
  confirmDiscard: (action: string) => boolean;
  exporting: boolean;
  exportChoice: ExportFormat | '';
  saveHint: string;
  versionLabel: string;
  modeLabel: string;
  modeTone: string;
  nodeCount: number;
  sideOpen: boolean;
  /** 开发期的布局示例（生产构建传空数组）。 */
  samples: { id: string; label: string }[];
}>();

const emit = defineEmits<{
  close: [];
  save: [];
  newMap: [];
  openList: [];
  openMap: [id: string];
  demo: [];
  library: [];
  importDone: [count: number];
  export: [format: ExportFormat];
  updateExport: [format: ExportFormat | ''],
  loadSample: [id: string];
  toggleSide: [];
  togglePrefs: [];
  prefsOpen: [value: boolean];
}>();

const store = useMindMapStore();
const prefs = usePrefsStore();
const auth = useAuthStore();

const prefsOpen = ref(false);
const prefsWrap = ref<HTMLElement | null>(null);

/**
 * 账号那一折的标题：说**现在是什么状态**，不是"账号"两个字再问一遍。
 *
 * 游客态这里写"登录后导图存到自己名下"——它是这一折唯一能给出的下一步；
 * 账号态写名字，读者一眼知道展开后能退出登录。
 */
const authHint = computed(() => {
  if (auth.isSignedIn) return auth.label;
  return '登录后导图存到自己名下';
});

/**
 * 列表项的第二行。
 *
 * 样板 06 写的是"2 分钟前 / 昨天 / 11 月 12 日"这类**相对时间**：列表项的第一行
 * 已经在回答"是哪一张"，第二行的职责是"多久以前"，而 `2026-11-30` 要心算。
 * 超过一周退回日期——"37 天前"没有尺度，日期至少能对上日历。
 */
function clockText(iso: string): string {
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return iso.slice(0, 10);
  const diff = Date.now() - then;
  const minute = 60_000;
  const hour = 60 * minute;
  const day = 24 * hour;
  if (diff < 2 * minute) return '刚才';
  if (diff < hour) return `${Math.floor(diff / minute)} 分钟前`;
  if (diff < day) return `${Math.floor(diff / hour)} 小时前`;
  if (diff < 2 * day) return '昨天';
  if (diff < 7 * day) return `${Math.floor(diff / day)} 天前`;
  return iso.slice(0, 10);
}

/**
 * 正在确认删除的那张图。
 *
 * 两段式而不是 `window.confirm`：这个动作**不可恢复**，而系统模态既不受控又说不清
 * "会连什么一起删"。两段式的第一下是可见状态——用户能看见自己点到了哪一行、
 * 旁边写着会失去什么，而且它和材料列表里的「彻底删除」是同一套交互。
 */
const pendingDelete = ref<string | null>(null);
/**
 * 本机那一行的确认态。
 *
 * **与 `pendingDelete` 分开**：两个 id 空间不同（一个是 `local-…`、一个是 uuid），
 * 共用一个 ref 时"点了本机的删除、账号那一行也弹出了确认"这件事会随着列表顺序
 * 漂移而偶发——那是一个只有真机才看得见的 bug。
 */
const pendingLocalDelete = ref<string | null>(null);

/**
 * 本机空间的读数。
 *
 * 单位是**字符**（`LOCAL_BUDGET_UNITS = 3_500_000`），不是字节——用户在这里能做
 * 的事只有"再存一张会不会满"，所以把 3,500,000 原样摆出来没有意义，写成 `3.5 M`
 * 才和"这张图多大"在同一个尺度上。保留一位小数是刻意的：四位整数在 2C2G 的机器上
 * 没有意义，而"1.2 / 3.5 M"能让比例自己浮出来。
 */
function humanUnits(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)} M`;
  if (value >= 1_000) return `${Math.round(value / 1_000)} K`;
  return String(value);
}
const usagePercent = computed(() =>
  store.localBudget > 0 ? Math.round((store.localUsed / store.localBudget) * 100) : 0,
);
const usageText = computed(() => humanUnits(store.localUsed));
const budgetText = computed(() => humanUnits(store.localBudget));

function deleteLocal(id: string): void {
  // 本机删除是同步的（`localStorage.removeItem`），没有"删除中"这一态。
  // 成功与否由 store 写进 `status`，这里只负责收起确认态。
  store.deleteMap(id);
  pendingLocalDelete.value = null;
}

async function deleteMap(id: string): Promise<void> {
  const ok = await store.deleteMap(id);
  if (ok) pendingDelete.value = null;
}

const prefsSuggestCount = computed(() => prefs.suggestions.length);

/**
 * 来历那一截的**字色**，从 `modeTone` 的类串里挑出来。
 *
 * `modeTone` 给的是 `bg-amber-100 text-amber-700` 这种"底色 + 字色"一对（顶栏徽章
 * 时代需要底色）。抽屉里这一行是灰字里的一截，底色会把它变成一块提醒；只取字色，
 * 四种来历仍然是四种颜色（琥珀=演示、翠绿=模型、石板=已保存、天蓝=导入），读者照样
 * 分得开"这张图是哪来的"。
 */
const modeTextClass = computed(() => {
  const tone = props.modeTone.split(/\s+/).filter(name => name.startsWith('text-'));
  return ['mode-text', ...tone];
});

const prefsTitle = computed(() => {
  if (prefsSuggestCount.value) return `${prefsSuggestCount.value} 条偏好建议待确认`;
  if (prefs.error) return `偏好操作失败：${prefs.error}`;
  return '偏好';
});

function togglePrefs(): void {
  prefsOpen.value = !prefsOpen.value;
  emit('prefsOpen', prefsOpen.value);
}

/**
 * 点浮层外面关掉它。
 *
 * 两个细节都是踩出来的：
 *   · 用 `pointerdown` 而不是 `click`：抽屉里的按钮若在 pointerdown 之后就改变了 DOM，
 *     click 可能落在别的元素上，那样"点一下别处"会变成一次没头没尾的重开；
 *   · 挂在**捕获阶段**：Vue Flow 的 pane 在 `mousedown` 里做了 `stopImmediatePropagation`
 *     （d3-zoom 的常规做法），冒泡阶段根本收不到——不捕获的话，点画布关不掉浮层。
 */
function onDocumentPointerDown(event: PointerEvent): void {
  if (!prefsOpen.value) return;
  const box = prefsWrap.value;
  if (box && event.target instanceof Node && box.contains(event.target)) return;
  prefsOpen.value = false;
  emit('prefsOpen', false);
}

onMounted(() => document.addEventListener('pointerdown', onDocumentPointerDown, true));
onBeforeUnmount(() => document.removeEventListener('pointerdown', onDocumentPointerDown, true));

const EXPORT_FORMATS: ExportFormat[] = ['puml', 'markdown', 'opml', 'json'];

function onExportChange(event: Event): void {
  const value = (event.target as HTMLSelectElement).value as ExportFormat | '';
  emit('updateExport', value);
  if (value) emit('export', value);
}
</script>

<template>
  <div
    v-show="props.open"
    data-test="history-drawer"
    aria-label="历史导图与更多操作"
    class="app-drawer app-drawer--left"
  >
    <div class="app-drawer-head">
      <h2 class="app-drawer-title">历史导图</h2>
      <!-- 关闭是纯图标。写「关闭」两个字在 320 宽的抽屉里要占 26px，
           而它每次都在同一个位置——第 2 次就不需要读了。 -->
      <button
        type="button"
        data-test="history-close"
        class="app-drawer-close"
        title="关闭（Esc）"
        aria-label="关闭历史"
        @click="emit('close')"
      >
        <X :size="16" :stroke-width="1.75" aria-hidden="true" />
      </button>
    </div>

    <!-- `min-h-0` 不能省：没有它，这个 flex 子项会被内容撑高，`overflow-y-auto` 永远
         不触发，历史长到二十条时脚部（空间条与更多操作）被顶出可视区。 -->
    <div class="app-drawer-body">
      <!--
        两段：本机 / 账号。

        **游客态只渲染本机那一段**——不渲染一个空着的「账号」段再写"登录后可见"：
        那是一句解释系统怎么运作的话，它对用户没有下一步。要用账号，顶栏右边就有
        「登录」。

        两段的列表项长得一样（标题 + 相对时间），只有段标题不同——用户关心的是
        "我那张图在哪一段里"，不是"这两段有什么机制差别"。
      -->
      <section data-test="drawer-local-section" class="seg">
        <p class="seg-head">
          本机
          <span data-test="local-count" class="count">· 共 {{ store.localMaps.length }} 张</span>
        </p>
        <p v-if="!store.localMaps.length" class="seg-empty">
          生成之后点顶栏的「保存」，这张图就会出现在这里。
        </p>
        <ul v-else class="map-list">
          <li v-for="item in store.localMaps" :key="item.id">
            <div
              class="map-item"
              :aria-current="item.id === store.mapId ? 'true' : undefined"
            >
              <button
                type="button"
                data-test="local-map-open"
                class="map-open"
                :title="`打开「${item.title}」`"
                @click="emit('openMap', item.id)"
              >
                <span class="name">{{ item.title }}</span>
                <span class="meta">版本 {{ item.version }} · {{ clockText(item.updated_at) }}</span>
              </button>
              <button
                v-if="pendingLocalDelete !== item.id"
                type="button"
                data-test="local-map-delete"
                class="del"
                :aria-label="`从这台设备上删除「${item.title}」`"
                :title="`从这台设备上删除「${item.title}」`"
                @click="pendingLocalDelete = item.id"
              >
                <Trash2 :size="14" :stroke-width="1.75" aria-hidden="true" />
              </button>
            </div>
            <!--
              确认条是 `.map-item` 的**兄弟**，不是它的子元素——样板 06 也是这么排的。
              放进 `.map-item` 那一行里时，说明句、两个按钮、标题全挤在 320 宽的
              flex 行里，标题被压成一列竖排的单字（实测截图里就是这个样子）。
              它影响的是"这一张"，所以贴在**这张图那一行下面**、横跨整行。
            -->
            <div v-if="pendingLocalDelete === item.id" class="map-confirm">
              <!--
                本机删除**没有回收站**，所以这句话说的是后果（"会从这台设备上删除"），
                而不是机制（"localStorage 中的记录将被移除"）。
              -->
              <p data-test="local-map-delete-hint">
                这张图会从这台设备上删除。
              </p>
              <button
                type="button"
                data-test="local-map-delete-cancel"
                @click="pendingLocalDelete = null"
              >取消</button>
              <button
                type="button"
                data-test="local-map-delete-confirm"
                class="is-danger"
                @click="deleteLocal(item.id)"
              >删除</button>
            </div>
          </li>
        </ul>
      </section>

      <!--
        账号那一段：**仅账号态渲染**。游客态整段不出现（见上面那条注释）。
        注意这里用的是 `store.isAccount`（`auth.kind !== 'guest'`）而不是
        `auth.isSignedIn`：身份还没确认时（后端没起、`/auth/me` 还没回来）列表仍要
        能显示上次读到的那些，那一小段时间里"空着"比"有但不完整"更糟。
      -->
      <section v-if="store.isAccount" data-test="drawer-account-section" class="seg">
        <p class="seg-head">
          账号
          <span data-test="account-count" class="count">· 共 {{ store.maps.length }} 张</span>
        </p>
        <p v-if="store.listBusy" class="seg-empty">正在读取…</p>
        <!--
          这句要按登录状态分开写。同一个位置写同一句话，未登录的人读到的就是
          "生成之后点保存就会出现在这里"——而保存对未登录的人是存到本机，不会
          出现在这一段里。一句对一半人成立的承诺，比不写更糟。
        -->
        <p v-else-if="!store.maps.length" class="seg-empty">
          {{ auth.isSignedIn
            ? '生成之后点顶栏的「保存」，这张图就会出现在这里。'
            : '登录后，存到账号里的导图会出现在这里。' }}
        </p>
        <ul v-else class="map-list">
          <li v-for="item in store.maps" :key="item.id">
            <div
              class="map-item"
              :aria-current="item.id === store.mapId ? 'true' : undefined"
            >
              <button
                type="button"
                class="map-open"
                :title="`打开「${item.content?.title ?? '未命名'}」`"
                @click="emit('openMap', item.id)"
              >
                <span class="name">{{ item.content?.title ?? '未命名' }}</span>
                <span class="meta">版本 {{ item.version }} · {{ clockText(item.updated_at) }}</span>
              </button>
              <!--
                账号段的删除保留文字「删除导图」而不是图标：它删的是**服务器上**的那一份，
                与本机那一行「从这台设备上删除」是两种后果。两行都摆图标垃圾桶时，读者要
                先读 aria-label 才知道自己点的是哪一个；文字是这里唯一能立刻分开的维度。
              -->
              <button
                v-if="pendingDelete !== item.id"
                type="button"
                data-test="drawer-map-delete"
                class="map-del-text"
                :title="`彻底删除导图「${item.content?.title ?? '未命名'}」（不可恢复）`"
                :aria-label="`彻底删除导图「${item.content?.title ?? '未命名'}」（不可恢复）`"
                @click="pendingDelete = item.id"
              >删除导图</button>
            </div>
            <!-- 与本机段同一个理由：确认条是行的兄弟、贴在这张图下面，不是挤进那一行。 -->
            <div v-if="pendingDelete === item.id" class="map-confirm">
              <p data-test="drawer-map-delete-hint">
                彻底删除这张导图，连同它的改动记录。不可恢复。
              </p>
              <button
                type="button"
                data-test="drawer-map-delete-cancel"
                @click="pendingDelete = null"
              >取消</button>
              <button
                type="button"
                data-test="drawer-map-delete-confirm"
                class="is-danger"
                :disabled="store.deleting === item.id"
                @click="deleteMap(item.id)"
              >{{ store.deleting === item.id ? '删除中…' : '删除' }}</button>
            </div>
          </li>
        </ul>
      </section>

      <!--
        状态：来历、节点数、版本、有没有没存的东西。

        **一行**，不再是一块。样板 06 的体里只有两段列表——它没有状态块，因为这三样
        都不是"这一屏要做的事"。但它们不能删：画布上看不出来这张图是模型生成的还是
        演示占位（`app.spec` 那两条"来源徽标"断的就是这件事），节点数回答"这张图多大"，
        版本号回答"我存的是哪一版"。所以降成一行 12px 的灰字，贴着列表的尾巴站着。

        字号与颜色跟着 `--text-2xs` / `--color-ink-mute` 走，不用 `bg-*` 色块：
        一块黄底在 320 宽里相当于一个标题，会把"这只是元信息"读成"这是一个提醒"。
        来历只把 `modeTone` 里的**字色**拿出来用（`text-amber-700` 这类），底色丢掉。
      -->
      <div class="drawer-status">
        <p v-if="props.saveHint" :class="store.dirty ? 'text-warn' : 'text-ink-mute'" data-test="save-hint">
          {{ props.saveHint }}
        </p>
        <p class="drawer-status-line">
          <span :class="modeTextClass">{{ props.modeLabel }}</span>
          <span class="sep" aria-hidden="true">·</span>
          <span>{{ props.nodeCount }} 个节点</span>
          <template v-if="props.versionLabel">
            <span class="sep" aria-hidden="true">·</span>
            <span class="mono">{{ props.versionLabel }}</span>
          </template>
        </p>
      </div>

      <!--
        布局示例：五张预置图，点开直接换画布。只有开发版有（生产构建传空数组）。
        它们**不是**用户动作，所以不给小标题、不给独立分段——留一个"布局示例"标签
        就等于在抽屉里写一句只有开发者看得懂的说明。压成一行无边框小字，接在状态
        之后：找得到，但不抢注意力。
      -->
      <div v-if="props.samples.length" class="more-row drawer-samples">
        <button
          v-for="item in props.samples"
          :key="item.id"
          type="button"
          class="more-link"
          @click="emit('loadSample', item.id)"
        >{{ item.label }}</button>
      </div>

      <!-- 账号：收成一折。low 频率的动作常驻展开时，一屏 320 宽里那行"登录后导图
           保存到自己名下"会和历史上两段抢注意力，而用户此刻要做的是打开一张图。

           标签要留着。上面那段虽然也叫「账号」，但那是**列表分段**（"我存了哪几张"），
           这一折是**身份**（"这张图存到谁名下"）——两件事，只是撞了名字。之前把标签
           去掉试着去重，结果这一行只剩一句没有主语的句子，看着像一段说明文字而不是
           能点开的东西；可点性在这里比去重重要。 -->
      <details class="account-fold">
        <summary>
          <span class="fold-label">账号</span>
          <span class="truncate">{{ authHint }}</span>
        </summary>
        <AuthPanel />
      </details>
    </div>

    <!--
      脚部：**常驻，不随列表滚动**。
      两件东西自上而下——空间条、更多操作。样板 06 的理由值得照抄：列表滚到第四十张时，
      "这台机器还剩多少空间""导出在哪"必须还在同一个位置；跟着滚走的按钮等于每次都要
      重新找一遍。
    -->
    <div class="drawer-foot">
      <!-- 空间：样板 06 里它常驻（"0 KB / 3.5 M"也画出来）。到三成才出现是上一版的
           想法，理由是"游客绝大多数时候看不到它"——但看不见的那一版里，脚部只剩
           四颗按钮，高度与样式都不像一条"底栏"。常驻之后它回答的是"这台机器还剩
           多少"，而不是"你是不是快满了"，这才是它该常驻的原因。 -->
      <div
        v-if="store.localBudget"
        class="usage"
        :class="{ 'is-warn': store.localUsed / store.localBudget > 0.9 }"
      >
        <span data-test="local-usage">本机空间</span>
        <span class="num">{{ usageText }} / {{ budgetText }}</span>
        <button type="button" class="manage" @click="emit('openList')">管理</button>
      </div>
      <!-- 条与字之间是**兄弟**选择器：`.is-warn` 加在字那一行上，条是它的下一个兄弟。
           写成父子的话，97% 时字变橙而条还是绿的——那正是"快满了"最该被看见的时刻。 -->
      <div
        v-if="store.localBudget"
        class="usage-bar"
        role="img"
        :aria-label="`本机空间已用 ${usagePercent}%`"
      >
        <span :style="{ width: `${Math.min(100, usagePercent)}%` }" />
      </div>

      <!--
        更多操作：四颗带图标的小按钮（导入 / 导出 / 知识库 / 偏好）。
        保存、新建、演示示例、节点详情不在这一组里——它们属于"对这张图做什么"，
        写成第二排的无边框小字，读起来是"还有这些"，不是"还有四个按钮"。

        图标用**遮罩 span**（`.dico`），不是内联 SVG：上一版把 `<Database class="ico">`
        这种 lucide 组件直接挂在这四个按钮里，而 `.ico` 是"遮罩容器"的样式
        （`background-color: currentColor` + `mask-image: var(--ico-src)`）——lucide
        的 svg 上既没有 `--ico-src`、又自带 `fill/stroke`，于是遮罩取不到图、背景铺满，
        四颗实心方块。样式类只能挂到"它本来就是遮罩"的元素上。
      -->
      <div class="more-row">
        <ImportMindmap
          :confirm-discard="props.confirmDiscard"
          trigger-class="more-btn"
          label="导入…"
          show-icon
        />
        <!-- 导出是下拉，不是按钮：四种格式各自展开成一屏会把脚部撑成两行。
             图标要画在 `select` **外面**（原生 select 里放不进元素），所以包一层
             `.more-btn-wrap`：图标绝对定位在左，select 让出 25px 文字起点。
             宽度钉死在 CSS 里而不是让它按最长的那个 option 撑开——`导出…（可再导入）`
             这类文字会把这一颗撑到 120px，四颗就换行了，而换行后的第二排只剩两颗。 -->
        <div class="more-btn-wrap">
          <span class="dico dico-export" aria-hidden="true" />
          <select
            :value="props.exportChoice"
            data-test="export-select"
            class="more-btn more-btn--select"
            :disabled="!store.content || props.exporting"
            title="导出为文本格式"
            @change="onExportChange"
          >
            <option value="" hidden>{{ props.exporting ? '导出中…' : '导出…' }}</option>
            <option v-for="format in EXPORT_FORMATS" :key="format" :value="format">
              {{ exportLabel(format) }}
            </option>
          </select>
        </div>
        <button type="button" class="more-btn" @click="emit('library')">
          <span class="dico dico-knowledge-base" aria-hidden="true" />知识库
        </button>
        <!-- 偏好挂一个浮层：它下面是一张表单，摆进这排按钮里会把脚部撑成两屏。 -->
        <div ref="prefsWrap" class="relative">
          <button
            type="button"
            data-test="prefs-toggle"
            class="more-btn"
            :aria-expanded="prefsOpen"
            aria-controls="prefs-popover"
            :title="prefsTitle"
            @click="togglePrefs"
          >
            <span class="dico dico-preference" aria-hidden="true" />偏好
            <span
              v-if="prefsSuggestCount"
              data-test="prefs-badge"
              class="min-w-[15px] rounded-full bg-accent-deep px-1 text-center text-[10px] leading-[15px] text-white"
            >{{ prefsSuggestCount }}</span>
            <span
              v-else-if="prefs.error"
              data-test="prefs-badge-error"
              class="inline-block h-2 w-2 rounded-full bg-danger"
              aria-hidden="true"
            />
          </button>
          <!-- 浮层：绝对定位挂在按钮下面，关掉时只改 display，面板内容一直在 DOM 里。 -->
          <div
            v-show="prefsOpen"
            id="prefs-popover"
            data-test="prefs-popover"
            class="absolute bottom-full left-0 z-50 mb-2 max-h-[calc(100vh-5rem)] w-[300px] max-w-[calc(100vw-2rem)] overflow-y-auto rounded-panel border border-line bg-white p-2 shadow-panel"
          >
            <div class="flex items-center justify-between px-1 pb-1">
              <p class="text-xs font-semibold text-ink">偏好</p>
              <button
                type="button"
                data-test="prefs-popover-close"
                class="text-2xs text-ink-mute hover:text-ink"
                title="关闭（Esc）"
                @click="prefsOpen = false; emit('prefsOpen', false)"
              >关闭</button>
            </div>
            <PrefsPanel />
          </div>
        </div>
      </div>

      <!--
        第二排：对**这一张图**的动作。
        它们无边框、字号与上面四颗相同——混进上排会把"这台机器上有什么"与"对这张图
        做什么"摊成同一行；写成小字，读起来是"还有这些"，不是"还有四个按钮"。
      -->
      <div class="more-row mt-1">
        <button
          type="button"
          data-test="history-open-list"
          class="more-link"
          title="打开一张已保存的导图"
          :disabled="store.listBusy"
          @click="emit('openList')"
        >打开…</button>
        <button
          type="button"
          class="more-link"
          :disabled="!store.content || store.saving"
          title="保存（Ctrl+S）"
          @click="emit('save')"
        >保存</button>
        <button type="button" class="more-link" title="开一张空白导图" @click="emit('newMap')">新建</button>
        <button type="button" class="more-link" title="载入一张预置导图看看样子" @click="emit('demo')">演示示例</button>
        <button
          type="button"
          data-test="side-toggle"
          class="more-link ml-auto"
          :class="{ 'is-on': props.sideOpen }"
          :aria-expanded="props.sideOpen"
          aria-controls="side-panel"
          title="节点详情与本次改动"
          @click="emit('toggleSide')"
        >节点详情</button>
      </div>
    </div>
  </div>
</template>
