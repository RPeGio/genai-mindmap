import { describe, expect, it } from 'vitest';

import type { MindMapContent } from '../src/api/types';
import { directionOf, withDirection } from '../src/mindmap/direction';

const base = (): MindMapContent => ({
  title: '示例',
  root: { id: 'root', label: '根', children: [] },
});

describe('directionOf', () => {
  it('没有内容时按向右处理：控件要有确定值', () => {
    expect(directionOf(null)).toBe('right');
    expect(directionOf(undefined)).toBe('right');
  });

  it('旧记录没有 layout 与 theme 时读成向右', () => {
    expect(directionOf(base())).toBe('right');
  });

  it('横向布局读 theme.direction', () => {
    expect(directionOf({ ...base(), layout: 'tree', theme: { direction: 'left' } })).toBe('left');
    expect(directionOf({ ...base(), layout: 'tree', theme: { direction: 'both' } })).toBe('both');
  });

  it('纵向布局读成向下（旧记录只有 layout，没有 direction）', () => {
    // 那时 `down` 只由 `layout` 表达，`direction` 被归一成 right。旧记录必须照旧读对。
    expect(directionOf({ ...base(), layout: 'vertical' })).toBe('down');
    expect(directionOf({ ...base(), layout: 'vertical', theme: { direction: 'right' } })).toBe('down');
  });

  it('manual + direction=down 读成向下（拖过节点的纵向图）', () => {
    // 这条是"拖一下就变回向右"那个 bug 的判据：`layout` 被 `manual` 占走之后，
    // 方向只剩 `theme.direction` 一个来源，它必须还在。
    expect(directionOf({ ...base(), layout: 'manual', theme: { direction: 'down' } })).toBe('down');
  });

  it('manual 没有 direction 时退回向右（旧的手动图没有这个字段）', () => {
    expect(directionOf({ ...base(), layout: 'manual' })).toBe('right');
  });
});

describe('withDirection', () => {
  it('写朝向时补上 schema_version，旧记录保存一次就升级', () => {
    const next = withDirection(base(), 'right');
    expect(next.schema_version).toBe(2);
    expect(next.layout).toBe('tree');
    expect(next.theme?.direction).toBe('right');
  });

  it('向下同时写进 layout=vertical 与 direction=down', () => {
    // `direction` 那份不是冗余：`layout` 会在用户拖节点时让给 `manual`，那时方向
    // 只剩 `direction`。两份都写，才拖得动又不丢方向。
    const next = withDirection({ ...base(), theme: { direction: 'left' } }, 'down');
    expect(next.layout).toBe('vertical');
    expect(next.theme?.direction).toBe('down');
  });

  it('manual 图换方向：只改 direction，layout 仍是 manual（坐标的准入门）', () => {
    // 改 `layout` 会让下一次保存 422（非 manual 不许带 pos），所以这一档只能写 theme。
    const next = withDirection({ ...base(), layout: 'manual' }, 'left');
    expect(next.layout).toBe('manual');
    expect(next.theme?.direction).toBe('left');
  });

  it('不改入参：撤销栈拿的是旧快照', () => {
    const content = base();
    const next = withDirection(content, 'left');
    expect(content.layout).toBeUndefined();
    expect(content.theme).toBeUndefined();
    expect(next).not.toBe(content);
  });

  it('保留 theme 的其它字段', () => {
    const next = withDirection({ ...base(), theme: { preset: 'forest', font: 'serif' } }, 'both');
    expect(next.theme).toEqual({ preset: 'forest', font: 'serif', direction: 'both' });
  });

  it('不把 logic / timeline / manual 降级成 tree', () => {
    // 界面只认四种朝向，但别人（或将来）存下的布局类型不能被一次换方向抹掉。
    const timeline = withDirection({ ...base(), layout: 'timeline' }, 'left');
    expect(timeline.layout).toBe('timeline');
    const manual = withDirection({ ...base(), layout: 'manual' }, 'right');
    expect(manual.layout).toBe('manual');
  });

  it('往返一致：写进去再读出来还是同一个朝向', () => {
    for (const direction of ['right', 'left', 'down', 'both'] as const) {
      expect(directionOf(withDirection(base(), direction))).toBe(direction);
    }
  });
});
