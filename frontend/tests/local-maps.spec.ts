import { beforeEach, describe, expect, it } from 'vitest';

import {
  deleteLocalMap,
  getLocalMap,
  listLocalMaps,
  LOCAL_BUDGET_UNITS,
  LOCAL_INDEX_KEY,
  LOCAL_MAP_PREFIX,
  LocalQuotaError,
  localUsage,
  newLocalId,
  putLocalMap,
  titleOf,
  type LocalMapRecord,
} from '../src/storage/local-maps';
import type { DiagramContent } from '../src/api/types';

/**
 * 本机存储这一层。
 *
 * ## 为什么它值得单独一份 spec
 *
 * 这是游客**唯一**的持久化层，而它下面的 `localStorage` 是一个"写满了会抛、
 * 抛了之后你无法知道哪些写进去了"的存储。整套用例真正在守的不是"能不能存"，
 * 而是**失败时会不会连累已有的图**——那是游客的图能不能活过这次保存的唯一保证。
 *
 * 判据里**不提"字节"**：`units` 与 `LOCAL_BUDGET_UNITS` 都是 UTF-16 code unit，
 * 混进字节会让"还剩多少空间"在两份代码里算出不同的答案。
 */

function tree(label: string, children = 0): DiagramContent {
  return {
    title: label,
    root: {
      id: 'r',
      label,
      children: Array.from({ length: children }, (_, index) => ({
        id: `c${index}`,
        label: `子 ${index}`,
        children: [],
      })),
    },
  } as DiagramContent;
}

function record(id: string, label: string, children = 0): LocalMapRecord {
  return {
    id,
    title: label,
    version: 1,
    updated_at: new Date(2026, 0, 1).toISOString(),
    units: 0,
    content: tree(label, children),
  };
}

/** 一张刚好撑满预算的图：`JSON.stringify` 之后的长度逼近 `LOCAL_BUDGET_UNITS`。 */
function huge(id: string): LocalMapRecord {
  const rec = record(id, '大图');
  // 每个字一个 code unit，所以字符数就是 units 数（这正是选 code unit 当口径的好处：
  // 测试里可以直接按字符数推）。
  const pad = 'x'.repeat(LOCAL_BUDGET_UNITS + 1);
  (rec.content as { title: string }).title = pad;
  return rec;
}

describe('本机存储', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it('存一张再读回来，字段一个不少', () => {
    putLocalMap(record('local-1', '甲图'));

    const back = getLocalMap('local-1');
    expect(back).not.toBeNull();
    expect(back?.title).toBe('甲图');
    expect(back?.version).toBe(1);
    // 内容原样存回去：这一层不做任何形状转换（三种图都靠 `shape.ts` 判形状）。
    expect(titleOf(back!.content)).toBe('甲图');
  });

  it('索引只存元信息，不含 content —— 列表页不许反序列化任何一张图', () => {
    putLocalMap(record('local-1', '甲图'));

    const raw = window.localStorage.getItem(LOCAL_INDEX_KEY) ?? '';
    expect(raw).toContain('甲图');
    // 正文在另一个 key 上。索引里出现 `"root"` 就说明整棵树被塞进了索引，
    // 那样每打开一次抽屉都要把全部图解析一遍。
    expect(raw).not.toContain('"root"');

    const [meta] = listLocalMaps();
    expect(meta.id).toBe('local-1');
    expect('content' in meta).toBe(false);
  });

  it('列表按「最近改过」在前排', () => {
    const older = { ...record('local-a', '旧'), updated_at: '2026-01-01T00:00:00Z' };
    const newer = { ...record('local-b', '新'), updated_at: '2026-03-01T00:00:00Z' };
    putLocalMap(older);
    putLocalMap(newer);

    expect(listLocalMaps().map(item => item.id)).toEqual(['local-b', 'local-a']);
  });

  it('覆盖同一张图不涨用量（旧的那条先减掉）', () => {
    putLocalMap(record('local-1', '甲图', 3));
    const first = localUsage().used;

    putLocalMap({ ...record('local-1', '甲图', 3), version: 2 });
    expect(localUsage().used).toBe(first);
    // 版本还是单调上去的：这里是"读回来的是 v2"，不是"用量涨了一倍"。
    expect(getLocalMap('local-1')?.version).toBe(2);
  });

  it('超预算时抛 LocalQuotaError，**且已存在的图一条都没少**', () => {
    putLocalMap(record('keep-me', '要保住的'));
    const before = listLocalMaps().map(item => item.id);

    expect(() => putLocalMap(huge('local-huge'))).toThrow(LocalQuotaError);

    // 这条是整份 spec 的核心：存不下时不能拿旧的去腾地方。
    expect(listLocalMaps().map(item => item.id)).toEqual(before);
    expect(getLocalMap('keep-me')).not.toBeNull();
    // 那张写不下的图也不该留下半条记录。
    expect(getLocalMap('local-huge')).toBeNull();
    expect(window.localStorage.getItem(LOCAL_MAP_PREFIX + 'local-huge')).toBeNull();
  });

  it('超预算的异常带着"要腾多少"', () => {
    try {
      putLocalMap(huge('local-huge'));
      throw new Error('应该抛 LocalQuotaError');
    } catch (error) {
      expect(error).toBeInstanceOf(LocalQuotaError);
      const quota = error as LocalQuotaError;
      expect(quota.budget).toBe(LOCAL_BUDGET_UNITS);
      expect(quota.need).toBeGreaterThan(LOCAL_BUDGET_UNITS);
    }
  });

  it('删除只删那一张，索引与正文一起清掉', () => {
    putLocalMap(record('local-1', '甲图'));
    putLocalMap(record('local-2', '乙图'));

    deleteLocalMap('local-1');

    expect(getLocalMap('local-1')).toBeNull();
    expect(window.localStorage.getItem(LOCAL_MAP_PREFIX + 'local-1')).toBeNull();
    expect(listLocalMaps().map(item => item.id)).toEqual(['local-2']);
    // 剩下的那张还在，用量也跟着降下来。
    expect(getLocalMap('local-2')).not.toBeNull();
    expect(localUsage().used).toBeGreaterThan(0);
  });

  it('索引坏了不影响读单张（坏一条不能废掉全部）', () => {
    putLocalMap(record('local-1', '甲图'));
    // 用户手动改过、或者上一版格式不同：索引里混进一条缺字段的。
    window.localStorage.setItem(LOCAL_INDEX_KEY, JSON.stringify([
      { id: 'broken' },
      ...JSON.parse(window.localStorage.getItem(LOCAL_INDEX_KEY) ?? '[]'),
    ]));

    expect(listLocalMaps().map(item => item.id)).toEqual(['local-1']);
    expect(getLocalMap('local-1')).not.toBeNull();
  });

  it('索引整个不是 JSON 时退化成空表，不抛', () => {
    window.localStorage.setItem(LOCAL_INDEX_KEY, '不是 JSON');
    expect(listLocalMaps()).toEqual([]);
    expect(localUsage().used).toBe(0);
  });

  it('正文没了但索引还在：读回 null，好让上层把那条摘掉', () => {
    putLocalMap(record('local-1', '甲图'));
    window.localStorage.removeItem(LOCAL_MAP_PREFIX + 'local-1');

    expect(getLocalMap('local-1')).toBeNull();
    // 索引这时候还留着它——上层读到 null 之后负责删索引（见 `openLocalMap`）。
    expect(listLocalMaps().map(item => item.id)).toEqual(['local-1']);
  });

  it('id 带 local- 前缀且同毫秒不撞', () => {
    const ids = new Set(Array.from({ length: 50 }, () => newLocalId()));
    expect(ids.size).toBe(50);
    for (const id of ids) expect(id.startsWith('local-')).toBe(true);
  });

  it('titleOf 按形状取那句"用户认得的话"', () => {
    expect(titleOf(tree('根'))).toBe('根');
    // 鱼骨：主骨上那句问题比 `title`（文件名）更像图的名字。
    expect(titleOf({
      title: '报销分析',
      diagram_type: 'fishbone',
      problem: '为什么报销要 11 天',
      bones: [],
    } as unknown as DiagramContent)).toBe('为什么报销要 11 天');
    // 流程：第一阶段的名字。
    expect(titleOf({
      title: '上线流程',
      diagram_type: 'flowchart',
      stages: [{ id: 's_1', root: { id: 'n', label: '提测', children: [] } }],
    } as unknown as DiagramContent)).toBe('提测');
    expect(titleOf(null)).toBe('未命名');
  });
});
