import type { DiagramType, MindEdge, MindNode } from '../../api/types';
import { layoutFishbone, type FishboneGeometry } from './fishbone';
import { layoutFlow, type NodeSize } from './flow';
import { layoutTidy, type Direction, type LayoutResult } from './tidy';

/**
 * 用户亲手摆过的那几格（`Node.pos`）盖回布局结果上。
 *
 * ## 为什么覆盖在**这一层**，而不是画布组件里
 *
 * 布局是坐标的**唯一**产出点（`docs/NODE-DRAG.md` §一），所以"某人摆过这一格"这条
 * 信息只能在产出点被消费。放到组件里就变成第二个产出点：`edges` 的连线句柄是按坐标
 * 反推的（`childSide`），坐标分家之后线会从一个位置连到另一个位置。
 *
 * ## 判据：有 `pos` 用 `pos`，没有就算
 *
 * `Node.pos` 的**存在性**就是"这一格是人摆的还是算的"这个问题的答案——它是契约里
 * 唯一的那个标记，不需要"手动布局"这种整图级开关来背书。没带 `pos` 的节点一律走
 * 布局，所以"保存过一次"不会把没拖过的节点固化成旧位置（而那正是自动布局存在的
 * 理由）。带 `pos` 的节点则在**任何**客户端、任何窗口尺寸下都落在同一格——"两个人
 * 看到同一张图"在坐标这一项上就成立。
 *
 * ## 零 `pos` 时**必须**原样返回同一个对象
 *
 * 没有节点带坐标时这里一个字节都不动（连 `positions` 都不复制）。树型布局有大量用例
 * 逐像素钉着 `layoutTidy` 的产出，任何"顺手包一层"都会让它们全部失去意义——而它们
 * 是"自动布局没被这次改动碰到"的唯一证据。
 *
 * 坐标口径：`positions` 是**节点中心**（见 `LayoutResult`），所以 `Node.pos` 也存中心。
 * 存左上角会要求这里知道每种图型的节点尺寸（流程图的判定节点比 `NODE_SIZE` 大），
 * 而尺寸是渲染层的知识，不该在布局层再写一遍。
 */
function withPinnedPositions(layout: DiagramLayout, root: MindNode): DiagramLayout {
  const pinned = new Map<string, { x: number; y: number }>();
  const stack: MindNode[] = [root];
  while (stack.length > 0) {
    const node = stack.pop()!;
    const pos = node.pos;
    if (pos) pinned.set(node.id, { x: pos.x, y: pos.y });
    for (const child of node.children) stack.push(child);
  }
  if (pinned.size === 0) return layout;

  const positions = new Map(layout.positions);
  for (const [id, point] of pinned) {
    // 只覆盖布局算出来的那些 id：`pos` 指向一个已经不在树上的节点（用户删了那一支）
    // 时静默略过。这与 `branch_digests` 不做键校验是同一条取舍——多出来的键不是
    // 错误，只是没有意义，而它不该让整张图打不开。
    if (positions.has(id)) positions.set(id, point);
  }
  return { ...layout, positions };
}

/**
 * 图型 → 布局的分派点。
 *
 * 为什么分派落在**布局层**而不是 `MindMapCanvas.vue`：
 *
 * 画布组件吃的是 store 里已经算好的 `nodes` / `edges`（扁平节点 + 连线），它手上
 * 没有任何一棵可以重排的树；而连线的手柄（`out-left` / `in-top`…）是**按坐标**
 * 反推的（`childSide`），节点一换算法，连线必须跟着换。分派若写在组件里，坐标会
 * 与连线分家：组件按鱼骨摆节点，store 里的 `edges` 仍在按树布局的坐标挑句柄。
 *
 * 所以分派只有一处：store 的 `layout` computed 调本函数，`nodes` 与 `edges` 都从
 * 同一份结果里读。组件那边仍然只做一件事——按 `type` 把连线交给对应的渲染器
 * （`smoothstep` / `mindEdge` / `fishbone`）。
 *
 * 三种图型共用 `LayoutResult` 这个出参形状（`positions` 是**节点中心**），额外的
 * 几何（流程图的回退边、鱼骨图的骨线）作为可选字段挂在同一份结果上，谁需要谁读。
 */
export interface DiagramLayout extends LayoutResult {
  /**
   * 流程图才有：**每个**节点的外接框（判定节点的菱形比 `NODE_SIZE` 大）。
   *
   * 可选并且**只由 `layoutFlow` 填**，所以"有没有这个字段"就是"这张图是不是按流程
   * 排的"的判据。渲染层拿它当 gate：没有它 → 尺寸恒为 `NODE_SIZE`、形状恒为矩形，
   * 树与鱼骨的画法与加菱形之前逐像素相同（哪怕节点上带着 `role`）。
   */
  sizes?: Map<string, NodeSize>;
  /** 流程图才有：目标层号 ≤ 源层号的附加边 id。 */
  backEdges?: ReadonlySet<string>;
  /** 鱼骨图才有：主骨与斜骨上的挂点（`父id->子id` → 折线）。 */
  fishbone?: FishboneGeometry;
}

export interface DiagramInput {
  root: MindNode;
  /** 画布上的附加边（`MindMapContent.edges`）。树布局不看它。 */
  edges?: readonly MindEdge[];
  /** `content.diagram_type`；缺省（旧图）按 `tree`。 */
  diagramType?: DiagramType;
  /** 树布局的朝向。鱼骨与流程图的几何是固定的，忽略它（见各自文件头）。 */
  direction?: Direction;
}

/**
 * 这张图是什么图型。
 *
 * `?? 'tree'` 只能出现在这一处：`diagram_type` 是后加的字段，库里所有旧图都没有
 * 它，而它们全部由思维导图那条提示词生成。写成 `=== 'tree'` 判断会把旧图判成
 * "未知图型"，落到某个 fallback 分支上——那正是"打开旧图，画布变了"的来源。
 */
export function diagramTypeOf(content: { diagram_type?: DiagramType } | null | undefined): DiagramType {
  return content?.diagram_type ?? 'tree';
}

/**
 * 按图型算布局。
 *
 * `tree` 这条分支必须**逐像素**等于 `layoutTidy(root, { direction })`：树布局有
 * 大量用例钉着坐标，任何参数换值、任何中间层归一都会让它们一起变。所以这里对它
 * 不做任何加工，原样透传（`direction` 没给就什么都不传，与旧调用的入参一字不差）。
 *
 * 收尾那道 `withPinnedPositions` 不破坏这条承诺：没有任何节点带 `pos` 时它返回的是
 * **同一个** `LayoutResult` 对象（连 `positions` 都不复制），既有用例仍然逐像素相等。
 * 换句话说，"这次改动有没有碰到自动布局"由"那张图有没有用户摆过的节点"决定，
 * 而不是由代码路径决定。
 */
export function layoutDiagram(input: DiagramInput): DiagramLayout {
  const { root, edges = [], diagramType = 'tree', direction } = input;

  const layout = diagramType === 'fishbone'
    ? layoutFishbone(root)
    : diagramType === 'flowchart'
      ? layoutFlow(root, edges)
      : layoutTidy(root, direction === undefined ? {} : { direction });

  return withPinnedPositions(layout, root);
}
