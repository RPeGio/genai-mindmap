import { mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { beforeAll, describe, expect, it } from 'vitest';

import type { MindMapContent } from '../src/api/types';
import MindMapCanvas from '../src/canvas/MindMapCanvas.vue';
import { removeRelation } from '../src/mindmap/edits';
import { useMindMapStore } from '../src/stores/mindmap';

/**
 * 跨节点关系线（`ContentBase.relations`）**不再画在画布上**。
 *
 * 2026-12 用户裁定去掉那些带「依据」的虚线。这一组用例从"真的画出来了"翻成
 * "真的不画了"，但**不是**把原来的断言删掉——它守的是四件必须同时成立的事：
 *
 *  1. store 不再把 relations 变成边（`type: 'mindRelation'` / `relation:` 前缀都不该出现）。
 *     生成侧也已经不再产出 relations，但**存量树里还有**，所以这一条必须由渲染层保证；
 *  2. **真挂载** `@vue-flow/core` 之后没有 `<g class="vue-flow__edge-mindRelation">`；
 *  3. 侧栏的数据通道**仍然在**（`contentRelations` / `selectedRelations`）：存量图里的
 *     关系要能列出来、能删掉，否则它们变成"看不见也删不掉、只在保存时 422"的残留；
 *  4. 引用角标（`source_refs`）走的是另一条路径，与这里的退场没有关系——它在
 *     `tests/source-context-drawer.spec.ts` 与 `canvas-edges.spec.ts` 里各自钉着。
 *
 * jsdom 缺的两个浏览器 API（`ResizeObserver` / `DOMMatrixReadOnly`）与
 * `canvas-edges.spec.ts` 同一套补法：Vue Flow 量节点要前一个，读缩放要后一个。
 */
beforeAll(() => {
  const scope = globalThis as unknown as Record<string, unknown>;
  scope.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  (window as any).DOMMatrixReadOnly = class {
    m22 = 1;
  };
});

function mountCanvas(): VueWrapper {
  const pinia = createPinia();
  setActivePinia(pinia);
  return mount(MindMapCanvas, { global: { plugins: [pinia] } });
}

/** 等 Vue Flow 把节点与边挂完（它自己有一轮测量，nextTick 一次不够）。 */
async function settle(wrapper: VueWrapper) {
  for (let i = 0; i < 4; i += 1) {
    await wrapper.vm.$nextTick();
    await new Promise(resolve => setTimeout(resolve, 0));
  }
}

function treeWithRelations(): MindMapContent {
  return {
    title: '系统架构',
    root: {
      id: 'r',
      label: '系统架构',
      children: [
        { id: 'b1', label: '数据结构', children: [{ id: 'b1a', label: '树结构', children: [] }] },
        { id: 'b2', label: '生成链路', children: [{ id: 'b2a', label: '工具循环', children: [] }] },
        { id: 'b3', label: '检索', children: [{ id: 'b3a', label: '混合检索', children: [] }] },
      ],
    },
    relations: [
      {
        id: 'rel_1', source: 'b1a', target: 'b2a', kind: 'depends_on',
        why: '工具循环按树结构落 op', provenance: 'ai',
      },
      {
        id: 'rel_2', source: 'b2a', target: 'b3a', kind: 'causes',
        why: '检索质量决定生成内容', provenance: 'ai',
      },
    ],
  };
}

/**
 * 装载带关系线的示例树并**全展开**。
 *
 * 全展开不是为了画线（已经不画了），而是为了让"不画"这件事在一个**端点都可见**的
 * 状态下成立：端点被收起时本来就不该画，那种"没画"说明不了任何事。
 */
function loadRelations(store: ReturnType<typeof useMindMapStore>): void {
  store.preview(treeWithRelations(), 'right');
  store.expandAllInView();
}

describe('关系线不再画到画布上', () => {
  it('store 不再把 relations 转成边，一条 mindRelation 都没有', () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useMindMapStore();
    loadRelations(store);

    expect(store.edges.filter(edge => edge.type === 'mindRelation')).toHaveLength(0);
    expect(store.edges.filter(edge => edge.id.startsWith('relation:'))).toHaveLength(0);
    // 树本身的边一条不少：撤掉的只是关系线这条通道。
    expect(store.edges.length).toBeGreaterThan(0);
  });

  it('挂载之后 DOM 里没有 edge-mindRelation 这一组', async () => {
    const wrapper = mountCanvas();
    loadRelations(useMindMapStore());
    await settle(wrapper);

    expect(wrapper.findAll('g.vue-flow__edge-mindRelation')).toHaveLength(0);
    // 父子线照旧画：撤掉关系线不该把正常连线一起带走。
    expect(wrapper.findAll('g.vue-flow__edge').length).toBeGreaterThan(0);
  });

  it('侧栏的数据通道还在：存量关系列得出来', () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useMindMapStore();
    loadRelations(store);
    store.select('b2a');

    expect(store.contentRelations).toHaveLength(2);
    expect(store.selectedRelations.map(item => item.id).sort())
      .toEqual(['rel_1', 'rel_2']);
  });

  it('没有关系的节点是一个空列表，而不是"全部"', () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useMindMapStore();
    loadRelations(store);
    store.select('b1');

    expect(store.selectedRelations).toEqual([]);
  });

  it('删掉一条关系之后，列表少一条，画布仍然没有线', async () => {
    const wrapper = mountCanvas();
    const store = useMindMapStore();
    loadRelations(store);
    await settle(wrapper);

    expect(store.deleteRelation('rel_1')).toBe(true);
    await settle(wrapper);

    expect(store.contentRelations.map(item => item.id)).toEqual(['rel_2']);
    expect(wrapper.findAll('g.vue-flow__edge-mindRelation')).toHaveLength(0);
    // 未知 id 不该改任何东西。
    expect(store.deleteRelation('rel_nope')).toBe(false);
  });

  it('edits.removeRelation 只动 relations，树一个字节不变', () => {
    const content = treeWithRelations();
    const next = removeRelation(content, 'rel_1') as MindMapContent;

    expect(next.relations).toHaveLength(1);
    expect(next.root).toBe(content.root);
    expect(next.title).toBe(content.title);
    // 不存在的 id 返回**同一个对象**：撤销栈与 diff 靠「没变的还是同一个引用」省事。
    expect(removeRelation(next, 'rel_1')).toBe(next);
  });
});
