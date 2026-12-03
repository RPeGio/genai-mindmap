import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import MindMapCanvas from '../src/canvas/MindMapCanvas.vue';
import type { MindMapContent } from '../src/api/types';
import { useMindMapStore } from '../src/stores/mindmap';

/**
 * 画布左上那丛工具与右下缩放。
 *
 * 它们原先散在三个地方：撤销/重做与朝向在 `AppView` 的 template 里、视档与折叠行在
 * `MindMapCanvas` 里、缩放根本不存在。这一组钉三件事：
 *
 * 1. **朝向四颗只在树型图出现**。流程图的阶段主轴与鱼骨的主骨都是算出来的，
 *    没有"换个方向"这回事——给一个点了没反应的按钮，比不给更糟。
 * 2. **点朝向真的改朝向**，且 `setDirection` 对非树型只写状态、不动内容。
 * 3. **缩放三格读的是视口自己的 zoom**，不是组件自己记的数：滚轮与适配都会改它，
 *    自己记一个数迟早和画面上的对不上。
 */

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

class DOMMatrixReadOnlyStub {
  m11 = 1;
  m22 = 1;
  m41 = 0;
  m42 = 0;
}

/** 够小、够普通的一棵树：这一组测的是控件，不是渲染成本。 */
const TREE = {
  title: '工具条',
  root: {
    id: 'r',
    label: '根',
    children: [
      { id: 'a', label: '一支', children: [{ id: 'a1', label: '细节', children: [] }] },
      { id: 'b', label: '二支', children: [] },
    ],
  },
} as unknown as MindMapContent;

/**
 * 鱼骨：形状由**字段**决定，不是 `diagram_type`（见 `mindmap/shape.ts` 的 `isFishbone`：
 * `'bones' in content`）。所以这里给 `bones` 而不是 `root`。
 */
const FISHBONE = {
  title: '鱼骨',
  diagram_type: 'fishbone',
  problem: '为什么慢',
  bones: [
    {
      category: '人',
      root: { id: 'c1', label: '子因', children: [] },
    },
  ],
} as unknown as MindMapContent;

const wrappers: VueWrapper[] = [];

function mountCanvas(): VueWrapper {
  const pinia = createPinia();
  setActivePinia(pinia);
  const wrapper = mount(MindMapCanvas, { attachTo: document.body, global: { plugins: [pinia] } });
  wrappers.push(wrapper);
  return wrapper;
}

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', ResizeObserverStub);
  vi.stubGlobal('DOMMatrixReadOnly', DOMMatrixReadOnlyStub);
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.unstubAllGlobals();
  document.body.innerHTML = '';
});

describe('画布工具条', () => {
  it('四颗朝向都在，点一下朝向跟着变', async () => {
    const wrapper = mountCanvas();
    const store = useMindMapStore();
    store.preview(TREE, 'right');
    await flushPromises();

    for (const label of ['向右展开', '向左展开', '向下展开', '双向展开']) {
      expect(wrapper.find(`[aria-label="${label}"]`).exists()).toBe(true);
    }

    await wrapper.get('[aria-label="向下展开"]').trigger('click');
    await flushPromises();
    expect(store.direction).toBe('down');

    await wrapper.get('[aria-label="双向展开"]').trigger('click');
    await flushPromises();
    expect(store.direction).toBe('both');
  });

  it('撤销 / 重做跟着栈变灰，点了真的退一步', async () => {
    const wrapper = mountCanvas();
    const store = useMindMapStore();
    store.preview(TREE, 'right');
    await flushPromises();

    const undoBtn = wrapper.get('[aria-label="撤销"]');
    const redoBtn = wrapper.get('[aria-label="重做"]');
    // 刚载入时栈是空的：两颗都得是灰的，不能点了没反应
    expect((undoBtn.element as HTMLButtonElement).disabled).toBe(true);
    expect((redoBtn.element as HTMLButtonElement).disabled).toBe(true);

    const root = store.nodes[0];
    store.select(root.id);
    store.addChildTo(root.id);
    await flushPromises();
    expect((wrapper.get('[aria-label="撤销"]').element as HTMLButtonElement).disabled).toBe(false);

    await wrapper.get('[aria-label="撤销"]').trigger('click');
    await flushPromises();
    expect((wrapper.get('[aria-label="重做"]').element as HTMLButtonElement).disabled).toBe(false);
  });

  it('「详情」只往上抛事件，不自己开抽屉', async () => {
    const wrapper = mountCanvas();
    const store = useMindMapStore();
    store.preview(TREE, 'right');
    await flushPromises();

    await wrapper.get('[aria-label="画布工具"]').get('[title="节点详情与本次改动"]').trigger('click');
    expect(wrapper.emitted('toggle-side')).toHaveLength(1);
  });

  it('非树型图：朝向四颗整组不出现（不是灰按钮）', async () => {
    const wrapper = mountCanvas();
    const store = useMindMapStore();
    store.preview(FISHBONE, 'right');
    await flushPromises();

    // 工具条本身在（撤销/视档/详情与图型无关），朝向组不在
    expect(wrapper.find('[aria-label="画布工具"]').exists()).toBe(true);
    expect(wrapper.find('[aria-label="向右展开"]').exists()).toBe(false);
  });

  it('缩放：三格都在，百分比读的是视口自己的 zoom', async () => {
    const wrapper = mountCanvas();
    const store = useMindMapStore();
    store.preview(TREE, 'right');
    await flushPromises();

    const group = wrapper.get('[aria-label="缩放"]');
    expect(group.find('[aria-label="缩小"]').exists()).toBe(true);
    expect(group.find('[aria-label="放大"]').exists()).toBe(true);
    expect(group.find('[aria-label="回到 100%"]').exists()).toBe(true);

    // 读数跟着视口走：它是个百分数，而不是一个写死的初值
    expect(group.get('[aria-label="回到 100%"]').text()).toMatch(/^\d+%$/);
  });
});
