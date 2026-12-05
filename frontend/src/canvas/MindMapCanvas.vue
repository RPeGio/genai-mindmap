<script setup lang="ts">
import { Background } from '@vue-flow/background';
import { VueFlow, useVueFlow } from '@vue-flow/core';
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';

import { useMindMapStore, type MovePreview } from '../stores/mindmap';
import type { DockMetrics } from '../components/dock-clearance';
import { useCornerLayout } from '../components/dock-clearance';
import { boxesOfNodes, chooseViewMode, visibleIds } from './clarity';
import { CANVAS_SHELL_ID, focusCanvasShell } from './canvas-focus';
import { INTENT_DELAY_MS, openIntentAllowed } from './intent-gesture';
import { provideNodeTranslation, showTranslatedLabels } from './node-translation';
import {
  dropHitOf,
  dropZoneOf,
  outwardOf,
  type DropSide,
} from './layout/drop-zone';
import { insertIntentAt } from './layout/insert-zone';
import { NODE_SIZE } from './layout/tidy';
import type { Direction } from './layout/tidy';
import {
  detachPendingLabel,
  dropPendingLabel,
  type DropZone,
  type InsertIntent,
} from '../mindmap/drop-plan';
import {
  MAX_ZOOM,
  MIN_ZOOM,
  contentBounds,
  coverage,
  keepTarget,
  planView,
  type Point,
  type ViewMode,
} from './viewport';
import FishboneEdge from './FishboneEdge.vue';
import MindEdge from './MindEdge.vue';
import MindNode from './MindNode.vue';
import NodeIntentBox from './NodeIntentBox.vue';

/**
 * 画布是**纯渲染**：节点坐标、连线句柄、鱼骨的骨线折线都由 store 算好
 * （分派在 `canvas/layout/index.ts` 的 `layoutDiagram`，按 `content.diagram_type`）。
 *
 * 分派为什么不在这里：本组件手上没有那棵树，只有扁平的 `nodes` / `edges`；而连线
 * 的句柄是按节点坐标反推的，两处各算一次布局，节点与连线立刻分家。这里唯一按图型
 * 分叉的地方是连线的**渲染器**——`smoothstep`（父子线）/ `mindEdge`（附加关系）/
 * `fishbone`（骨线）。
 */
const store = useMindMapStore();

/**
 * 把「这个节点画哪句字」交给 `MindNode`（判据与理由见 `canvas/node-translation.ts`）。
 *
 * 三个 getter 都直接读 store / 模块 ref，而不是先算好一份 Map 传下去：这样**依赖是在
 * 节点自己求值时被追踪的**，切语言只让 40 个节点的文字重算一次，`nodes` / `edges`
 * 两个 computed 的引用一次都不变——"切语言不重算布局"那条性质由此在渲染侧也成立。
 *
 * `translationLang` 非空只说明"用户在面板上选过一条语向"，译文表里有没有这条节点仍要
 * 逐条查：只译了 20 条时，其余节点必须老实显示原文，而不是空一块。
 */
provideNodeTranslation({
  get: id => (showTranslatedLabels.value ? store.translations.get(id) ?? null : null),
  show: () => showTranslatedLabels.value,
  lang: () => store.translationLang,
});
const {
  setCenter, setViewport, getViewport, dimensions, viewport,
  onNodeClick, onNodeDoubleClick, onPaneClick, onMoveEnd, updateNodeInternals,
  onNodeDragStart, onNodeDrag, onNodeDragStop,
  screenToFlowCoordinate, findNode, updateNode,
  zoomIn, zoomOut, zoomTo,
} = useVueFlow();

/**
 * 画布外壳。结构键（Tab / Enter / Delete / F2）只服务它，所以它必须能拿到焦点。
 *
 * **为什么要有这一层**：这些键原先挂在 `window` 上，只排除了输入框。于是选中一个
 * 节点之后，焦点随便落在哪个按钮上，按 Tab（想切到下一个控件）都会往图里加一个子
 * 节点、按 Enter 会加一个兄弟节点——用户以为自己只是在用键盘导航，图已经被改了。
 * 这不是"少一次校验"，是数据损坏。
 */
const shell = ref<HTMLElement | null>(null);

function focusCanvas(): void {
  // `preventScroll`：画布可能比视口大，聚焦外壳时页面跳一下会让人以为图动了。
  // 走共用的入口而不是 `shell.value?.focus()`：`MindNode` 与 `NodeIntentBox` 卸载后
  // 也要把焦点还到这里，而它们拿不到这个 ref（理由见 `canvas-focus.ts`）。
  focusCanvasShell();
}

/**
 * 拖动的方位换算用**这份布局自己报的朝向**，不是 `theme.direction`。
 *
 * 树型下两者恒等（`layoutTidy` 原样返回传进去的 `direction`），所以这一句对树一个
 * 字节都没改。但流程图与鱼骨图的几何是定死的：`layoutFlow` 报 `down`（dagre TB）、
 * `layoutFishbone` 报 `right`（主骨横贯）——它们的"上下左右"与用户给树选的那个朝向
 * 毫无关系。拿 `store.direction` 翻译会得到整张反的表：在鱼骨上把原因拖到左边
 * （画面上那是**更深**的方向，因为子永远在父左侧），会被判成"我当它的父"。
 */
const zoneDirection = computed(() => store.layout?.direction ?? store.direction);

/**
 * 单击节点之后**晚一点**再把就地输入框亮出来。
 *
 * 这个延迟不是手感调优，是手势仲裁：浏览器的一次双击会先发两次 `click` 再发
 * `dblclick`。用户双击一个节点是要**改它的标题**（`MindNode` 的内联输入框），
 * 而单击是要**说意图**。判据与理由都在 `intent-gesture.ts`（纯函数，四条竞态各有
 * 一条用例）；这里只负责那一个定时器与"到点了再问一次"。
 */
let intentTimer: ReturnType<typeof setTimeout> | undefined;

function cancelIntentSoon(): void {
  if (intentTimer) clearTimeout(intentTimer);
  intentTimer = undefined;
}

function openIntentSoon(id: string): void {
  cancelIntentSoon();
  intentTimer = setTimeout(() => {
    intentTimer = undefined;
    const allowed = openIntentAllowed(id, {
      editingId: store.editingId,
      selectedId: store.selectedId,
      exists: store.nodes.some(node => node.id === id),
      canEdit: store.canEditIntent,
    });
    if (allowed) store.openIntentFor(id);
  }, INTENT_DELAY_MS);
}

// 预览节点也在同一份 nodes 里，但 store.select 只接受 content 中真实存在的 id：
// 画布这边不必自己判断来源，点不中就是点不中。
//
// 按住 Ctrl / Cmd / Shift 点是**追加选区**：「改这张图」吃的是整个选区（用户圈三个
// 节点说「这几个合并成一个」，模型得知道是哪三个）。不加修饰键的单击仍然是
// "只看这一个"，并把追加选区清掉——那才是用户在画布上随手点一下的预期。
//
// **单击节点本身就是开合**（产品要求："用户点击节点后就可以看到后面还有没有显示的
// 节点，由用户决定是否展开查看"）。它与"点节点开详情"不冲突，因为详情不需要独占这一下：
// 单击照旧 `select`（右侧详情区块换成它、工具条浮出来），**额外**把这一处还能展开的
// 东西放出来 / 把已经摊开的叠回去。两条路共用一个判断（`store.toggleFoldInView` →
// `foldActionOf`），所以角标说能展开、点节点也一定展开。
//
// 为什么只在**无修饰键**时开合：Ctrl 点是在圈选区，圈着圈着让图重排是灾难。
// 为什么叶子不受影响：`toggleFoldInView` 对没有子节点的节点是空操作，所以"点一下读
// 正文"这条最常用的路径上，画布一个像素都不会动。
onNodeClick(({ node, event }) => {
  // 松手后紧跟着的那一下 click 是拖动的一部分（拖完手还在节点上），不是"点开这一处"。
  // 不拦的话，每次拖完都会顺带把落点的折叠状态翻一次——用户看到的是"拖了一下，
  // 目标节点突然冒出/收起了一批子节点"。
  if (performance.now() - dragEndedAt < 200) return;
  const additive = event.ctrlKey || event.metaKey || event.shiftKey;
  if (additive) store.toggleSelect(node.id);
  else store.select(node.id);
  if (!additive) store.toggleFoldInView(node.id);
  // 点了节点就把焦点交给画布：接下来按 Tab / Enter 是要改图，不是去别处。
  focusCanvas();
  // 圈选区（Ctrl / Cmd / Shift 点）时不弹意图框：那一下说的是"把它也加进来"，
  // 而弹出的框会立刻把焦点和视线都抢到"改这一处"上去。
  if (!additive) openIntentSoon(node.id);
});
onNodeDoubleClick(({ node }) => {
  // 双击是**改这一行的文字**（`MindNode` 的内联输入框），意图框让位。
  // 浏览器双击会先发两次 click 再发 dblclick，所以这里必须把那次待开的框掐掉，
  // 否则用户会看到"双击 → 先弹出一个框、再被编辑框顶掉"的一次闪。
  cancelIntentSoon();
  store.closeIntent();
  store.beginEdit(node.id);
});
onPaneClick(() => {
  cancelIntentSoon();
  store.closeIntent();
  store.clearSelection();
  focusCanvas();
});

/**
 * 双击**空白**：在那个位置加一个节点。
 *
 * 为什么这条手势值得做（用户点名要的三种长节点方式里的第二种）：键盘那条（Tab /
 * Enter）只能沿着"当前选中的那个节点"长，而用户常常是先看到**这一片**还空着、
 * 想在那儿放一个。位置是手势里唯一有信息量的东西，所以它必须参与落点的推导。
 *
 * 位置参与的方式只有一种合法解：**挂到哪个节点下面、排第几**。坐标的唯一来源仍然是
 * 布局（`docs/NODE-DRAG.md` §一），所以"在那儿"读作"离那儿最近的那个节点下面"。
 *
 * 手势分工写在 DOM 上：`.vue-flow__node` 上的双击归 `onNodeDoubleClick`（改名），
 * 这一层只认**不在节点里的**那些双击。判据不用坐标而用 DOM——用户看到的"节点"就是
 * 那个元素，用外接框判会在缩放 / 判定节点（菱形更大）上错开。
 */
function insertIntentFor(pointer: { x: number; y: number }): InsertIntent | null {
  // 合成根（鱼头 / 流程起点）不在 `content` 里，选中它、挂到它下面都是非法操作。
  // `selectableNodes` 已经把它们摘掉了，交叉一下 `nodes`（那里才有坐标）。
  const real = new Set(store.selectableNodes.map(entry => entry.node.id));
  const boxes = store.nodes
    .filter(node => real.has(node.id))
    .map(node => ({ id: node.id, rect: nodeRectOf(node) }));
  return insertIntentAt(pointer, boxes, {
    direction: zoneDirection.value,
    rootId: store.nodes.find(node => node.data?.depth === 0)?.id ?? null,
  });
}

function onShellDoubleClick(event: MouseEvent): void {
  const target = event.target as HTMLElement | null;
  // **只认画布本身（pane 背景）上的双击**。顶部工具条、视野行、缩放条、意图弹层、
  // 底部坞都是本组件的兄弟浮层，不在 pane 里——用户双击它们是"连点了两下"，不是
  // "在这块空白放一个节点"。2026-12-05 线上实测：双击视野行 / 工具条空白处都会
  // 插出一个节点；双击节点时，第二次点击落在刚弹出的意图浮层上（DIV，不是控件）
  // 同样会插节点——看起来就是"双击节点异常新建了一个节点"。
  if (!target?.closest('.vue-flow__pane')) return;
  // 节点上的双击归节点自己（改名）。
  if (target.closest('.vue-flow__node')) return;
  // 悬浮控件（视图档位、折叠开关）上的双击是用户连点了两下按钮。
  if (isControl(target)) return;
  // 空白处双击是**加一个节点**。它同样会让那次待开的意图框作废：双击的第二下
  // 说明用户要的是"在这里放一个"，不是"改那一处"。
  cancelIntentSoon();
  store.closeIntent();
  const intent = insertIntentFor(screenToFlowCoordinate({ x: event.clientX, y: event.clientY }));
  if (!intent) return;
  event.preventDefault();
  store.addNodeAt(intent);
  focusCanvas();
}
// 用户手动平移或缩放后停止自动适配，否则每长一个节点视图就会被拽回全图。
onMoveEnd(() => {
  store.viewAdjusted = true;
  // 手动挪过之后"装不装得下"也变了：这句提示跟着真实视口走，不与某次适配绑定。
  updateClippedHint();
});

/** 焦点在输入框里时不能抢键：那边的 Tab、Delete 归输入框自己管。 */
function isTyping(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  return el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable;
}

/**
 * 控件：它们的 Enter 是"点一下"，Tab 是"去下一个"，都不归画布。
 *
 * 节点卡片自己也带 `tabindex="0"`（可聚焦、可读屏），那是**画布内**的焦点，
 * 结构键归画布——所以这里只排除真正的交互控件。
 */
function isControl(el: HTMLElement | null): boolean {
  if (!el) return false;
  const tag = el.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || tag === 'BUTTON' || tag === 'A') {
    return true;
  }
  const role = el.getAttribute('role');
  return role === 'button' || role === 'link' || role === 'textbox' || role === 'menuitem';
}

/**
 * 这一下按键该不该归画布：焦点必须在画布里，且不落在控件上。
 *
 * 撤销 / 重做（Ctrl+Z）不在这条判据里——那是全局操作，焦点在哪都该生效。
 */
function ownsStructureKeys(event: KeyboardEvent): boolean {
  if (isTyping(event.target)) return false;
  const el = shell.value;
  if (!el) return false;
  const active = document.activeElement;
  if (!active || !el.contains(active)) return false;
  return !isControl(active as HTMLElement);
}

function onKeydown(event: KeyboardEvent) {
  if (isTyping(event.target)) return;

  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') {
    event.preventDefault();
    if (event.shiftKey) store.redo();
    else store.undo();
    return;
  }

  // 焦点不在画布里就到此为止：Tab 要能继续在表单控件之间走，Enter 要能按下那个
  // 按钮。这一步之前漏了，选中节点后在别处按 Tab / Enter 会改图。
  if (!ownsStructureKeys(event)) return;

  const id = store.selectedId;
  if (!id) return;

  switch (event.key) {
    case 'Tab':
      event.preventDefault();
      store.addChildTo(id);
      break;
    case 'Enter':
      event.preventDefault();
      store.addSiblingTo(id);
      break;
    case 'Delete':
    case 'Backspace':
      event.preventDefault();
      store.deleteNode(id);
      break;
    case 'F2':
      event.preventDefault();
      store.beginEdit(id);
      break;
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown));

/**
 * 视图档位。默认**适应宽度**：缩放下限由字号反推（`viewport.ts::MIN_READABLE_SCALE`），
 * 于是"图大到装不下"时不再继续缩，而是只给一块能读的。
 *
 * 旧行为（整张图塞进视口）留给「全图」这一档。为什么默认值要换：43 个节点 × 1600 宽的
 * 画布实测 `scale = 0.364`，节点正文 14px × 0.364 = **5.1 CSS 像素**——用户看到的是
 * 一片灰，第一反应是"这次生成失败了"，而图其实是好的。
 */
const viewMode = ref<ViewMode>('fit-width');

/**
 * 下一次适配时要不要**重新选档**（`fit-all` 还是 `fit-width`）。
 *
 * 语义只有一句：**用户手动选过档位，就按用户的；没选过，就按可读性自动调**。
 * 所以：
 *   - 换图（`mode` / `mapId` / `generatedSummary` 变）→ 清掉"用户选过"的标记，重判；
 *   - 内容变了（`content` 换引用）→ 没手动选过就重判（图长大了该切到可读档，
 *     这是自动档该做的事），手动选过就不动（那是他明确表达过的偏好）；
 *   - 用户手动平移/缩放（`viewAdjusted`）→ 连适配都不做，见 `scheduleFit` 第一行。
 */
let autoModePending = true;

/** 用户自己点过档位按钮。换图时复位。 */
let userPickedMode = false;

/**
 * 切到「全图」之前那一屏。切回来要回到原位——那可能是用户手动平移、缩放到某一支之后
 * 的位置，回到"重新适配"等于把他刚调好的视角扔掉一次。
 */
let savedViewport: { x: number; y: number; zoom: number } | null = null;

/** 这一屏装不下整张图（只给了根附近的一块）：界面据此说一句"拖动可平移"。 */
const clipped = ref(false);

/**
 * 这一屏**看不见**的节点数。
 *
 * 它是"看不全"那句提示的第二半：只说"只显示了一部分"，用户不知道还剩多少；说
 * "还有 32 个节点在视野外"，他就能判断是"拖一下"还是"切全图"。判据在
 * `clarity.visibleIds`（矩形相交，露出一点就算看得见——见那个函数的注释）。
 */
const offscreen = ref(0);

/** `store.nodes` → 外接框。位置是左上角，尺寸取节点自己的 `data.size`（菱形更大）。 */
function canvasBoxes() {
  return boxesOfNodes(store.nodes);
}

/**
 * 「装不下」这句话怎么说：看**真实的视口**，而不是某一次适配算出来的结论。
 *
 * 为什么不能只看 `planView().clipped`：切回「适应宽度」时是把存下的那一屏原样还回去，
 * 根本没重算过视图；用户手动平移/缩放之后同理。用真实视口算，这句话就永远与屏幕上
 * 看到的一致（`coverage` 也就是"宽度/高度各看得见多少"）。
 */
function updateClippedHint(): void {
  const view = dimensions.value;
  const boxes = canvasBoxes();
  const bounds = contentBounds(store.nodes);
  if (!view?.width || !view?.height || !bounds) {
    clipped.value = false;
    offscreen.value = 0;
    return;
  }
  const plan = getViewport();
  const seen = coverage(bounds, view, plan);
  clipped.value = seen.width < 0.999 || seen.height < 0.999;
  offscreen.value = boxes.length - visibleIds(boxes, view, plan).length;
}

/**
 * 局部聚焦的锚点：根节点的中心。
 *
 * 三种图型（树 / 鱼骨 / 流程）的根都被布局放在原点附近（`tidy` 把根平移到原点，
 * 鱼骨的鱼头固定在 (0,0)，`layoutFlow` 也把根平移到原点），它是唯一的"入口"。
 * 装不下时对到它，用户第一眼看到的是"这张图在讲什么"，而不是中间的某几格。
 */
function rootAnchor(): Point | null {
  const root = store.nodes.find(node => node.data?.depth === 0);
  if (!root) return null;
  const width = root.data?.size?.width ?? NODE_SIZE.width;
  const height = root.data?.size?.height ?? NODE_SIZE.height;
  return { x: root.position.x + width / 2, y: root.position.y + height / 2 };
}

/** 按当前档位（或指定档位）把视图摆好。缩放与偏移的算术全在 `viewport.ts`。 */
function applyView(mode: ViewMode, animate = false): void {
  const view = dimensions.value;
  // 还没量到画布大小（首帧、被折叠）：真算下去只会把视图搬到 (0,0)。
  if (!view?.width || !view?.height) return;
  const bounds = contentBounds(store.nodes);
  if (!bounds) {
    clipped.value = false;
    return;
  }
  const plan = planView({
    mode,
    bounds,
    viewport: view,
    anchor: rootAnchor(),
    // 与 `<VueFlow>` 上那两个属性同源，别在这里写第二份数字。
    minZoom: mode === 'fit-width' ? undefined : MIN_ZOOM,
    maxZoom: MAX_ZOOM,
  });
  clipped.value = plan.clipped;
  // 动画走完之后再按真实视口核一遍（动画期间 `getViewport()` 还是旧的）。
  void setViewport({ x: plan.x, y: plan.y, zoom: plan.zoom }, { duration: animate ? 250 : 0 })
    .then(updateClippedHint);
}

/**
 * **把某个节点留在视野里**：保持当前缩放，只平移，必要时才动。算术在
 * `viewport.keepTarget`（那是纯函数，用例直接钉它）。
 *
 * 为什么不是 `applyView`：那个函数按**整张图**的外接框算缩放，展开一支之后图变大，
 * `fit-all` 就缩到看不清，`fit-width` 又锚回根节点——两种档位都不是用户点的那个
 * 位置。而"展开"这个动作的预期是**就地长出新节点**：那一支还在原来的像素位置，
 * 只是多了几个孩子。同类产品（XMind / 幕布）的默认也是"把新长出来的部分带进视野，
 * 缩放不动"。
 *
 * `animate` 只在"真的动了"时才生效；`false` 用在一批节点刚落地那一帧（内容已经换
 * 了，动画会让它看起来像"被推走"）。
 */
function keepAround(id: string, animate = true): void {
  const view = dimensions.value;
  if (!view?.width || !view?.height) return;
  const target = store.nodes.find(node => node.id === id);
  if (!target) return;
  const next = keepTarget({
    rect: nodeRectOf(target),
    viewport: view,
    current: getViewport(),
  });
  // `null` = 已经在视野里（且留白够）：一个像素都不动，只顺手核对一下"看不全"那句。
  if (!next) {
    updateClippedHint();
    return;
  }
  void setViewport(next, { duration: animate ? 250 : 0 }).then(updateClippedHint);
}

function setView(next: ViewMode): void {
  if (next === viewMode.value) return;
  // 用户表态了：此后内容变化不再自动改档（换图时才复位）。
  userPickedMode = true;
  if (next === 'fit-all') {
    savedViewport = getViewport();
    viewMode.value = 'fit-all';
    applyView('fit-all', true);
  } else {
    viewMode.value = 'fit-width';
    const back = savedViewport;
    savedViewport = null;
    // 有存下来的那一屏就原样还回去（"切回来要回到原位"），没有才重新算。
    if (back) {
      void setViewport(back, { duration: 250 }).then(updateClippedHint);
    } else {
      applyView('fit-width', true);
    }
  }
  // **不碰 `store.viewAdjusted`**：换档位是"我想怎么看"，不是"以后都别再自动适配"。
  // 把它也当成手动调整，会得到一个很别扭的后果——点过「全图」之后再生成，
  // 新图会停留在旧图那一屏上（`scheduleFit` 被这个标志挡住）。
  // `setViewport` 本身不发 `moveEnd`，所以这里不动它，它就保持原样。
}

/**
 * 「全部展开」/「收起到上限」：用户对"这一屏画多少个"的直接表态。
 *
 * 点完立刻重排这一屏，不走 `scheduleFit`：后者被 `viewAdjusted` 挡着（用户平移过
 * 画布就不再自动适配），而这两个按钮是明确要求换一种看法，必须当场生效。
 *
 * 也不能只改 store 就完事：展开/收起会重排**每一个节点**，屏幕上"原来的位置"已经
 * 不存在了，不重新适配就会停在一片空白或半张图上。
 */
function setFolded(all: boolean): void {
  if (all) store.expandAllInView();
  else store.collapseViewToCap();
  // 等 computed 落地（`store.nodes` 换了新坐标）再摆视图。
  void nextTick(() => applyView(viewMode.value, true));
}

/**
 * 「收起到上限」悬停时那句解释。
 *
 * 上限被关掉（`visibleNodeLimit <= 0`，回滚路径）时不能说"只画前 0 个节点"——那时
 * 这个按钮做的其实是"把我手动收起的那几支放回来"。
 */
const capHint = computed(() => (
  store.visibleNodeLimit > 0
    ? `只画前 ${store.visibleNodeLimit} 个节点（数据一个都不动）`
    : '把手动收起的那几支放回来（上限已关闭）'
));

/**
 * 右下角那三格缩放。
 *
 * 为什么不复用 `applyView`：那两档是"把整张图摆进这一屏"，会**同时**改 `x/y`；
 * 而缩放三格是"就地放大一点"，锚点必须留在视口中心，否则连按两下 +，图会往
 * 左上角爬。所以走 `@vue-flow` 自己的 `zoomIn/zoomOut`（它按视口中心缩放）。
 *
 * 百分比取 `viewport.zoom` 而不是自己记一个数：滚轮、双指、`fit-width` 都会改它，
 * 自己记就会和画面上看到的对不上——那个数是**读数**，不是状态。
 */
const zoomPercent = computed(() => `${Math.round(viewport.value.zoom * 100)}%`);

function zoomBy(direction: 'in' | 'out'): void {
  void (direction === 'in' ? zoomIn({ duration: 120 }) : zoomOut({ duration: 120 }));
}

/**
 * 点中间那个百分数回 100%。
 *
 * 回 100% 之后**不重排**：用户点它是"别缩放了，按原大小看"，位置该留在原处，
 * 再 `applyView` 一次等于把他刚调好的取景又推翻。
 */
function zoomReset(): void {
  void zoomTo(1, { duration: 160 });
}

/**
 * 「详情」与「翻译」的开合归 `AppView` 管：两个浮层都贴在画布左上角，要互斥，
 * 而「历史导图」抽屉也在那一带——三块的状态必须由一个地方判，画布只管把点击抛上去。
 */
const emit = defineEmits<{ (e: 'toggle-side'): void; (e: 'toggle-translate'): void }>();

/**
 * 底部坞这一刻占了哪一块（来自 `ChatDock` 的量，见 `components/dock-clearance.ts`）。
 *
 * 右下角那条缩放要用它判断**要不要抬**：坞是底部居中的 760 卡片，1440 宽时它只占
 * 中间一段，缩放条在它右边、两块根本不相交——那时抬起来就是"飘在半空"。而窄屏下
 * 两者横向重叠，不抬就会被卡片整块盖住。所以传进来的是整块矩形，不是"坞有多高"。
 */
const props2 = defineProps<{ dock?: DockMetrics | null; translateOpen?: boolean }>();
const zoomRef = ref<HTMLElement | null>(null);
const zoomLayout = useCornerLayout(
  zoomRef,
  computed(() => props2.dock ?? null),
  'right',
);
const zoomStyle = computed(() => {
  const { lift, maxWidth } = zoomLayout.value;
  return {
    '--composer-lift': `${lift}px`,
    ...(maxWidth === null ? {} : { maxWidth: `${maxWidth}px` }),
  };
});

/**
 * 朝向四颗。**只有图标，没有文字**——它们改的是"这张图往哪边长"，四颗共用同一个
 * 心智（把树往那边拧），写四个词反而占掉工具条的宽度、把前面几颗挤散。
 *
 * 图标用双人字（`chevrons-*`）而不是单箭头：单箭头在画布上已经表示"父子方向"，
 * 同一个符号两种含义会读混。`both` 是双向，画两条人字各朝一边。
 *
 * **四条 path 必须在 24×24 的 viewBox 里同重心**（都是 x/y ∈ [4, 20]、中心 12,12）：
 * 四颗按钮并排、图标尺寸一样，"哪颗偏一格"就会读成"那颗没对齐"。`down` 曾经是
 * `M17 11l-5 5-5-5M17 18l-5 5-5-5`——它的纵坐标落在 11–23，重心 17 而不是 12，
 * 于是同一行里唯独它往下坠了 5 个单位（用户报的"向下箭头明显偏下了"）。
 * 现在改用 `docs/previews/brand-icons.css` 里那份 `.ico-chevron-down` 的同源写法，
 * 与 `up`（`M17 11l-5-5-5 5…`）互为镜像、重心都在 12。
 */
const directions: { value: Direction; aria: string; title: string; icon: string }[] = [
  { value: 'right', aria: '向右展开', title: '向右展开', icon: 'M13 17l5-5-5-5M6 17l5-5-5-5' },
  { value: 'left', aria: '向左展开', title: '向左展开', icon: 'M11 17l-5-5 5-5M18 17l-5-5 5-5' },
  { value: 'down', aria: '向下展开', title: '向下展开', icon: 'M7 13l5 5 5-5M7 6l5 5 5-5' },
  { value: 'both', aria: '双向展开', title: '双向展开', icon: 'M8 8l-4 4 4 4M16 8l4 4-4 4' },
];

/**
 * 点了一处折叠点（节点本身，或它头上的 `+N`/`−`）：换一处看待它，并把这一屏重新摆好。
 *
 * 与 `setFolded` 同一套理由（重排之后旧的那一屏没意义了），但**只动这一处**：
 * 那是"这一支我要看/我不要看"，不是"以后都按这个数量画"。
 *
 * `+N` 与 `−` 两个角标各走各的 store 入口（见 `MindNode` 的 `toggleFold` / `collapse`）：
 * 点角标是**明确表态**，点节点本体可能只是想选中它。
 */
function toggleFold(id: string): void {
  const action = store.toggleFoldInView(id);
  // 展开：把这一处留在视野里（同 `expandBranch` 的理由，不重算全图）。
  // 收起：整张图变小了，这时不重新铺满会留下一屏空处——那是另一个方向的动作，
  // 用户要的就是"少看一点、看清一点"，所以照旧走适配。
  if (action === 'expand') void nextTick(() => keepAround(id));
  else if (action === 'collapse') void nextTick(() => applyView(viewMode.value, true));
}

/** 点「−」：明确把这一支叠起来（预算给的也照收——那是"清爽"这条要求本身）。 */
function collapseFold(id: string): void {
  store.collapseNodeInView(id);
  void nextTick(() => applyView(viewMode.value, true));
}

/**
 * 点一级分支上那枚**概括角标**：把这一支**整支**摊开。
 *
 * 与 `toggleFold`（`+N`）分开的判据只有一条：**角标上的数字是哪一层的数，动作就是
 * 哪一层的动作**。`+N` 写"这一处缺 3 个直接孩子"，所以只放一层；概括角标写"这一支
 * 还有 21 个"，所以放整支。两者共用"点下去冒出来的个数必须与数字相等"这条规矩。
 */
function expandBranch(id: string): void {
  store.expandBranchInView(id);
  // **不重算整张图的适配**：`applyView` 按全图外接框算缩放并锚回根节点，于是
  // "点开这一支"的结果是那一支被缩到看不清、屏幕中央换成主节点——用户报的
  // 「每次展开都会回到主节点」就是这一步。这里只把这个节点留在视野里（缩放不动），
  // 新长出来的子节点贴着它出现，正是点开时想看的东西。
  void nextTick(() => keepAround(id));
}

/**
 * 换了一张图，之前存下的那一屏就作废了。
 *
 * 不复位的后果：在全图档下打开另一张图，再切回「适应宽度」，视口会被还回到**上一张
 * 图**的某一屏——用户看到的是一片空白，而图其实在别处。
 */
watch(() => store.content, () => {
  savedViewport = null;
});
let fitTimer: ReturnType<typeof setTimeout> | undefined;

/** 图换了：下一次适配先按 `chooseViewMode` 定档，再摆视图。 */
function requestAutoMode(): void {
  autoModePending = true;
  scheduleFit();
}

/**
 * 档位重铺。`store.viewAdjusted` 是这里唯一的闸：用户手动调过视口就不再自动适配。
 *
 * 它保护的是**用户正在看的这一屏**。所以闸的正确性全在"这一屏属于当前这张图吗"：
 * 换图（`loadMap` / `import` / 生成落地）时必须由那一侧先把这个标志清掉——否则新树
 * 会停在旧图的缩放与偏移上（验收记录 §四.3：40 个已渲染节点只有 14 个在视口内）。
 * 复位点写在 `stores/mindmap.ts::applyRunResult`（`create` 落地）与三处换图入口；
 * 这一层不做"换图就无视用户调整"的特例，那样窗口缩放与节点增长也会跟着重置。
 */
/**
 * 空画布时把**布局原点**（根节点要落的地方）对到屏幕正中。
 *
 * 布局（`tidy` / `fishbone` / `layoutFlow`）都把根平移到原点附近，而 Vue Flow
 * 的初始变换是 `(0,0)`——原点在画布左上角。于是生成的第一帧节点落下来时，
 * 根出现在左上角，150ms 后适配再把它拽回中间，看起来像"图从角落里弹出来"。
 * 空画布先把原点摆到正中，第一个节点就落在正中，之后的适配从中心向外展开。
 *
 * 只在**没有内容**时调用：有图的时候视口由 `scheduleFit` / `keepAround` 管，
 * 这里插一脚会把用户已经调好的那一屏推走。
 */
function centerOnOrigin(animate = false): void {
  const view = dimensions.value;
  if (!view?.width || !view?.height) return;
  // `screen = flow * zoom + translate`，把 flow (0,0) 放到屏幕中心即 translate
  // 取半宽半高；新图从 100% 起步，与默认缩放一致。
  void setViewport({ x: view.width / 2, y: view.height / 2, zoom: 1 },
    { duration: animate ? 200 : 0 }).then(updateClippedHint);
  updateClippedHint();
}

function scheduleFit() {
  // 正在**新建**一张图（不是展开某一支）：生成过程中也持续跟随，而且**无视
  // `viewAdjusted`**——用户之前在旧图上平移过，闸会一直挡着，于是新图整轮都
  // 静默地在视野外长，收尾时才"突然"全图出现，看起来像没有流式（2026-12-05
  // 线上反馈）。收尾时 `applyRunResult` 会把闸复位并按可读性重摆，所以这里
  // 只管过程怎么陪跑。
  const followingRun = store.agentRunning && store.runIntent === 'create';
  if (store.viewAdjusted && !followingRun) return;
  clearTimeout(fitTimer);
  // 增量节点到达很密，节流一下，避免每帧都重新适配。
  fitTimer = setTimeout(() => {
    // 新建一张图的生长过程：按**整图**适配，不按视档。
    //
    // `fit-width` 只拟合宽度，树往下长出来的那几层会落到视野外——用户看到的是
    // "节点没在长"。整图适配让镜头跟着树一起拉远，"在长"这件事全程可见。
    // 不播动画：每 150ms 一次动画会互相打断，读起来像抖动。
    if (store.agentRunning && store.runIntent === 'create') {
      autoModePending = false;
      applyView('fit-all', false);
      return;
    }
    // **正在展开某一支**：跟着那个节点走，不换档、不缩全图。
    //
    // 这条路的来由是 `nodeCount` 变了（模型把子节点一条条推到画布上）。`create`
    // 时整棵树都在长，按全图适配是对的；`expand` 时用户点的是一处，屏幕上该发生
    // 的是"那几个新节点在它旁边长出来"，而不是每长一个就把全图重缩一遍。
    if (store.expanding && store.selectedId) {
      autoModePending = false;
      keepAround(store.selectedId);
      return;
    }
    if (autoModePending) {
      autoModePending = false;
      const choice = chooseViewMode({ boxes: canvasBoxes(), viewport: dimensions.value });
      if (choice.mode !== viewMode.value) {
        viewMode.value = choice.mode;
        // 自动换档之后，"切回原位"存的那一屏属于另一档，作废。
        savedViewport = null;
      }
    }
    applyView(viewMode.value, true);
  }, 150);
}

watch(() => store.nodeCount, scheduleFit);
watch(() => store.direction, scheduleFit);
// 画布尺寸第一次量出来（以及窗口缩放）时补一次：`fit-view-on-init` 已经关掉，
// 首屏的视图完全由这里给——不补这一枪，默认档位在"进来就有一张图"时不会生效。
// 空画布时改为把布局原点对到正中（理由见 `centerOnOrigin`）。
watch(() => [dimensions.value.width, dimensions.value.height] as const, () => {
  if (!store.content) {
    centerOnOrigin();
    return;
  }
  requestAutoMode();
});

// 换了一张图：档位重新由可读性决定（用户上一次的选择属于上一张图）。
watch([() => store.mode, () => store.mapId, () => store.generatedSummary], () => {
  userPickedMode = false;
  requestAutoMode();
});

// 内容换了：用户没手动选过档位时跟着可读性走。
// 拖动改结构造成的那一次除外——理由见 `contentChangedByDrag`。
//: 上一次有没有内容。用来区分"从空到有"（第一个节点落地 → 先摆正中）与
//: "有到有"（改/展开落地 → 留在原地）。
let hadContent = !!store.content;
watch(() => store.content, () => {
  // 清空（「新对话」/换图）：把视口摆回原点居中，下一个落下来的根就长在正中，
  // 不再从左上角弹出来（理由见 `centerOnOrigin`）。
  // 空画布时 Vue Flow 还没量出尺寸，这次调用通常被 `centerOnOrigin` 里的守卫
  // 挡掉；真正兜底的是下面"从空到有"那次。
  if (!store.content) {
    hadContent = false;
    centerOnOrigin();
    return;
  }
  // **从空到有**：第一棵树落地，先把根摆到屏幕正中（此时画布已就绪，setViewport
  // 一定生效），再由 `requestAutoMode` 按可读性适配。不先摆的话，第一帧的根在
  // 画布左上角，适配在 150ms 后才把它拽到中间——看起来像"图从角落里弹出来"。
  if (!hadContent) {
    hadContent = true;
    centerOnOrigin();
  }
  if (contentChangedByDrag) {
    contentChangedByDrag = false;
    return;
  }
  // 一次 `edit` / `expand` 落地：**视口留在被改的那一处**，不重新适配。
  //
  // 这是缺陷一那条报道的另一半：点"展开这一支"时节点是一个一个流进来的
  // （`scheduleFit` 那条路管着），而真正落地那一刻 `content` 换了一个新引用，
  // 于是这里会再触发一次全图适配——用户看到的是"等了十几秒，图突然缩成一张全图，
  // 中央是根节点"。锚点由 store 在落地时写（`viewAnchor`），这里消费一次就清掉。
  const anchor = store.viewAnchor;
  if (anchor) {
    store.viewAnchor = null;
    // 等布局 computed 把新坐标交给 Vue Flow 再摆：此时读到的 `store.nodes`
    // 才是**新树**的位置，否则会把旧位置的那一屏算出来。
    void nextTick(() => keepAround(anchor, false));
    return;
  }
  if (!userPickedMode) requestAutoMode();
});

// 从引用列表跳过来时把目标挪到视野中心。位置就是布局算出的绝对坐标，
// 中心点 = 左上角 + 半个节点；不需要访问 Vue Flow 内部的节点实例。
// 跳转后关掉自动适配：用户按自己的意志看某一支，下一帧被拉回全图会很难受。
//
// 半个节点取**这个节点自己的**外接框（`data.size`）：判定节点的菱形是 220×110，
// 按 `NODE_SIZE` 加半个会把判定节点跳偏 20/31 像素，而偏移在跳转动画里看不出来。
// 树与鱼骨没有 `data.size`，回退到 `NODE_SIZE`，与改动前逐像素相同。
watch(() => store.focusTick, () => {
  const target = store.nodes.find(node => node.id === store.selectedId);
  if (!target) return;
  store.viewAdjusted = true;
  const width = target.data?.size?.width ?? NODE_SIZE.width;
  const height = target.data?.size?.height ?? NODE_SIZE.height;
  void setCenter(
    target.position.x + width / 2,
    target.position.y + height / 2,
    { duration: 250, zoom: 1 },
  );
});

// 换方向会改掉每个节点的句柄位置（左 / 右 / 上 / 下）。Vue Flow 只在自己重新测量节点时
// 才知道句柄动了，否则连线依旧按旧坐标绘制——表现为线头悬空、或从错误的一侧进出。
// 用"每条连线用了哪两个句柄"做签名：它变了才需要重测，标签更新之类的变化不用。
const handleSignature = computed(() =>
  store.edges.map(edge => `${edge.sourceHandle}>${edge.targetHandle}`).join('|'),
);

/**
 * 节点外接框的签名。
 *
 * 判定节点的菱形比 `NODE_SIZE` 大，句柄的**绝对位置**跟着变（左右句柄在 x 上偏
 * 20 像素、上下句柄在 y 上偏 31 像素）。Vue Flow 的 ResizeObserver 通常能自己发现，
 * 但"测量"与"句柄注册"是两条路，漏一次的表现为"线还挂在旧坐标上"。这里把尺寸也
 * 算进重测的触发条件。
 *
 * 树与鱼骨没有 `data.size`（`stores/mindmap` 只在流程图里发它），签名恒为空串，
 * 这条 watch 对它们一次都不会额外触发。
 */
const sizeSignature = computed(() =>
  store.nodes
    .map(node => `${node.id}:${node.data?.size?.width ?? 0}x${node.data?.size?.height ?? 0}`)
    .join('|'),
);

watch(
  [() => store.direction, () => store.nodeCount, handleSignature, sizeSignature],
  async () => {
    await nextTick();
    updateNodeInternals(store.nodes.map(node => node.id));
  },
  { flush: 'post' },
);

/**
 * 拖动改结构：**手工位置从不落盘，落点是布局给的**。
 * 布局是自动算的（`layoutDiagram` 从 content 推所有坐标），拖动是手动的，两者只能
 * 有一个赢。这一轮选布局，理由三条：
 *
 *  1. 坐标的唯一来源不能有两个。`Node.pos` 至今没有渲染层的读者，给它开一个读点
 *     意味着 `bounds` / `fitView` / 可读性选档 / 收起计数全都要分叉出"手动"这一
 *     支——而那不是用户要的东西（他要的是改关系，位置只是手势的载体）；
 *  2. 用户的原话本身就是**结构**语义（"假如要成为一个节点的父或子"）。他用手势
 *     说的是"我要挂到这儿"，不是"请把这块画布按我的手摆放"；
 *  3. 在 `tidy` 这套几何下，"拖的方向"与"布局给的落点方向"**同构**：拖到右边是
 *     子（子本来就排在右边）、拖到左上是父（父本来就排在左边一层）、拖到上下是
 *     兄弟（兄弟本来就上下排）。于是重排之后节点是**朝手势的方向吸附过去**的，
 *     而不是弹回原点。这一条是这个决定成立的前提，没有它就只剩"拖了个寂寞"。
 *
 * 剩下的观感问题（"松手前不知道会变成什么"）由 `dragOverlay` 那块解决：松手之前
 * 就画出**松手之后的真实位置**（`store.previewMove` 用同一个 `layoutTidy`、同一棵
 * **画布树**算的），于是"弹回"读作"吸附"。
 *
 * 幽灵框能不能守住这个承诺，取决于 `dragOverlay` 里那两个细节（都在那个 computed
 * 的注释里）：用 `viewport` 而不是 `getViewport()`（拖动时 autoPan 会推着视口走），
 * 以及自己算 `flow * zoom + viewport` 而不是用 `flowToScreenCoordinate`。
 */
interface DragHint {
  /**
   * 这一拖现在指向哪一种结果。
   *
   * `move` = 指针落在某个节点的命中区里（`content` 换掉一个父子关系）；
   * `detach` = 指针**不在任何命中区里**，也就是"拖到空白处松手"（把节点从父节点下面
   * 断开）。两者共用同一套预演与同一块指示层，但结论完全不同，所以种类要显式写出来
   * ——从 `targetId` 是否为空反推会在"目标节点刚好在预览里缺席"那一刻判错。
   */
  kind: 'move' | 'detach';
  /** `move` 时是落点目标；`detach` 时是**被拖的节点自己**。 */
  targetId: string;
  /** 只有 `move` 有。 */
  zone?: DropZone;
  side?: DropSide;
  preview: MovePreview;
  /** 光标位置（页面坐标）。跟随光标的那句标签用它，与落点无关。 */
  pointer: { x: number; y: number };
}

const dragHint = ref<DragHint | null>(null);

/**
 * 这一次内容变化是**拖动**引起的：不重新适配视图。
 *
 * 拖动之后必然整支重排，而"重排完就重新适配"会把用户刚调好的视角扔掉一次——他
 * 刚松手，眼睛还停在原地。落点紧挨着他拖到的那个目标（那是他看得见的东西），
 * 所以不重排视图也不会跑到视野外。
 */
let contentChangedByDrag = false;

/** 拖动刚结束的那一下：抑制紧随其后的 click（否则会顺手开合一次折叠）。 */
let dragEndedAt = 0;

/** 鼠标 / 触摸事件的页面坐标。Vue Flow 两种都发（`MouseTouchEvent`）。 */
function pointerOf(event: MouseEvent | TouchEvent): { x: number; y: number } {
  const touch = 'touches' in event
    ? (event.touches[0] ?? event.changedTouches[0])
    : null;
  if (touch) return { x: touch.clientX, y: touch.clientY };
  return { x: (event as MouseEvent).clientX, y: (event as MouseEvent).clientY };
}

/**
 * 节点在画布上的矩形（flow 坐标）。
 *
 * 树与鱼骨没有 `data.size`（`stores/mindmap` 只在流程图里发它），回退到 `NODE_SIZE`
 * ——与布局共读同一份常量，所以这里算出来的框与画出来的框逐像素相同。
 */
function nodeRectOf(node: { position: { x: number; y: number }; data?: { size?: { width: number; height: number } } }): {
  x: number; y: number; width: number; height: number;
} {
  const size = node.data?.size ?? NODE_SIZE;
  return { x: node.position.x, y: node.position.y, width: size.width, height: size.height };
}

/**
 * 指针底下是哪个节点、落在它的哪一侧。
 *
 * 遍历全部节点而不是问 Vue Flow 的命中 API：`store.nodes` 里的坐标是**布局坐标**，
 * 而被拖的那个节点此刻在屏幕上位于手拖的位置——用 Vue Flow 自己的相交判定会把
 * "指针在它自己身上"也算一次命中，于是它自己成了目标。排除它，是这里唯一需要的
 * 判断。
 */
function findDropTarget(
  pointer: { x: number; y: number },
  draggedId: string,
): { id: string; side: DropSide; nearness: number } | null {
  let best: { id: string; side: DropSide; nearness: number } | null = null;
  for (const node of store.nodes) {
    if (node.id === draggedId) continue;
    const hit = dropHitOf(pointer, nodeRectOf(node));
    if (!hit) continue;
    // 两个命中区重叠时取更贴近中心的那一个（见 `dropHitOf` 的 `nearness`）。
    if (!best || hit.nearness < best.nearness) {
      best = { id: node.id, side: hit.side, nearness: hit.nearness };
    }
  }
  return best;
}

/** 双向布局里目标在中心主题的哪一侧；其余三种朝向不读它（恒为 0）。 */
function outwardFor(targetId: string): 1 | -1 | 0 {
  // 与 `zoneDirection` 同一份朝向：`both` 只可能是树自己的朝向，鱼骨（`right`）
  // 与流程（`down`）永远走不进这一支。
  if (zoneDirection.value !== 'both') return 0;
  const root = store.nodes.find(node => node.data?.depth === 0);
  const target = store.nodes.find(node => node.id === targetId);
  if (!root || !target) return 0;
  const rootRect = nodeRectOf(root);
  const targetRect = nodeRectOf(target);
  return outwardOf(
    targetRect.x + targetRect.width / 2,
    rootRect.x + rootRect.width / 2,
  );
}

onNodeDragStart(() => {
  dragHint.value = null;
  // 拖着节点走的时候，那个输入框得让开：它贴在节点下方，而拖动会让节点从它底下
  // 穿过去。更要紧的是它此刻没有意义——用户在做的是结构编辑，不是写一句话。
  cancelIntentSoon();
  store.closeIntent();
});

/**
 * 指针底下是哪个节点、落在它的哪一侧（或一个都没有 = 空白处）。
 *
 * 三档结论，都要在**松手之前**就变成一句看得懂的话，所以这里连"没命中"也是正结果：
 *
 *  - 命中区里 → `move`：把这次拖动翻译成父子 / 兄弟关系；
 *  - 一个都没命中 → `detach`：断开。这是第二轮加的，"拖到空白处"以前是一个什么都不
 *    发生的死手势（`docs/NODE-DRAG.md` §七 把它划在了这一轮）；
 *  - `detach` 自己也可能是非法（它已经是一级分支），那时 `preview.ok=false`，指示层
 *    画红框 + 一句原因，**松手也不改内容**——与 `move` 的非法处理是同一条路。
 */
onNodeDrag(({ node, event }) => {
  // 自由摆放：这一拖**不表达结构**，所以没有任何可预演的东西——不命中测试、不画
  // 幽灵框、不写那句原因。指针底下是哪个节点都不重要，因为谁也不会被挂到谁下面。
  // Node Flow 自己负责让那个节点跟着手走（`:nodes-draggable="true"`），松手时
  // `onNodeDragStop` 把落点写成坐标。
  if (store.freeLayout) {
    if (dragHint.value) dragHint.value = null;
    return;
  }

  const pointer = pointerOf(event);
  const flow = screenToFlowCoordinate(pointer);
  const hit = findDropTarget(flow, node.id);

  if (!hit) {
    const previous = dragHint.value;
    // 上一次已经是"同一个节点在断开"：只挪那句跟随标签。`previewDetach` 要排一次版，
    // 每帧重算是白烧（与下面 `move` 那档同一个理由）。
    if (previous && previous.kind === 'detach' && previous.targetId === node.id) {
      dragHint.value = { ...previous, pointer };
      return;
    }
    dragHint.value = {
      kind: 'detach',
      targetId: node.id,
      pointer,
      preview: store.previewDetach(node.id),
    };
    return;
  }

  const zone = dropZoneOf(hit.side, {
    direction: zoneDirection.value,
    outward: outwardFor(hit.id),
  });
  const previous = dragHint.value;
  if (previous && previous.kind === 'move' && previous.targetId === hit.id && previous.zone === zone) {
    // 目标与方向都没变：只挪那句跟随标签。**不重算预演**——`previewMove` 要构造
    // 一棵新树、排一次版，每帧重算是白烧，而结果一个像素都不会变。
    dragHint.value = { ...previous, pointer };
    return;
  }
  dragHint.value = {
    kind: 'move',
    targetId: hit.id,
    zone,
    side: hit.side,
    pointer,
    preview: store.previewMove({ draggedId: node.id, targetId: hit.id, zone }),
  };
});

/**
 * 把被拖节点放回**布局给的位置**。
 *
 * 松手的两种结局都要走这里，理由不同：
 *  - 落点合法：`content` 换了 → `store.nodes` 重算 → Vue Flow 收到新的 `:nodes`
 *    就该归位。这里写一遍是**兜底**（props 同步与 Vue Flow 内部拖动状态的先后顺序
 *    不由我们定），而且写的是同一个值，幂等。
 *  - 落点非法：`content` 没动 → `:nodes` 不变 → Vue Flow 内部那个节点还停在手拖的
 *    位置上。不写这一遍，用户会看到一个**飘在半空**、连线脱开的节点，而数据里什么
 *    都没变——看起来就像拖动坏了。
 */
function settleDraggedNode(id: string): void {
  const wanted = store.nodes.find(node => node.id === id);
  const live = findNode(id);
  if (!wanted || !live) return;
  // 亚像素差不算"没归位"：缩放会让同一份坐标在两处带上浮点尾数。
  if (Math.abs(live.position.x - wanted.position.x) < 0.5
    && Math.abs(live.position.y - wanted.position.y) < 0.5) return;
  updateNode(id, { position: { x: wanted.position.x, y: wanted.position.y } });
}

/**
 * 自由摆放模式下松手：把这一格写进 `content`（契约 `Node.pos`）。
 *
 * ## 换算为什么在这里、而不在 store
 *
 * Vue Flow 的 `node.position` 是**左上角**，而布局层的 `positions` 是**节点中心**
 * （`LayoutResult`）。尺寸只有渲染层知道——流程图里判定节点是 220×110，其余是
 * `NODE_SIZE`，而"哪个节点多大"是 `data.size` 的事（`stores/mindmap` 只在流程图里
 * 发它）。所以半个尺寸在这边加，store 收到的永远是中心。
 *
 * ## 为什么坐标能"共享"
 *
 * 写进去之后 `store.nodes` 重算，`layout/index.ts::withPinnedPositions` 把中心盖回
 * 布局结果，于是这台机器上看到的落点就是别的客户端打开时会算出来的那一格。位置
 * 从"这台机器的视图私有物"变成"这张图的数据"——这就是这一环的全部。
 */
function pinDraggedNode(node: {
  id: string;
  position: { x: number; y: number };
  data?: { size?: { width: number; height: number } };
}): void {
  const size = node.data?.size ?? NODE_SIZE;
  store.commitNodePosition(node.id, {
    x: node.position.x + size.width / 2,
    y: node.position.y + size.height / 2,
  });
}

onNodeDragStop(({ node }) => {
  const hint = dragHint.value;
  dragHint.value = null;
  dragEndedAt = performance.now();

  // 自由摆放：**不 settle**。
  //
  // 上面那条 `settleDraggedNode` 是结构模式下"把节点放回布局给的位置"（吸附的最后一
  // 帧）。在摆位置模式下，手放的位置**就是**目标位置，把它写回布局给的旧位置等于
  // 把这次操作抹掉——而写进 `content.pos` 之后 `store.nodes` 本来就会算出同一格，
  // 所以这里连一次 `updateNode` 都不需要。
  if (store.freeLayout) {
    pinDraggedNode(node);
    return;
  }

  // `preview.ok` 只有**结构**含义（落点允不允许），不含"几何算不算得出"。
  // 它曾经混着两件事：预演拿不到坐标就报 `ok:false`，于是这里直接 return、
  // 内容不变、`status` 也不写——用户看到的是"拖了一下，什么都没发生"。
  if (!hint || !hint.preview.ok) {
    settleDraggedNode(node.id);
    return;
  }

  if (hint.kind === 'detach') {
    // **不设 `contentChangedByDrag`**，这是与 `move` 唯一一处刻意的不对称。
    //
    // 普通拖动的落点紧挨着用户看得见的目标，所以松手之后不重新适配也不会跑出视野。
    // 断开的落点是**根的最后一位**——它可能在画布另一头，离原位一整屏。那时不重新
    // 适配，用户看到的就是"拖到空白处，节点不见了"。
    const result = store.detachNode(node.id);
    void nextTick(() => settleDraggedNode(node.id));
    if (!result.ok) return;
    return;
  }

  contentChangedByDrag = true;
  const result = store.moveNodeTo({
    draggedId: node.id,
    targetId: hint.targetId,
    zone: hint.zone!,
  });
  // `store.nodes` 是 computed，要等下一个 tick 才把新坐标交给 Vue Flow。归位放在
  // 那之后；此时它已经指向**新结构**给的位置，所以这一步就是"吸附"的最后一帧。
  void nextTick(() => settleDraggedNode(node.id));
  // 内容层拒掉了（环、深度）时 `content` 并没变，那个"跳过适配"的标记必须还回去，
  // 否则下一次真正的内容变化会少适配一次视图。
  if (!result.ok) contentChangedByDrag = false;
});

/**
 * 指示层要的那几个坐标。
 *
 * 全部换算到**外层 shell 的坐标系**里。这里刻意不用 Vue Flow 的
 * `flowToScreenCoordinate`：它的实现是 `(point + 容器偏移) * zoom + translate`，
 * 把容器偏移也乘了一次 zoom——容器的 y 是 48（顶栏高度），zoom 是 1.2 时它给出的
 * 位置比真实位置偏 9.7px "少一格"，而这个偏差随 zoom 变化（缩放一次，幽灵框就和
 * 落点错开一点）。视口变换的定义是 `translate → scale`，所以正确的换算是
 * `flow * zoom + viewport`，一行写完，没有任何需要猜的地方。
 *
 * 幽灵框的位置来自 `previewMove().rect`——那是 `layoutTidy` 在**假设的新树**上算
 * 出来的真位置，所以它画在哪里，松手之后节点就落在哪里。
 */
const dragOverlay = computed(() => {
  const hint = dragHint.value;
  // **先判 `hint` 再读 DOM**：`getBoundingClientRect()` 会强制一次 layout，而这个
  // computed 挂在模板的 `v-if` 上，每次重渲染都会求值。不拖动时它必须**零开销**
  // ——顺序颠倒的那一版会让"136 个节点、点几次折叠"这段路多出上百次强制重排，
  // 实测把一条 3 秒的画布用例推过了 5 秒超时。
  if (!hint) return null;
  const origin = shell.value?.getBoundingClientRect();
  if (!origin) return null;

  /**
   * 光圈画在**那条会被动的关系的另一端**上。
   *
   *  - `move`：目标节点——"这次要挂到它身上"；
   *  - `detach`：**原来的父节点**——"要断的是它俩之间那条边"。空白处没有任何视觉
   *    锚点说明会断哪条边，这一圈就是这个功能的可读性本身：没有它，"拖到空白处"
   *    与"拖了一下没对准"在松手之前长得一模一样，而两者的结果一个是改结构、一个是
   *    什么都不发生。
   *
   * 父节点可能已经被视图收起（它不在 `store.nodes` 里）——那时不画光圈，只留幽灵框
   * 与那句话；这是"看不见的关系就不去指它"，而不是画错位置。
   */
  const ringId = hint.kind === 'detach' ? hint.preview.detachedFrom : hint.targetId;
  const ring = ringId ? store.nodes.find(node => node.id === ringId) : undefined;

  /**
   * **必须读响应式的 `viewport`，不能读 `getViewport()`。**
   *
   * `getViewport()` 是一次性的取值，不会让这个 computed 与视口建立依赖。而拖动时
   * `autoPanOnNodeDrag` 会把画布慢慢推着走（拖到画布边缘就会发生），视口一变，
   * 同一个 flow 坐标对应的屏幕位置就变了——但 `dragHint` 只在目标/方向变化时才换
   * 对象，于是 computed 不重算，幽灵框停在**旧视口**算出来的位置上。
   *
   * 实测表现：拖到画布上方边缘时 autoPan 让内容下移 48px，幽灵框比真实落点高 48px。
   * 幽灵框与落点错开，恰恰是这一层要避免的那件事。
   */
  const view = viewport.value;

  const toScreen = (point: { x: number; y: number }) => ({
    left: `${point.x * view.zoom + view.x}px`,
    top: `${point.y * view.zoom + view.y}px`,
  });

  const ringRect = ring ? nodeRectOf(ring) : null;
  const ghost = hint.preview.rect;

  const labelOf = (id: string | undefined): string => {
    if (!id) return '节点';
    return store.nodes.find(node => node.id === id)?.data?.label ?? '节点';
  };

  return {
    ok: hint.preview.ok,
    target: ringRect
      ? {
        ...toScreen({ x: ringRect.x, y: ringRect.y }),
        width: `${ringRect.width * view.zoom}px`,
        height: `${ringRect.height * view.zoom}px`,
      }
      : null,
    ghost: ghost
      ? {
        ...toScreen({ x: ghost.x, y: ghost.y }),
        width: `${ghost.width * view.zoom}px`,
        height: `${ghost.height * view.zoom}px`,
      }
      : null,
    label: {
      left: `${hint.pointer.x - origin.x}px`,
      top: `${hint.pointer.y - origin.y}px`,
      // 光标靠右边缘时把标签翻到左边：那句话是这一层唯一能读的文字，被裁掉一半
      // 就等于没有。用 `transform` 而不是两个 tailwind 类叠加——后者会共用同一个
      // `--tw-translate-x` 变量，两句话只能活一句。
      transform: hint.pointer.x - origin.x > origin.width - 220
        ? 'translate(calc(-100% - 12px), -50%)'
        : 'translate(12px, -50%)',
    },
    text: hint.preview.ok
      ? (hint.kind === 'detach'
        ? detachPendingLabel(labelOf(hint.targetId), labelOf(hint.preview.detachedFrom))
        : dropPendingLabel(labelOf(hint.targetId), hint.zone!))
      : hint.preview.reason ?? '这里放不下',
  };
});

onBeforeUnmount(() => {
  clearTimeout(fitTimer);
  cancelIntentSoon();
  window.removeEventListener('keydown', onKeydown);
});
</script>

<template>
  <!--
    画布要能拿到焦点：`tabindex="0"` 让它进 Tab 序列，也让"点了画布 → 键盘改图"
    这条链成立。焦点环只在键盘走到这里时出现（`focus-visible`），鼠标点画布不长出
    一圈框。

    `id` 是**键盘模型的一部分**，不是给测试用的钩子：三个组件（本画布、节点内联
    编辑、就地输入框）在卸载后都要把焦点还给这里，而它们互相拿不到 ref。id 的常量
    定义在 `canvas-focus.ts::CANVAS_SHELL_ID`，这里是它唯一的落地点。
  -->
  <div
    :id="CANVAS_SHELL_ID"
    ref="shell"
    tabindex="0"
    aria-label="导图画布"
    class="relative h-full w-full outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-sky-300"
    @dblclick="onShellDoubleClick"
  >
    <VueFlow
      :nodes="store.nodes"
      :edges="store.edges"
      :nodes-draggable="true"
      :nodes-connectable="false"
      :elements-selectable="true"
      :pan-on-drag="true"
      :zoom-on-scroll="true"
      :zoom-on-double-click="false"
      :min-zoom="MIN_ZOOM"
      :max-zoom="MAX_ZOOM"
      :fit-view-on-init="false"
      class="h-full w-full"
    >
      <!--
        两层网格：20px 细格给"可以吸附到哪儿"，100px 粗格给"我现在在图的哪一段"。

        只画细格时，平移到空白处整屏是均匀的灰，眼睛失去参照物——粗格就是坐标。
        用两个 `Background` 叠出来而不是换成一张静态 CSS 底纹：这张图是要拖、要缩的，
        底纹若钉在屏幕上，拖动时画布在动、格子不动，读起来像"节点在格子上面滑"。

        粗格透明度 0.07、细格 0.035（`docs/previews/app.css:48-63` 的同一对数）。
        早期一版整层用了 0.12，63 个节点的图看上去像画在白格纸上的草稿：网格是
        **背景**，节点才是内容。
      -->
      <Background :gap="100" variant="lines" pattern-color="rgb(15 23 42 / 0.07)" />
      <Background :gap="20" variant="lines" pattern-color="rgb(15 23 42 / 0.035)" />
      <template #node-mind="nodeProps">
        <MindNode
          v-bind="nodeProps"
          :editing="store.editingId === nodeProps.id"
          @commit="label => store.commitLabel(nodeProps.id, label)"
          @next="label => store.commitAndAddChild(label)"
          @toggle-fold="toggleFold(nodeProps.id)"
          @collapse="collapseFold(nodeProps.id)"
          @expand-branch="expandBranch(nodeProps.id)"
          @open-refs="store.openRefs(nodeProps.id)"
          @cancel="store.endEdit()"
        />
      </template>
      <!--
        附加边（条件分支 / 汇合 / 回退）。注册成 `edge-mindEdge` 就够——
        `stores/mindmap` 只给附加边挂 `type: 'mindEdge'`，父子线仍然走内置的
        smoothstep。两条路分开是刻意的：父子线是布局的一部分（必须跟着 tidy 的
        句柄走），附加边是叠加语义（要标签、要按 kind 换画法），合成一个组件只会
        让父子线的渲染被附加边的逻辑拖住。
      -->
      <template #edge-mindEdge="edgeProps">
        <MindEdge v-bind="edgeProps" />
      </template>
      <!--
        跨节点关系线（`relations`）的渲染器**已撤**（2026-12 用户裁定：画布上不要
        那些带「依据」的虚线）。store 不再为它生成边（`stores/mindmap.ts` 的 `edges`），
        所以这里连 `#edge-mindRelation` 这个命名槽也不必留：没有边引用它时它本来
        就不会被调用，但留着会让人以为这条通道还活着。
      -->
      <!--
        鱼骨图的骨线（主骨段 + 60° 斜骨、以及原因那截水平短线）。点的来源是
        `layout/fishbone.ts` 算好的折线，这里只描边——几何不在这层猜。
      -->
      <template #edge-fishbone="edgeProps">
        <FishboneEdge v-bind="edgeProps" />
      </template>
    </VueFlow>

    <!--
      拖动落点指示。**这是"拖动改结构"能被看懂的唯一原因**，不是可选装饰：
      松手之后节点落在布局给的位置（见 `dragHint` 那段的三条理由），没有这一层，
      用户看到的就是"拖过去、弹回来"。它画的幽灵框位置取自 `store.previewMove`
      ——与真正落地时同一个 `layoutTidy`、同一棵假设树，所以"画在哪儿就落在哪儿"。

      三层信息，缺一层都会有一类错解：
        · 目标节点的光圈   → "这次要动的是**这一条**关系"（画布上同时有上百个节点）
        · 幽灵框           → "它会落在这里"。位置本身就是答案，用户不需要记住
                            "左父右子"这条约定
        · 跟随光标的一句话 → 用**关系**措辞（"成为 A 的子节点"）而不是方向措辞；
                            非法时这里换成原因，于是"禁止"发生在松手之前，而不是
                            松手之后弹一句"操作失败"
    -->
    <div
      v-if="dragOverlay"
      data-test="drag-overlay"
      class="pointer-events-none absolute inset-0 z-30"
    >
      <div
        v-if="dragOverlay.target"
        data-test="drag-target"
        class="absolute rounded-lg ring-4"
        :class="dragOverlay.ok ? 'ring-sky-400/35' : 'ring-rose-400/35'"
        :style="dragOverlay.target"
      />
      <div
        v-if="dragOverlay.ghost"
        data-test="drag-ghost"
        class="absolute rounded-lg border-2 border-dashed"
        :class="dragOverlay.ok ? 'border-sky-500 bg-sky-400/15' : 'border-rose-400 bg-rose-300/10'"
        :style="dragOverlay.ghost"
      />
      <div
        data-test="drag-label"
        class="absolute whitespace-nowrap rounded px-2 py-1 text-[11px] font-medium text-white shadow"
        :class="dragOverlay.ok ? 'bg-sky-600' : 'bg-rose-600'"
        :style="dragOverlay.label"
      >{{ dragOverlay.text }}</div>
    </div>

    <!--
      就地输入框：点节点 → 它出现在节点正下方 → 写一句话按回车 → 模型改这一处。
      它自己 `Teleport` 到 `body`（不跟着画布缩放，理由见组件头），所以放在模板的
      哪一层都不影响渲染位置；留在这里是因为**它的生命周期归画布**——点节点/点空白/
      双击/开始拖动都由本组件的四个回调关掉它，放到 `App.vue` 反而要把这套开关再抄
      一遍。
    -->
    <NodeIntentBox />

    <!-- 空态用「画布上一个节点都没有」判断，而不是「content 为空」：生成中预览
         会长出节点，这时再压一条占位文字，正好盖住用户想看的生长过程。
         三件东西，从上往下：一个图（空画布的抽象画，不是插画）、一句"这里还没有东西"、
         一句"下一步做什么"。第一句是**陈述**，第二句才是指令——两句话都在做同一件事
         （"这里空着"）就成了废话。 -->
    <div
      v-if="store.nodeCount === 0 && !store.busy"
      data-test="canvas-empty"
      class="pointer-events-none absolute inset-0 flex flex-col items-center justify-center gap-1.5 px-6 text-center"
    >
      <!-- 空态的画是"一个还没长开的图"，不是插画：一个父位、两个子位、一条还没接上的
           折线。56px 是这一屏唯一能撑住重量的尺寸——44px 在 1440 宽的画布里淡到像
           一块没加载出来的图。描边压到 22% 而不是取 `--color-line-strong`：它得退到
           文字后面去，否则读者先看见框、后看见那句话。 -->
      <svg
        class="mb-3 h-14 w-14"
        viewBox="0 0 44 44"
        fill="none"
        stroke="rgb(15 23 42 / 0.22)"
        stroke-width="1.5"
        aria-hidden="true"
      >
        <rect x="3" y="17" width="12" height="10" rx="2.5" />
        <rect x="29" y="5" width="12" height="10" rx="2.5" />
        <rect x="29" y="29" width="12" height="10" rx="2.5" />
        <path d="M15 22h6v-12h8M21 22v12h8" stroke-linecap="round" />
      </svg>
      <p class="text-sm font-medium text-ink-soft">这张图还是空的</p>
      <p class="text-2xs text-ink-mute">写主题或上传材料</p>
    </div>
    <p
      v-else-if="store.nodeCount === 0 && store.busy"
      class="pointer-events-none absolute inset-0 flex items-center justify-center text-sm text-slate-400"
    >
      正在生成，稍候…
    </p>

    <!--
      左上：画布工具。三组一颗一颗排开，顺序就是语义顺序——
        · 撤销 / 重做：改这张图（所以横着排在最前，和编辑动作连着）
        · 适应宽度 / 全图 / 详情：这一屏看多少（视口与栏位是同一类事）
        · 朝向四颗：这张图往哪边长（**非树型整组不出现**，不是禁用灰按钮——
          流程图的阶段主轴和鱼骨的主骨都是算出来的，没有"换个方向"这回事）

      尺寸 28px 比顶栏的 32px 小一档，理由见 `styles.css` 那段分节注释。
    -->
    <div v-if="store.content" class="app-tools">
      <div class="app-toolbar" role="toolbar" aria-label="画布工具">
        <button
          type="button"
          class="app-tool"
          title="撤销（Ctrl+Z）"
          aria-label="撤销"
          :disabled="!store.canUndo"
          @click="store.undo()"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M9 14 4 9l5-5" /><path d="M4 9h10a6 6 0 0 1 0 12h-3" /></svg>
        </button>
        <button
          type="button"
          class="app-tool"
          title="重做（Ctrl+Shift+Z）"
          aria-label="重做"
          :disabled="!store.canRedo"
          @click="store.redo()"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="m15 14 5-5-5-5" /><path d="M20 9H10a6 6 0 0 0 0 12h3" /></svg>
        </button>

        <!--
          翻译的入口。它跟着「撤销 / 重做」这一组，而不是塞进「详情」抽屉：翻译回答的是
          "这张图在另一种语言里长什么样"（整张图的**阅读动作**），与"此刻选中了哪个节点"
          无关；塞进编辑面板的后果是具体的——想看译文得先点开一个叫「节点详情」的抽屉，
          而那里当时可能正写着"还没选中节点"。

          浮层只在点开时**挂载**（`AppView` 的 `translateOpen` 配 `v-if`）：不点开就一个
          请求都不发。整条工具栏本来就在 `store.content` 里，空画布上不会出现。
        -->
        <button
          type="button"
          data-test="translate-open"
          class="app-tool app-tool--label"
          aria-label="翻译成另一种语言"
          :aria-pressed="props2.translateOpen === true"
          title="翻译成另一种语言：译完一条画一条，坐标不动"
          @click="emit('toggle-translate')"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M4 5h9" /><path d="M8.5 5v2c0 4-2 7-4.5 8.5" /><path d="M6 9.5c1.5 2.5 3.5 4.5 6 5.5" /><path d="m13 20 4-10 4 10" /><path d="M14.5 17h5" /></svg>
          <span class="lbl">翻译</span>
        </button>

        <span class="app-tool-sep" />

        <button
          type="button"
          data-test="view-mode-width"
          class="app-tool app-tool--label"
          aria-label="适应宽度"
          :aria-pressed="viewMode === 'fit-width'"
          title="显示比例"
          @click="setView('fit-width')"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M3 4v16" /><path d="M21 4v16" /><path d="M6 12h12" /><path d="m8.5 9.5-2.5 2.5 2.5 2.5" /><path d="M15.5 9.5 18 12l-2.5 2.5" /></svg>
          <span class="lbl">适应宽度</span>
        </button>
        <button
          type="button"
          data-test="view-mode-all"
          class="app-tool app-tool--label"
          aria-label="全图"
          :aria-pressed="viewMode === 'fit-all'"
          title="适应视口"
          @click="setView('fit-all')"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8V5a2 2 0 0 1 2-2h3" /><path d="M16 3h3a2 2 0 0 1 2 2v3" /><path d="M21 16v3a2 2 0 0 1-2 2h-3" /><path d="M8 21H5a2 2 0 0 1-2-2v-3" /><rect x="9" y="9" width="6" height="6" rx="1" /></svg>
          <span class="lbl">全图</span>
        </button>
        <button
          type="button"
          class="app-tool app-tool--label"
          aria-label="节点详情"
          title="节点详情与本次改动"
          @click="emit('toggle-side')"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M15 4v16" /></svg>
          <span class="lbl">详情</span>
        </button>
        <!--
          自由摆放：拖动落点是**坐标**还是**结构**的开关（`store.freeLayout`）。

          它必须是一个看得见的按钮，而不是一个修饰键：同一个拖动手势在两个模式下的
          结果完全不同（一边换父子关系、一边摆位置），只有一个明示的状态能让用户知道
          自己现在在改哪一种。这也是"`pos` 只在用户亲手摆时才写"在界面上的唯一出口——
          自动布局永远不会点这个按钮。

          挂在「详情」右边、**在分隔线之前**：它改的是"这一屏怎么呈现"，与视档同一类；
          而朝向四颗改的是图的结构，隔在分隔线另一头。也只对树型出现
          （`isTreeContent`）——流程图的阶段主轴与鱼骨图的主骨都是算出来的线，节点被
          挪走而线不跟着走，画出来是断的。

          `@pointerdown.stop`：它浮在画布上，而画布有"点空白处取消选中"的行为，不清掉
          冒泡会让点这个按钮顺手把选中清空。
        -->
        <button
          v-if="store.isTreeContent"
          type="button"
          data-test="free-layout"
          class="app-tool app-tool--label"
          :aria-pressed="store.freeLayout"
          aria-label="自由摆放"
          title="自由摆放"
          @pointerdown.stop
          @click="store.setFreeLayout(!store.freeLayout)"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v18M3 12h18" /><path d="m15 6-3-3-3 3" /><path d="m15 18-3 3-3-3" /><path d="m6 15-3-3 3-3" /><path d="m18 15 3-3-3-3" /></svg>
          <span class="lbl">自由摆放</span>
        </button>

        <template v-if="store.content && store.isTreeContent">
          <span class="app-tool-sep" />
          <button
            v-for="item in directions"
            :key="item.value"
            type="button"
            class="app-tool"
            :aria-pressed="store.direction === item.value"
            :aria-label="item.aria"
            :title="item.title"
            @click="store.setDirection(item.value)"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path :d="item.icon" /></svg>
          </button>
        </template>
      </div>

      <!--
        **视野行的口径是"视野内"，不是"显示"**：折叠之后画布上可能只有 40 个节点，
        而顶栏写着「136 个节点」，两个数都对，但不在画布上说破，用户扫一眼就会以为
        树就这么大——那正是折叠退休（`docs/FOLD-RETIRED.md` §1）要躲开的判断失误。
        所以这行**常驻**（有截断就显示），并且带一个「全部展开」的出口：
        不是"可点开就行"，是"随时能看见总量 + 一键看全"。
      -->
      <div v-if="store.nodeCount > 0 && (store.hiddenNodeCount > 0 || store.viewExpandAll || store.viewExpandedNodes.size)" class="app-viewrow">
        <template v-if="store.hiddenNodeCount > 0">
          <span data-test="view-fold-state">视野内 <span class="num seen">{{ store.nodes.length }}</span> / <span class="num">{{ store.nodeCount }}</span></span>
          <button
            type="button"
            data-test="view-expand-all"
            class="act"
            title="全部展开"
            @click="setFolded(true)"
          >全部展开</button>
          <button
            v-if="store.viewExpandAll || store.viewExpandedNodes.size || store.viewCollapsedNodes.size"
            type="button"
            data-test="view-fold-cap"
            class="act"
            :title="capHint"
            @click="setFolded(false)"
          >收起到上限</button>
        </template>
        <!-- 全展开／全摊开之后那一档：同样要说明"现在是全部"，并且留一条一次到位的回程路。
             没有它，「全部展开」就是一次性的破坏（字小到看不清，还得一个个点回去）。 -->
        <template v-else-if="store.nodeCount > 0 && (store.viewExpandAll || store.viewExpandedNodes.size)">
          <span data-test="view-fold-state">视野内 <span class="num seen">{{ store.nodeCount }}</span> / <span class="num">{{ store.nodeCount }}</span></span>
          <button
            type="button"
            data-test="view-fold-cap"
            class="act"
            :title="capHint"
            @click="setFolded(false)"
          >收起到上限</button>
        </template>
        <!-- 装不下时说一句去哪儿看、还剩多少。这一档的代价必须写出来，而不是让用户猜：
             "只显示了一部分"告诉他发生了什么，"还有 N 个节点在视野外"告诉他代价有多大。
             它与上面那行**不是二选一**：折叠到 40 个之后照样可能装不下。 -->
      </div>
      <div
        v-if="clipped && viewMode === 'fit-width'"
        data-test="view-clipped"
        class="app-viewrow app-viewrow--hint"
      >视野外 {{ offscreen }} 个</div>
    </div>

    <!--
      右下缩放。放在右下而不是和工具条挤一起：撤销是"改这张图"，缩放是"看这张图的
      哪一部分"，两件不同层级的事。右上角已有「自由摆放」，右中也让给了视档，
      右下是画布上唯一没被占住的一角。

      百分比取 `viewport.zoom`，自己记一个数会和滚轮 / 双指 / 适配对不上。
    -->
    <div
      v-if="store.nodeCount > 0"
      ref="zoomRef"
      class="app-zoom"
      :style="zoomStyle"
      role="group"
      aria-label="缩放"
    >
      <button type="button" class="app-tool" title="缩小" aria-label="缩小" @click="zoomBy('out')">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14" /></svg>
      </button>
      <button type="button" class="pct" aria-label="回到 100%" title="回到 100%" @click="zoomReset">{{ zoomPercent }}</button>
      <button type="button" class="app-tool" title="放大" aria-label="放大" @click="zoomBy('in')">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14" /><path d="M12 5v14" /></svg>
      </button>
    </div>
  </div>
</template>
