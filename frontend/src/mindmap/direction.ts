import type { DiagramContent, LayoutKind, MindMapContent, MindMapTheme } from '../api/types';
import type { Direction } from '../canvas/layout/tidy';
import { isTree } from './shape';

/**
 * `Direction`（界面上的四种朝向）与契约 v2 的 `layout` + `theme.direction` 互转。
 *
 * ## 两个字段的分工
 *
 * `layout` 决定树"怎么排"（经典横向 / 纵向 / 手动坐标 / 将来的时间线），
 * `theme.direction` 决定树"往哪边长"。界面把它们合成一个四选一控件，换算只在这一处
 * 发生，别的地方不要自己拼 `layout`。
 *
 * ## 为什么 `down` 必须同时写进 `theme.direction`
 *
 * `layout` 是**单值**的，而"用户亲手摆过"也是它的一档（`manual`，坐标 `pos` 的准入
 * 门，见 `contracts/mindmap.py::validate_tree`）。于是「一张向下的图」+「用户拖了一个
 * 节点」这两个事实无法同时装进 `layout`——它必须让给 `manual`，"向下"就被抹掉了，
 * 界面回落成"向右"，整棵树横向重排。
 *
 * 这不是理论问题：自由摆放开着的时候，拖任意一个节点松手都会走
 * `commitNodePosition` → `layout: manual`，而 `directionOf` 只从 `layout` 读 `down`，
 * 于是**每一张图拖完之后都变成向右**，不管它原本往哪边长。
 *
 * 所以方向另存一份在 `theme.direction` 里（它不与坐标争位），`layout` 继续管排布
 * 引擎。旧记录里 `layout == 'vertical'` 仍然读作 down，行为不变。
 *
 * **只有树有 `layout`。** 鱼骨的排布是几何定死的（主骨横贯、骨按类别固定上下
 * 交替），流程的分层永远是上下（dagre TB）——它们的"朝向"不是用户选项，所以
 * 那两个类型上根本没有 `layout` 字段（`extra="forbid"`，多写一个键就是保存 422）。
 */
export function directionOf(content: DiagramContent | null | undefined): Direction {
  if (!content) return 'right';
  // `theme.direction` 是权威：它不与坐标争位，`layout == 'manual'` 时也只有它还在。
  const direction = content.theme?.direction;
  if (direction === 'down' || direction === 'left' || direction === 'both') return direction;
  // 旧记录可能只有 `layout == 'vertical'`（那时还没往 `direction` 写 down）。
  if (isTree(content) && content.layout === 'vertical') return 'down';
  return 'right';
}

/**
 * 把朝向写进 content，返回新对象（不改入参，撤销栈拿的是旧快照）。
 *
 * ## `layout` 什么时候动、什么时候不动
 *
 * - `manual`（有人摆过坐标）**永远不动**：它是坐标的准入门，改掉它会让那张图在下
 *   一次保存时 422（`validate_tree`：非 manual 不许带 `pos`）。方向改由
 *   `theme.direction` 承担——这正是"自由摆放 + 换方向"能同时成立的原因。
 * - 其余情况在 `tree` / `vertical` 之间切换，与改动前逐字节相同。
 * - `logic` / `timeline` 这类别人存下的布局**不降级**：抹掉它等于用一次"换方向"
 *   丢掉一个我们还不认识的布局类型。
 */
export function withDirection(content: MindMapContent, direction: Direction): MindMapContent;
export function withDirection(content: DiagramContent, direction: Direction): DiagramContent;
export function withDirection(content: DiagramContent, direction: Direction): DiagramContent {
  const theme: MindMapTheme = { ...(content.theme ?? {}), direction };

  if (!isTree(content)) return { ...content, schema_version: 2, theme };

  // `manual` 不动：它是坐标的准入门，见上面的分工说明。
  if (content.layout === 'manual') return { ...content, schema_version: 2, theme };

  const current = content.layout;
  const horizontal = current === undefined || current === 'tree' || current === 'vertical';
  const layout: LayoutKind = direction === 'down' ? 'vertical' : horizontal ? 'tree' : current;

  return { ...content, schema_version: 2, layout, theme };
}
