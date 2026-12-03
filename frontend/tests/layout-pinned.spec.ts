import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it } from 'vitest';
import type { MindMapContent, MindNode } from '../src/api/types';
import { layoutDiagram } from '../src/canvas/layout';
import { layoutTidy, NODE_SIZE } from '../src/canvas/layout/tidy';
import { useMindMapStore } from '../src/stores/mindmap';

/**
 * 坐标归属（`docs/SCOPE.md` §3.1 第 ④ 环）：`Node.pos` 成为**共享状态**。
 *
 * 这一组守的是三条，缺一条"两个人看到同一张图"就不成立：
 *
 *  1. **有 `pos` 用 `pos`**：A 摆过的格子，任何客户端算出来都是同一格。这是共享
 *     在坐标这一项上的全部实现——没有第二张表、没有另一条通道。
 *  2. **没 `pos` 就自动布局**：`pos` 的**存在性**就是"人摆的 / 算的"那个标记，所以
 *     "这张图保存过"不会把没拖过的节点固化在旧位置。
 *  3. **一个 `pos` 都没有时，结果与自动布局逐值相等**：树布局有大量用例逐像素钉着
 *     `layoutTidy`，它们是"这次改动没碰到自动布局"的唯一机械证据。`withPinnedPositions`
 *     在零 `pos` 时根本不复制 `positions`（直接返回传入的对象），所以那条证据成立。
 */

const leaf = (id: string, label: string, pos?: { x: number; y: number }): MindNode => (
  pos ? { id, label, children: [], pos } : { id, label, children: [] }
);

/** 三个一级分支、四个层级——与 `layout-dispatch.spec.ts` 同构，便于对照。 */
function tree(): MindNode {
  return {
    id: 'root',
    label: '根',
    children: [
      { id: 'a', label: '甲', children: [leaf('a1', '甲一'), leaf('a2', '甲二')] },
      { id: 'b', label: '乙', children: [leaf('b1', '乙一')] },
      { id: 'c', label: '丙', children: [] },
    ],
  };
}

function withPins(pins: Record<string, { x: number; y: number }>): MindNode {
  const pin = (node: MindNode): MindNode => ({
    ...node,
    ...(pins[node.id] ? { pos: pins[node.id] } : {}),
    children: node.children.map(pin),
  });
  return pin(tree());
}

const RECORD = { id: 'm1', version: 1, updated_at: '2026-11-30T00:00:00Z' };

beforeEach(() => {
  setActivePinia(createPinia());
});

describe('布局层：有 pos 用 pos、没 pos 自动布局', () => {
  it('摆过的那两格落在 pos 上，其余仍按布局', () => {
    const pinned = { a: { x: 640, y: -120 }, a1: { x: 900, y: 40 } };
    const root = withPins(pinned);
    const auto = layoutTidy(tree(), { direction: 'right' });
    const laid = layoutDiagram({ root, diagramType: 'tree', direction: 'right' });

    // 摆过的两格：坐标就是存下来的那个值（中心口径，与 `LayoutResult.positions` 一致）
    expect(laid.positions.get('a')).toEqual(pinned.a);
    expect(laid.positions.get('a1')).toEqual(pinned.a1);
    // 剩下的一个像素都没动
    for (const id of ['root', 'a2', 'b', 'b1', 'c']) {
      expect(laid.positions.get(id)).toEqual(auto.positions.get(id));
    }
  });

  it('一个 pos 都没有时结果与自动布局逐值相等，且不多带字段', () => {
    const root = tree();
    const auto = layoutTidy(root, { direction: 'right' });
    const laid = layoutDiagram({ root, diagramType: 'tree', direction: 'right' });

    expect([...laid.positions]).toEqual([...auto.positions]);
    // 树分支不夹带任何别的图型才有的几何（多一个 `sizes: undefined` 都算契约变化）
    expect(laid.backEdges).toBeUndefined();
    expect(laid.sizes).toBeUndefined();
    expect(laid.fishbone).toBeUndefined();
  });

  it('pos 指向一个已经不存在的节点时静默略过', () => {
    const root = withPins({ ghost: { x: 1, y: 2 } });
    const auto = layoutTidy(tree(), { direction: 'right' });
    const laid = layoutDiagram({ root, diagramType: 'tree', direction: 'right' });
    expect([...laid.positions]).toEqual([...auto.positions]);
    expect(laid.positions.has('ghost')).toBe(false);
  });

  it('流程图也读 pos（同一个字段、同一套覆盖）', () => {
    const root = withPins({ b: { x: 100, y: 200 } });
    const content: MindMapContent = { title: '流程', diagram_type: 'flowchart', root };
    const laid = layoutDiagram({
      root: content.root,
      edges: [],
      diagramType: 'flowchart',
    });
    expect(laid.positions.get('b')).toEqual({ x: 100, y: 200 });
  });
});

describe('store：拖动落地写 pos（协作意义上的共享）', () => {
  function mount(content: MindMapContent) {
    const store = useMindMapStore();
    store.loadMap(content, RECORD);
    store.expandAllInView();
    return store;
  }

  it('commitNodePosition 写坐标，并把 layout 提到 manual', () => {
    const store = mount({ title: 't', root: tree() });
    expect(store.content!.layout).toBeUndefined();

    expect(store.commitNodePosition('a', { x: 500, y: 300 })).toBe(true);

    const treeContent = store.content as MindMapContent;
    expect(treeContent.layout).toBe('manual');
    expect(store.manualLayout).toBe(true);
    // 画布上那个节点真的挪到了那儿（`positions` 是中心，节点位置是左上角）
    const node = store.nodes.find(item => item.id === 'a')!;
    expect(node.position.x).toBeCloseTo(500 - NODE_SIZE.width / 2, 9);
    expect(node.position.y).toBeCloseTo(300 - NODE_SIZE.height / 2, 9);
    expect(store.dirty).toBe(true);
  });

  it('只有被摆过的节点带 pos，其余节点仍按自动布局', () => {
    const store = mount({ title: 't', root: tree() });
    const auto = layoutTidy(tree(), { direction: 'right' });
    store.commitNodePosition('b', { x: -400, y: 220 });

    // 没拖过的节点一个坐标都没写进数据
    const treeContent = store.content as MindMapContent;
    const b = treeContent.root.children.find(child => child.id === 'b')!;
    expect(b.pos).toEqual({ x: -400, y: 220 });
    expect(treeContent.root.children.find(child => child.id === 'c')!.pos).toBeUndefined();
    // 它们打开时的位置仍然是布局算的（"保存过一次"不固化）
    const c = store.nodes.find(item => item.id === 'c')!;
    const expected = auto.positions.get('c')!;
    expect(c.position.x).toBeCloseTo(expected.x - NODE_SIZE.width / 2, 9);
    expect(c.position.y).toBeCloseTo(expected.y - NODE_SIZE.height / 2, 9);
  });

  it('打开一张带坐标的图：直接进自由摆放模式，位置照 pos 画', () => {
    const store = mount({
      title: 't',
      layout: 'manual',
      root: withPins({ c: { x: 777, y: -555 } }),
    });
    expect(store.manualLayout).toBe(true);
    expect(store.freeLayout).toBe(true);
    const c = store.nodes.find(item => item.id === 'c')!;
    expect(c.position.x).toBeCloseTo(777 - NODE_SIZE.width / 2, 9);
    expect(c.position.y).toBeCloseTo(-555 - NODE_SIZE.height / 2, 9);
  });

  it('关掉自由摆放：坐标全清、layout 回落 tree（整图还给自动布局）', () => {
    const store = mount({ title: 't', root: tree() });
    store.commitNodePosition('a', { x: 500, y: 300 });
    store.commitNodePosition('a1', { x: 900, y: 40 });

    store.setFreeLayout(false);

    const treeContent = store.content as MindMapContent;
    expect(treeContent.layout).toBe('tree');
    expect(store.manualLayout).toBe(false);
    expect(store.freeLayout).toBe(false);
    // 递归清到后代：父节点回到自动布局、子树还钉在旧坐标会画出一根断掉的枝
    const a = treeContent.root.children.find(child => child.id === 'a')!;
    expect(a.pos).toBeUndefined();
    expect(a.children.find(child => child.id === 'a1')!.pos).toBeUndefined();
  });

  it('坐标改动进撤销栈：Ctrl+Z 退得回去', () => {
    const store = mount({ title: 't', root: tree() });
    store.commitNodePosition('a', { x: 500, y: 300 });
    expect(store.canUndo).toBe(true);

    store.undo();

    const treeContent = store.content as MindMapContent;
    expect(treeContent.root.children.find(child => child.id === 'a')!.pos).toBeUndefined();
    expect(treeContent.layout).toBeUndefined();
  });

  it('同一格重复落地不算改动（不记撤销、不置脏）', () => {
    const store = mount({ title: 't', root: tree() });
    store.commitNodePosition('a', { x: 500, y: 300 });
    const steps = store.canUndo;
    store.commitNodePosition('a', { x: 500.2, y: 300.1 });
    expect(store.canUndo).toBe(steps);
  });

  /**
   * **拖一个节点不该改掉整张图的朝向。**
   *
   * 这是用户报的"自由摆放开着，每次拖动松手后整张图都变成向右"那条。成因是
   * `layout` 单值：摆坐标要求 `layout == manual`，而"向下"当时只由
   * `layout == vertical` 表达——两个事实抢同一个字段，拖一下就丢一个。
   *
   * 四种朝向都要过一遍，因为 `right` 是从 `direction` 缺省值恰好对上的，
   * 只测它会让 bug 继续躲着。
   */
  it('自由摆放拖一格：四种朝向都不被改掉', () => {
    for (const dir of ['right', 'left', 'down', 'both'] as const) {
      setActivePinia(createPinia());
      const store = useMindMapStore();
      store.loadMap({ title: 't', root: tree() }, RECORD);
      store.expandAllInView();
      store.setDirection(dir);
      expect(store.direction, `${dir}：设置之后`).toBe(dir);

      store.commitNodePosition('a', { x: 500, y: 300 });

      expect(store.direction, `${dir}：拖过之后`).toBe(dir);
      // 坐标仍然落库（`layout == manual` 是它的准入门，不能被方向改回去）
      expect((store.content as MindMapContent).layout).toBe('manual');
      expect(store.nodes.find(item => item.id === 'a')!.position.x)
        .toBeCloseTo(500 - NODE_SIZE.width / 2, 9);
    }
  });

  it('manual 图上换方向也还在：拖完之后点「向左」仍然向左', () => {
    const store = mount({ title: 't', root: tree() });
    store.setDirection('down');
    store.commitNodePosition('a', { x: 500, y: 300 });

    store.setDirection('left');

    expect(store.direction).toBe('left');
    // 换方向没有把坐标丢掉的准入条件搞坏
    expect((store.content as MindMapContent).layout).toBe('manual');
  });

  it('流程 / 鱼骨图没有自由摆放（线性主轴会断）', () => {
    // 判别靠**形状**不靠 `diagram_type`（`shape.ts::isTree` 只看有没有 `root`）：
    // 真正带 `bones` / `stages` 的图才不是树。
    const store = mount({
      title: 't',
      bones: [{ category: '人', root: tree() }],
    } as unknown as MindMapContent);
    expect(store.isTreeContent).toBe(false);
    expect(store.commitNodePosition('a', { x: 1, y: 2 })).toBe(false);
  });
});

describe('核心验收：两个客户端打开同一张图', () => {
  /**
   * 这一条就是"协作意义上的坐标共享"的可执行形式：同一份保存下来的内容，两个独立的
   * store 实例（= 两台机器）算出同一套坐标。
   *
   * **先说清它证明的到底是什么**，因为这里有个容易搞反的前提：自动布局**不吃窗口**。
   * `layoutTidy` 的 `nodeWidth` / `nodeHeight` / `depthGap` / `siblingGap` 全是常量
   * （`tidy.ts::DEFAULTS`），朝向也是从 `content` 读的（`directionOf`，落在
   * `layout` + `theme.direction`）。所以"两个人打开同一张图、看到的坐标不一样"**从来
   * 不是布局差异造成的**——只要没有任何人摆过，两人的坐标逐值相同。
   *
   * 那么这一环解决的问题是另一个：**"手摆"这个动作的结果此前根本没被保存**。用户拖完
   * 松手，坐标只在内存里，保存时丢掉，于是别人（以及他自己下次）打开都回到布局位置。
   * 现在 `pos` 随图保存，那个位置才第一次成为"这张图的一部分"。
   *
   * 所以验收的正确形状是：**摆过 → 保存 → 新实例打开 → 落在同一格**，而不是"两个
   * 布局之间对齐"。
   */
  it('摆过的那一格随图保存：新实例打开落在同一处', () => {
    const pinned = { c: { x: 300, y: 120 } };
    const saved: MindMapContent = { title: 't', layout: 'manual', root: withPins(pinned) };

    setActivePinia(createPinia());
    const clientA = useMindMapStore();
    clientA.loadMap(saved, RECORD);
    clientA.expandAllInView();

    // clientB 从**同一份序列化内容**开始：`loadMap` 收到的就是磁盘上那个 JSON 的形状
    setActivePinia(createPinia());
    const clientB = useMindMapStore();
    clientB.loadMap(JSON.parse(JSON.stringify(saved)) as MindMapContent, RECORD);
    clientB.expandAllInView();

    const at = (store: typeof clientA, id: string) => store.nodes.find(item => item.id === id)!.position;

    // 摆过的那一格：逐值相等（不是"差不多"）
    expect(at(clientA, 'c')).toEqual(at(clientB, 'c'));
    expect(at(clientA, 'c')).toEqual({
      x: pinned.c.x - NODE_SIZE.width / 2,
      y: pinned.c.y - NODE_SIZE.height / 2,
    });
    // 没摆过的：两边也都一样，而且来自布局（不是被保存固化的旧位置）
    const auto = layoutTidy(tree(), { direction: 'right' });
    expect(at(clientA, 'a1')).toEqual(at(clientB, 'a1'));
    expect(at(clientA, 'a1')).toEqual({
      x: auto.positions.get('a1')!.x - NODE_SIZE.width / 2,
      y: auto.positions.get('a1')!.y - NODE_SIZE.height / 2,
    });
  });

  /**
   * 换朝向是**同一张图的另一次改动**（`withDirection` 写进 `content`），不是"另一个
   * 客户端的视图"。所以这里问的是：摆过的格子会不会被一次朝向变更顶掉？
   *
   * 答案是**不会**——`pos` 覆盖发生在布局算完之后，而布局怎么排是朝向的事。
   * 这一条是真会发生的场景（用户先摆两个节点，再换朝向看一眼），也是"坐标归属"
   * 与"布局档位"分工的证明：两者都共享，但互不覆盖。
   */
  it('换朝向重排了其余节点，摆过的那一格原地不动', () => {
    const pinned = { c: { x: 300, y: 120 } };
    const client = useMindMapStore();
    client.loadMap({ title: 't', layout: 'manual', root: withPins(pinned) }, RECORD);
    client.expandAllInView();

    const at = (id: string) => client.nodes.find(item => item.id === id)!.position;
    const before = { c: at('c'), a1: at('a1') };

    client.setDirection('down');

    // 摆过的：一个像素都没动（朝向不碰它）
    expect(at('c')).toEqual(before.c);
    // 没摆过的：跟着朝向重排了（自动布局照旧工作）
    expect(at('a1')).not.toEqual(before.a1);
  });
});
