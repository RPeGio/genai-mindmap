import { describe, expect, it } from 'vitest';

import type { MindEdge, MindNode } from '../src/api/types';
import { layoutFlow } from '../src/canvas/layout/flow';
import { NODE_SIZE } from '../src/canvas/layout/tidy';

/**
 * 流程图分层单测。
 *
 * 形状取自生成侧的真实产物（`backend/app/agent/tools.py::FLOW_PLAN_PROMPT`）：
 * 一级分支是**阶段**、按执行先后排列，`edges` 只连 root 与一级分支。所以
 * "退回上一步"在数据里是**兄弟之间**的边，而不是指回祖先——这一点决定了分层
 * 该怎么算，也正是下面几条用例要钉住的东西。
 */

const stage = (id: string, label: string): MindNode => ({ id, label, children: [] });

/** 三个阶段 + 条件分支 + 驳回（与后端提示词里的示例同构）。 */
function flowTree(): { root: MindNode; edges: MindEdge[] } {
  return {
    root: {
      id: 'root',
      label: '报销',
      children: [stage('a', '提交申请'), stage('b', '形式审查'), stage('c', '付款')],
    },
    edges: [
      { id: 'e0', source: 'root', target: 'a', kind: 'flow' },
      { id: 'e1', source: 'b', target: 'c', label: '是', kind: 'branch' },
      { id: 'e2', source: 'b', target: 'a', label: '驳回', kind: 'loop' },
    ],
  };
}

function layersOf(result: ReturnType<typeof layoutFlow>) {
  return Object.fromEntries(result.layers);
}

describe('阶段分层', () => {
  it('根在第 0 层，阶段依次在它下面；层号从 0 起且连续', () => {
    const { root, edges } = flowTree();
    const result = layoutFlow(root, edges);
    const layers = layersOf(result);
    expect(layers.root).toBe(0);
    expect(layers.a).toBe(1);
    // **期望改过一次**：这里原来断言 b 也在第 1 层（与 a 并排）。那条期望钉的正是
    // "所有阶段同层"这个缺陷——生成侧明确要求相邻阶段之间不画边（`FLOW_PLAN_PROMPT`：
    // 「相邻阶段的先后已经由 branches 的顺序表达，不要重复画」），而布局层当时没有
    // 任何东西表达"按顺序"，于是三个阶段横着铺开，读者只能按 x 猜先后。现在阶段链
    // 接手了这条语义，b 落在 a 之下。改的是**语义**，不是为了让用例变绿。
    expect(layers.b).toBe(2);

    const used = [...result.layers.values()].sort((x, y) => x - y);
    expect(used[0]).toBe(0);
    for (let i = 1; i < used.length; i += 1) expect(used[i]! - used[i - 1]!).toBeLessThanOrEqual(1);
  });

  it('条件分支把目标阶段压到下一层（这是"用边分层"与"树换方向"的差别）', () => {
    const { root, edges } = flowTree();
    const result = layoutFlow(root, edges);
    const layers = layersOf(result);
    // b → c（是）要求 c 至少比 b 低一层；树布局里 c 会和 a、b 挤在同一列。
    // 加了阶段链之后这条断言仍然成立，但不再是它一个人在说事：`minlen` 取的是
    // **源阶段的子树层数**，所以 c 不只要比 b 低，还要比 b 的步骤低。
    expect(layers.c).toBe((layers.b ?? 0) + 1);
    expect(result.positions.get('c')!.y).toBeGreaterThan(result.positions.get('b')!.y);
  });

  it('驳回边不参与分层：它不会把"提交申请"拖到"形式审查"下面', () => {
    const { root, edges } = flowTree();
    const withLoop = layoutFlow(root, edges);
    const withoutLoop = layoutFlow(root, edges.filter(edge => edge.id !== 'e2'));
    // 去掉驳回边之后，每个节点的层号与位置都不变——说明它确实没被拿去分层。
    expect(layersOf(withLoop)).toEqual(layersOf(withoutLoop));
    for (const id of ['root', 'a', 'b', 'c']) {
      expect(withLoop.positions.get(id)).toEqual(withoutLoop.positions.get(id));
    }
  });

  it('每个父节点的层号都小于子节点（不会被贪心拆环反向）', () => {
    const { root, edges } = flowTree();
    const result = layoutFlow(root, edges);
    const walk = (node: MindNode) => {
      for (const child of node.children) {
        expect(result.layers.get(node.id)!).toBeLessThan(result.layers.get(child.id)!);
        expect(result.positions.get(node.id)!.y).toBeLessThan(result.positions.get(child.id)!.y);
        walk(child);
      }
    };
    walk(root);
  });

  it('二点互指（b⇄c）也不会反向父子边', () => {
    const root: MindNode = {
      id: 'root', label: '根',
      children: [
        { id: 'b', label: '乙', children: [stage('c', '丙')] },
      ],
    };
    // c → b 是回退（目标前序在前），b ⇄ c 之间就成环了；分层仍必须保持父子序。
    const result = layoutFlow(root, [{ id: 'back', source: 'c', target: 'b', kind: 'loop' }]);
    expect(result.layers.get('root')!).toBeLessThan(result.layers.get('b')!);
    expect(result.layers.get('b')!).toBeLessThan(result.layers.get('c')!);
    expect(result.backEdges.has('back')).toBe(true);
  });
});

describe('回退边的判定', () => {
  it('目标阶段在源之前 → 回退', () => {
    const { root, edges } = flowTree();
    const result = layoutFlow(root, edges);
    expect([...result.backEdges]).toEqual(['e2']);
  });

  it('前序在前的边一律算回退（含"指回祖先"）', () => {
    const root: MindNode = {
      id: 'root', label: '根',
      children: [{ id: 'a', label: '甲', children: [stage('a1', '甲一')] }, stage('b', '乙')],
    };
    const result = layoutFlow(root, [
      { id: 'up', source: 'a1', target: 'root', kind: 'loop' },
      { id: 'skip', source: 'b', target: 'a1', kind: 'loop' },
      { id: 'forward', source: 'a', target: 'b', kind: 'flow' },
    ]);
    expect(result.backEdges.has('up')).toBe(true);
    expect(result.backEdges.has('skip')).toBe(true);
    expect(result.backEdges.has('forward')).toBe(false);
  });

  it('落在同一层的边也算回退（画的时候要绕开主干）', () => {
    // 两个互不相干的阶段之间横着连一条：前序在前的当源，于是它是"正向"的；
    // 反向那条（b → a）才是回退。这里断言的是"层号相同也进 backEdges"这条并集规则。
    const root: MindNode = {
      id: 'r', label: '根',
      children: [stage('a', '甲'), stage('b', '乙'), stage('c', '丙')],
    };
    const result = layoutFlow(root, [{ id: 'x', source: 'b', target: 'a' }]);
    expect(result.backEdges.has('x')).toBe(true);
  });

  it('悬空边与自环不进图、也不算回退', () => {
    const { root, edges } = flowTree();
    const result = layoutFlow(root, [
      ...edges,
      { id: 'ghost', source: 'a', target: 'nope' },
      { id: 'self', source: 'a', target: 'a' },
    ]);
    expect(result.positions.size).toBe(4);
    expect(result.backEdges.has('ghost')).toBe(false);
    expect(result.backEdges.has('self')).toBe(false);
  });
});

describe('坐标与包围盒', () => {
  it('根落在原点（与树布局同一个约定），坐标是节点中心', () => {
    const { root, edges } = flowTree();
    const result = layoutFlow(root, edges);
    expect(result.positions.get('root')).toEqual({ x: 0, y: 0 });
  });

  it('包围盒包住所有节点框，且大于单个节点', () => {
    const { root, edges } = flowTree();
    const result = layoutFlow(root, edges);
    expect(result.bounds.width).toBeGreaterThan(NODE_SIZE.width);
    expect(result.bounds.height).toBeGreaterThan(NODE_SIZE.height);
    for (const point of result.positions.values()) {
      expect(point.x - NODE_SIZE.width / 2).toBeGreaterThanOrEqual(result.bounds.minX - 1e-9);
      expect(point.x + NODE_SIZE.width / 2).toBeLessThanOrEqual(result.bounds.maxX + 1e-9);
      expect(point.y - NODE_SIZE.height / 2).toBeGreaterThanOrEqual(result.bounds.minY - 1e-9);
      expect(point.y + NODE_SIZE.height / 2).toBeLessThanOrEqual(result.bounds.maxY + 1e-9);
    }
  });

  it('同层节点不横向重叠', () => {
    const { root, edges } = flowTree();
    const result = layoutFlow(root, edges);
    const byLayer = new Map<number, Array<{ id: string; x: number }>>();
    for (const [id, layer] of result.layers) {
      const list = byLayer.get(layer) ?? [];
      list.push({ id, x: result.positions.get(id)!.x });
      byLayer.set(layer, list);
    }
    for (const [layer, nodes] of byLayer) {
      nodes.sort((left, right) => left.x - right.x);
      for (let i = 1; i < nodes.length; i += 1) {
        const gap = nodes[i]!.x - nodes[i - 1]!.x;
        expect(gap, `第 ${layer} 层 ${nodes[i - 1]!.id}/${nodes[i]!.id}`)
          .toBeGreaterThanOrEqual(NODE_SIZE.width);
      }
    }
  });

  it('同一份输入两次结果完全一致（没有随机源）', () => {
    const { root, edges } = flowTree();
    const first = layoutFlow(root, edges);
    const second = layoutFlow(root, edges);
    expect([...first.positions]).toEqual([...second.positions]);
    expect([...first.backEdges]).toEqual([...second.backEdges]);
  });

  it('单个节点也能排：坐标在原点、包围盒等于节点尺寸', () => {
    const result = layoutFlow({ id: 'r', label: '唯一', children: [] }, []);
    expect(result.positions.get('r')).toEqual({ x: 0, y: 0 });
    expect(result.bounds.width).toBe(NODE_SIZE.width);
    expect(result.bounds.height).toBe(NODE_SIZE.height);
    expect(result.direction).toBe('down');
  });
});

/**
 * 阶段链：真数据的形态是"相邻阶段之间一条边都没有"。
 *
 * 为什么这组用例不写死坐标而是断言**关系**：用户报的是「实际上还是树状图的排列
 * 方式，分辨不清流程的走向」——他要的是"看得出先后"，不是某个具体像素。所以判据
 * 一律写成「阶段 i+1 比阶段 i 的所有后代都低」这种顺序关系，dagre 换排序策略或
 * `RANKSEP` 改值时它们仍然守得住。
 */
describe('阶段顺序（阶段链）', () => {
  const withSteps = (id: string, label: string, steps: string[], role?: MindNode['role']): MindNode => ({
    id,
    label,
    role,
    children: steps.map((text, index) => ({ id: `${id}_${index}`, label: text, children: [] })),
  });

  /** 五个阶段，每个 1–3 个步骤，零条 edges —— 生成侧最常见的产物。 */
  function fiveStages(): MindNode {
    return {
      id: 'root',
      label: '报销流程',
      children: [
        withSteps('s0', '提交申请', ['填写报销单', '上传发票'], 'start'),
        withSteps('s1', '形式审查', ['核对金额', '查制度']),
        withSteps('s2', '主管审批', ['主管签字', '确认预算']),
        withSteps('s3', '财务复核', ['核对科目']),
        withSteps('s4', '打款归档', ['生成凭证']),
      ],
    };
  }

  it('零条 edges 时阶段层号严格递增，且下一个阶段在该阶段全部步骤之下', () => {
    const tree = fiveStages();
    const result = layoutFlow(tree, []);
    const layerAt = (id: string) => result.layers.get(id)!;
    const branches = tree.children;

    for (let i = 1; i < branches.length; i += 1) {
      const prev = branches[i - 1]!;
      const next = branches[i]!;
      // ① 阶段之间是严格递增的先后（不是并排）
      expect(layerAt(next.id), `阶段 ${next.label} 相对 ${prev.label}`).toBeGreaterThan(layerAt(prev.id));
      // ② 而且排在**上一个阶段的每一个步骤**之下——`minlen: 1` 只保证①，②才是
      //    "这个阶段做完了才轮到下一个阶段"（否则下一个阶段会与上一步的步骤同层）
      const deepestStep = Math.max(...prev.children.map(step => layerAt(step.id)));
      expect(layerAt(next.id), `阶段 ${next.label} 与 ${prev.label} 的步骤`).toBeGreaterThan(deepestStep);
      // ③ y 方向同样成立（坐标是中心，画布 y 向下）
      expect(result.positions.get(next.id)!.y).toBeGreaterThan(result.positions.get(prev.id)!.y);
    }

    // 首尾之差 = 所有阶段连同步骤占掉的层数，说明它真的一路往下排
    expect(layerAt('s4')).toBeGreaterThanOrEqual(7);
  });

  it('分叉出来的几个阶段并列同层，不被阶段链串成串行', () => {
    // 真数据的第二种形态：s1 判定后分出三支，三支汇合到 s5。
    const tree: MindNode = {
      id: 'root',
      label: '报销流程',
      children: [
        withSteps('s0', '提交申请', ['填写报销单'], 'start'),
        withSteps('s1', '形式审查', ['核对金额']),
        withSteps('s2', '主管审批', ['主管签字']),
        withSteps('s3', '财务复核', ['核对科目']),
        withSteps('s4', '法务会签', ['合同比对']),
        withSteps('s5', '打款归档', ['生成凭证']),
      ],
    };
    const result = layoutFlow(tree, [
      { id: 'f1', source: 's1', target: 's2', label: '是', kind: 'branch' },
      { id: 'f2', source: 's1', target: 's3', label: '否', kind: 'branch' },
      { id: 'f3', source: 's1', target: 's4', label: '否', kind: 'branch' },
      { id: 'j1', source: 's2', target: 's5', kind: 'flow' },
      { id: 'j2', source: 's3', target: 's5', kind: 'flow' },
      { id: 'j3', source: 's4', target: 's5', kind: 'flow' },
    ]);
    const at = (id: string) => result.layers.get(id)!;

    // 三支并列：同层 → 读成"三选一"，而不是"依次经过"
    expect(at('s2')).toBe(at('s3'));
    expect(at('s2')).toBe(at('s4'));
    // 都排在 s1 的步骤之下（否则会与 s1 的步骤同层，看起来像步骤的兄弟）
    const s1Steps = Math.max(...tree.children[1]!.children.map(step => at(step.id)));
    expect(at('s2')).toBeGreaterThan(s1Steps);
    // 汇合点在三个分支的步骤之下
    const branchSteps = ['s2', 's3', 's4'].map(id => at(`${id}_0`));
    expect(at('s5')).toBeGreaterThan(Math.max(...branchSteps));
  });

  it('阶段链不进 backEdges：它不会被画成绕左侧的虚线', () => {
    const result = layoutFlow(fiveStages(), []);
    expect(result.backEdges.size).toBe(0);
    for (const id of result.backEdges) expect(id.startsWith('chain:')).toBe(false);
  });
});

describe('判定节点', () => {
  it('两个出口的节点，两条子链各占一层（布局上已经是分叉）', () => {
    const root: MindNode = {
      id: 'r', label: '根',
      children: [
        {
          id: 'decide', label: '审不审',
          children: [stage('yes', '通过'), stage('no', '退回')],
        },
      ],
    };
    const result = layoutFlow(root, [
      { id: 'y', source: 'decide', target: 'yes', label: '是', kind: 'branch' },
      { id: 'n', source: 'decide', target: 'no', label: '否', kind: 'branch' },
    ]);
    expect(result.layers.get('yes')).toBe(result.layers.get('no'));
    expect(result.positions.get('yes')!.y).toBe(result.positions.get('no')!.y);
    expect(result.positions.get('yes')!.x).not.toBe(result.positions.get('no')!.x);
    // "是/否"这两条边与父子边同向，不算回退
    expect(result.backEdges.size).toBe(0);
  });
});
