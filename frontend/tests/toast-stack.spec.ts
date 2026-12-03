/**
 * 左下角堆叠 toast（`src/components/ToastStack.vue`）。
 *
 * 这一层能判的东西只有三件，但三件都是"换位置"时最容易悄悄丢掉的：
 *
 * 1. **旧的定位契约没有断**：每条提示仍带 `data-test="notice"`、撤销按钮仍带
 *    `data-test="notice-action"`（`tests/shell-actions.spec.ts:173/177/198/205`
 *    把它们当接口用，那边一条都不改）。
 * 2. **顺序语义**：新的在最下面、旧的被顶上去。DOM 里靠 `flex-col-reverse` +
 *    倒序遍历实现，所以"数组最后一条 = DOM 第一个子节点 = 视觉最下面"。
 *    这条只能在这里钉——`getBoundingClientRect` 在 jsdom 里全是 0，量不出上下。
 * 3. **无障碍分工**：容器只有 `aria-live="polite"`，`role` 落在每一条上
 *    （错误的 `alert`、成功/撤销的 `status`）。容器若也挂 `role="status"`，
 *    `tests/app.spec.ts` 里 `wrapper.get('[role="status"]')` 会撞成多匹配。
 *
 * 动画参数（180ms / 160ms / cubic-bezier）不在这里断言：jsdom 不跑 CSS，
 * 断言 `getComputedStyle` 只能测到"类名在不在"，而类名是 Vue 自己加的，
 * 测它等于测 Vue。动画的正确性由"类名列表 + `<style>` 里的数值"人读保证。
 */
import { describe, expect, it } from 'vitest';
import { mount } from '@vue/test-utils';

import ToastStack from '../src/components/ToastStack.vue';
import type { ToastItem } from '../src/components/ToastStack.vue';

function item(overrides: Partial<ToastItem> = {}): ToastItem {
  return { id: 1, text: '已导出 PNG', kind: 'ok', ...overrides };
}

describe('ToastStack', () => {
  it('空数组时一条都不渲染（容器还在，但它是 pointer-events-none 的空壳）', () => {
    const wrapper = mount(ToastStack, { props: { items: [] } });
    expect(wrapper.find('[data-test="notice"]').exists()).toBe(false);
    // TransitionGroup 的 tag 元素总是渲染；空壳不能吃掉画布上的点击（见组件的注释）。
    expect(wrapper.get('[aria-live="polite"]').attributes('class')).toContain('pointer-events-none');
  });

  it('每条都带 data-test="notice"，文本原样显示', () => {
    const wrapper = mount(ToastStack, {
      props: { items: [item({ id: 1, text: '已导出 PNG' }), item({ id: 2, text: '偏好写失败' })] },
    });
    const notices = wrapper.findAll('[data-test="notice"]');
    expect(notices).toHaveLength(2);
    expect(notices.map(node => node.text())).toEqual(['偏好写失败', '已导出 PNG']);
  });

  it('新的在最下面：DOM 第一个子节点是数组最后一条（flex-col-reverse 的语义）', () => {
    // 数组是追加序：id 2 比 id 1 新。`column-reverse` 里第一个子节点落在底部，
    // 所以 DOM 顺序必须是 [2, 1] —— 视觉上 2 在最下、1 被顶上去一格。
    const wrapper = mount(ToastStack, {
      props: { items: [item({ id: 1, text: '旧的' }), item({ id: 2, text: '新的' })] },
    });
    const texts = wrapper.findAll('[data-test="notice"]').map(node => node.text());
    expect(texts).toEqual(['新的', '旧的']);
    // 方向本身是容器上的类（每条只管自己的皮），所以断言落在容器上。
    expect(wrapper.get('[aria-live="polite"]').attributes('class')).toContain('flex-col-reverse');
  });

  it('错误条是 role="alert"，成功条是 role="status"', () => {
    const wrapper = mount(ToastStack, {
      props: {
        items: [item({ id: 1, kind: 'ok', text: '成功' }), item({ id: 2, kind: 'error', text: '失败' })],
      },
    });
    expect(wrapper.get('[data-test="notice"][role="alert"]').text()).toBe('失败');
    expect(wrapper.get('[data-test="notice"][role="status"]').text()).toBe('成功');
  });

  it('容器自己不挂 role，只声明 aria-live（否则 get([role="status"]) 会多匹配）', () => {
    const wrapper = mount(ToastStack, { props: { items: [item()] } });
    expect(wrapper.find('[aria-live="polite"]').exists()).toBe(true);
    const roles = wrapper.findAll('[role]').map(node => node.attributes('role'));
    expect(roles).toEqual(['status']);
  });

  it('有动作的条渲染 notice-action 按钮；点它只发 action(id)，不自己调 run（父层管计时器）', async () => {
    let ran = 0;
    const wrapper = mount(ToastStack, {
      props: { items: [item({ id: 7, kind: 'ok', text: '已清空 1 份材料', action: { label: '撤销', run: () => { ran += 1; } } })] },
    });
    const button = wrapper.get('[data-test="notice-action"]');
    expect(button.text()).toBe('撤销');
    await button.trigger('click');
    expect(wrapper.emitted('action')).toEqual([[7]]);
    // 组件不负责执行、也不负责删除：这两件都在父层（AppView.runNoticeAction）。
    expect(ran).toBe(0);
    expect(wrapper.find('[data-test="notice"]').exists()).toBe(true);
  });

  it('没有动作的条不带撤销按钮', () => {
    const wrapper = mount(ToastStack, { props: { items: [item({ kind: 'error', text: '导出失败：422' })] } });
    expect(wrapper.find('[data-test="notice-action"]').exists()).toBe(false);
  });

  it('id 当 key：删中间一条时另两条的 DOM 节点身份不变（不整列重挂）', async () => {
    const wrapper = mount(ToastStack, {
      props: {
        items: [item({ id: 1, text: 'A' }), item({ id: 2, text: 'B' }), item({ id: 3, text: 'C' })],
      },
    });
    const before = wrapper.findAll('[data-test="notice"]');
    // DOM 是倒序的：[id3 C, id2 B, id1 A]。中间那个（B）是要删掉的。
    const doomed = before[1].element;
    expect(before.map(node => node.text())).toEqual(['C', 'B', 'A']);
    await wrapper.setProps({ items: [item({ id: 1, text: 'A' }), item({ id: 3, text: 'C' })] });
    const after = wrapper.findAll('[data-test="notice"]');
    expect(after).toHaveLength(2);
    // 剩下的两个元素就是原来那两个对象本身 —— key 生效的证据。
    expect(after[0].element).toBe(before[0].element);
    expect(after[1].element).toBe(before[2].element);
    expect(after.map(node => node.text())).toEqual(['C', 'A']);
    expect(doomed).not.toBe(after[0].element);
    expect(doomed).not.toBe(after[1].element);
  });

  it('带动作那条用中性色，不染成错误的红（它说的是"清掉了什么"，不是故障）', () => {
    const wrapper = mount(ToastStack, {
      props: { items: [item({ id: 1, kind: 'ok', text: '已清空', action: { label: '撤销', run: () => {} } })] },
    });
    const style = wrapper.get('[data-test="notice"]').attributes('style') ?? '';
    expect(style).toContain('--color-ink-mute');
    expect(style).not.toContain('--color-danger');
    expect(style).not.toContain('--color-ok');
  });

  /**
   * 位置不能再钉死在 `bottom-4`：组合器是底部居中的一张卡片，窄屏下两者在水平与
   * 垂直方向都重叠，提示会整条盖住卡片最下面那行开关（真机截图里「深度思考 /
   * 智能搜索 / 检查与建议」只剩上半截）。
   *
   * **但"重叠"必须量出来**，不能靠父层无脑传一个高度：宽屏（1440）下卡片只占
   * `340..1100`、提示在 `16..376`，两者只重叠 36px——抬起来就是悬在画布中段，而
   * 不处理就把最左边那颗胶囊压住。正解是**收窄**（挤得下时贴底、宽度让开坞），
   * 挤不下才抬（见 `dock-clearance.ts::cornerLayout`）。
   *
   * jsdom 里 `getBoundingClientRect` 全是 0，量不出"撞没撞上"，所以这里只钉两条
   * 不依赖几何的契约：变量被写上了、且不给时退化成 0。
   */
  it('把坞的让位量写进 --toast-lift；不给就退化成 0px', () => {
    const lifted = mount(ToastStack, {
      props: { items: [item()], dock: { clearance: 170, left: 134, right: 894 } },
    });
    // jsdom 里量不出重叠 → 判"不相交" → 0。真正的抬升由真机验收
    // （`docs/_shots/probe-corner-toast.mjs`）。
    expect(lifted.get('[aria-live="polite"]').attributes('style')).toContain('--toast-lift: 0px');

    const plain = mount(ToastStack, { props: { items: [item()] } });
    expect(plain.get('[aria-live="polite"]').attributes('style')).toContain('--toast-lift: 0px');
    // 锚点类还在（窄屏边距那条 `max-[899px]:right-3` 依赖同一串类名）。
    expect(plain.get('[aria-live="polite"]').attributes('class')).toContain('toast-stack');
  });

  /**
   * 左抽屉是铺满高度的覆盖层，左下角那列提示正好落在它下半截：1028 宽实测提示
   * `{l:16, r:376}`、抽屉 `{l:0, r:320}`——「本机空间 0 / 3.5 M」与「管理」被压住。
   * 所以抽屉开着时父层传一个 `inset`，组件把它写成 `--toast-inset`，由 scoped 样式
   * 加到 `left` 上（窄屏那一档在 CSS 里忽略它——抽屉是全屏宽，右移等于推到屏幕外）。
   *
   * 这里只钉"值被原样写进内联样式"：`calc(1rem + var(--toast-inset))` 那半段在
   * scoped `<style>` 里，jsdom 不算样式。
   */
  it('把左抽屉宽度写进 --toast-inset；不给就退化成 0px', () => {
    const shifted = mount(ToastStack, {
      props: { items: [item()], inset: 'var(--history-drawer-width)' },
    });
    const style = shifted.get('[aria-live="polite"]').attributes('style') ?? '';
    expect(style).toContain('--toast-inset: var(--history-drawer-width)');

    const plain = mount(ToastStack, { props: { items: [item()] } });
    expect(plain.get('[aria-live="polite"]').attributes('style')).toContain('--toast-inset: 0px');
  });
});
