import { describe, expect, it } from 'vitest';

import type { MindNode } from '../src/api/types';
import { layoutFishbone } from '../src/canvas/layout/fishbone';
import { NODE_SIZE } from '../src/canvas/layout/tidy';

/**
 * 鱼骨图的**重叠棘轮**：任意形态的树塞进六骨结构，节点框一律不许相交。
 *
 * ## 为什么是随机形态，不是写死几组
 *
 * 这条 bug 的形状是"条件成立才撞"：改动前 `layoutDeeper()` 把第五层及更深在祖先左侧
 * 另排一列（列宽 204），而同侧相邻两根骨的锚点只隔 264、大骨自己的乐道已经占掉 196
 * ——于是深层列必然压进**内侧邻骨**的内容乐道。这个失败依赖三件事同时成立：树深到第
 * 五层、那根骨上有深层、邻骨在那个高度上恰好有框。写死三组必然漏掉其中一种组合。
 *
 * 实测口径（2026-12-05，改 `collectDeep` 之前）：确定性随机 500 组里 **491 组重叠**，
 * 最严重一棵 34 对框相交；把随机树限制在"最多四层"（虚拟根 / 类别 / 原因 / 子原因）时
 * **0 组**。线上真实生成的一张鱼骨图（6 类 × 2 原因 × 2 子原因，61 框）也是 0 组——
 * 所以这条只在模型吐出第五层时触发，正是"有时候生成会互相覆盖"的来源。
 *
 * ## 断言为什么比对"坐标相等"更有意义
 *
 * 坐标是实现的副产品，改一次间距就会整片变；重叠是**产品性质**——"两个框压在画布同
 * 一处、用户读不出哪个是哪个"。所以这里钉性质（面积交 > 0 即为零容忍），不钉数字。
 * 四层以内的**逐像素**不变由 `fishbone.spec.ts` 那批坐标断言守着，两者分工不重叠。
 */

const W = NODE_SIZE.width;
const H = NODE_SIZE.height;

/** 确定性伪随机（mulberry32）：同一 seed 每次跑出同一棵树，失败可复现。 */
function rng(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/**
 * 类别名池：前六个是固定槽位表里的那六个（`fishboneSlotOf` 认得出），后面是生成侧
 * 自由类别（`MINDMAP_FISHBONE_FREE_CATEGORIES`）真会吐出来的话题词（认不出 → 走
 * pending 顺序补槽）。两种分配路径都要覆盖到。
 */
const CATEGORY_POOL = ['人', '机', '料', '法', '环', '测', '剧本', '排练', '场地', '人员', '预算', '审批', '艺术标准', '观演关系'];

function randomTree(seed: number, maxExtraLayers: number): MindNode {
  const rand = rng(seed);
  const pick = (n: number) => Math.floor(rand() * n);

  /**
   * 一条"子原因以下"的链，每层 1–2 个、可到 `layers` 层为止。
   *
   * 单独写成递归而不是嵌套三层 `Array.from`：`maxExtraLayers=2` 时它会造出**第六层**
   * （深层的父本身也是深层），而那是"深层项共享同一套 cursor"这条改法唯一容易漏的
   * 形态——只测到第五层的话，父子两层深层都各排各的也能通过。
   */
  const chain = (prefix: string, layers: number): MindNode[] => {
    if (layers <= 0) return [];
    return Array.from({ length: 1 + pick(2) }, (_, i) => ({
      id: `${prefix}-${i}`,
      label: `d${prefix}${i}`,
      children: chain(`${prefix}-${i}`, layers - 1),
    }));
  };

  const catCount = 4 + pick(7); // 4..10 根骨（超过六槽的分配路径也要走到）
  const cats = Array.from({ length: catCount }, (_, i) => {
    const causeCount = pick(9); // 0..8 条原因（0 与 >6 都要覆盖）
    const causes = Array.from({ length: causeCount }, (_, j) => {
      const subCount = pick(4); // 0..3 条子原因
      const subs = Array.from({ length: subCount }, (_, k) => {
        const extra = maxExtraLayers > 0 && rand() < 0.35 ? 1 + pick(maxExtraLayers) : 0;
        return { id: `n${i}-${j}-${k}`, label: `s${i}${j}${k}`, children: chain(`n${i}-${j}-${k}`, extra) };
      });
      return { id: `n${i}-${j}`, label: `c${i}${j}`, children: subs };
    });
    return { id: `n${i}`, label: CATEGORY_POOL[i % CATEGORY_POOL.length]!, children: causes };
  });
  return { id: 'root', label: '为什么延期', children: cats };
}

function idsOf(root: MindNode): string[] {
  const out: string[] = [];
  (function walk(n: MindNode) {
    out.push(n.id);
    n.children.forEach(walk);
  })(root);
  return out;
}

/** 两两相交的框（中心距 < 框宽/框高 即相交），按重叠面积从大到小。 */
function overlappingPairs(root: MindNode): string[] {
  const layout = layoutFishbone(root);
  const rects = [...layout.positions.entries()].map(([id, p]) => ({ id, cx: p.x, cy: p.y }));
  const bad: Array<{ text: string; area: number }> = [];
  for (let i = 0; i < rects.length; i += 1) {
    for (let j = i + 1; j < rects.length; j += 1) {
      const a = rects[i]!;
      const b = rects[j]!;
      const ow = W - Math.abs(a.cx - b.cx);
      const oh = H - Math.abs(a.cy - b.cy);
      if (ow > 0 && oh > 0) {
        bad.push({
          text: `${a.id} ✕ ${b.id}（dx=${Math.round(Math.abs(a.cx - b.cx))} dy=${Math.round(Math.abs(a.cy - b.cy))} 面积=${Math.round(ow * oh)}）`,
          area: ow * oh,
        });
      }
    }
  }
  return bad.sort((x, y) => y.area - x.area).slice(0, 6).map(item => item.text);
}

const SEEDS = 500;

describe('鱼骨布局：任意形态都不重叠', () => {
  it(`${SEEDS} 组随机形态（含第五、六层）一对都不许相交`, () => {
    const failures: string[] = [];
    for (let seed = 1; seed <= SEEDS; seed += 1) {
      const tree = randomTree(seed, 2);
      const bad = overlappingPairs(tree);
      if (bad.length > 0) failures.push(`seed=${seed}：\n    ${bad.join('\n    ')}`);
      if (failures.length >= 3) break; // 三条足够定位，不必刷屏
    }
    expect(failures.join('\n')).toBe('');
  });

  it(`${SEEDS} 组随机形态（最多四层）也不许相交`, () => {
    const failures: string[] = [];
    for (let seed = 1; seed <= SEEDS; seed += 1) {
      const tree = randomTree(seed, 0);
      const bad = overlappingPairs(tree);
      if (bad.length > 0) failures.push(`seed=${seed}：\n    ${bad.join('\n    ')}`);
      if (failures.length >= 3) break;
    }
    expect(failures.join('\n')).toBe('');
  });

  it('每个节点都拿到坐标（深层不许丢）', () => {
    for (let seed = 1; seed <= SEEDS; seed += 1) {
      const tree = randomTree(seed, 2);
      const layout = layoutFishbone(tree);
      const missing = idsOf(tree).filter(id => !layout.positions.has(id));
      expect({ seed, missing }).toEqual({ seed, missing: [] });
    }
  });
});
