/**
 * 游客的持久化层：`localStorage` 里的导图。
 *
 * ## 为什么必须有这一层
 *
 * 游客没有账号，服务端那套 `POST /mindmaps` 存下来的图属于一个 30 天过期的
 * 游客身份——换浏览器、清 Cookie，图就没了。而游客可能刚花了 25 秒生成两张图，
 * 「保存」按下去就该留下。所以游客的保存落到这台设备上。
 *
 * ## 为什么单独成文件而不是写进 store
 *
 * store 有 6000 行、十几个 ref、一堆互相牵连的副作用。这一层只认 `localStorage`
 * 与字符串，单测可以不挂 pinia 直接把 `putLocalMap` 调 200 次。**这个文件不 import
 * store**，反方向（store import 它）才是依赖方向。
 *
 * ## 计量口径：UTF-16 code unit，不是字节
 *
 * `localStorage` 的配额按 code unit 算，`JSON.stringify` 的 `.length` 也是
 * code unit。中文在 UTF-8 里是 3 字节、在这里是 1 个 code unit——两个数的比例随
 * 内容浮动（一张图里英文越多，差距越大）。混用会让"还剩多少空间"在两份代码里
 * 算出不同的答案，而那正好是用户唯一能看到的一个数。
 */

import type { DiagramContent } from '../api/types';

/** 抽屉列表要的那一半。**不含 content**——列表页不许反序列化任何一张图。 */
export type LocalMapMeta = {
  /** `local-<时间戳>-<随机>`。前缀 `local-` 让"这是本机的"在日志与列表里一眼可见。 */
  id: string;
  /** 图名，从 content 的 title 或首个根节点取。空图不会进来。 */
  title: string;
  /** 单调 +1，用于「本地这张图被改过」的判定。 */
  version: number;
  updated_at: string;
  /**
   * 这条记录序列化后的 UTF-16 code unit 数，写入时算好。
   *
   * 存下来而不是每次重算：算用量要把每张图都读出来反序列化一遍，
   * 十几张图就是十几 MB 的临时字符串，而用户只是打开抽屉看一眼。
   */
  units: number;
};

export type LocalMapRecord = LocalMapMeta & { content: DiagramContent };

export const LOCAL_MAP_PREFIX = 'mindmap.local.map.';
export const LOCAL_INDEX_KEY = 'mindmap.local.index';

/**
 * 预算按 **UTF-16 code unit** 计，不是字节。
 *
 * 取 3.5M 的理由：`jsdom` 的 `localStorage` 上限是 5,000,000 code unit，Chrome 同量级。
 * 取 70% 留出索引与其它 key 的空间，同时**测试与真机用同一个数**——两边不同的话，
 * "本机空间满了"这条只在真机上出现，就永远测不到。
 */
export const LOCAL_BUDGET_UNITS = 3_500_000;

/**
 * 写不下时抛这个，而不是返回 `false` 或静默截断。
 *
 * 调用方（`stores/mindmap.ts` 的 `saveLocal`）要把这件事说给用户听：
 * "本机空间不够了，删几张再存"。静默失败会让用户以为存上了，
 * 而那张图在刷新之后消失——那是最难查的一类"数据丢了"。
 */
export class LocalQuotaError extends Error {
  /** 这张图的正文与当前用量，让调用方能说出"要腾多少"。 */
  readonly need: number;
  readonly used: number;
  readonly budget: number;

  constructor(need: number, used: number, budget: number) {
    super(`本机空间不够：这张图要 ${need} 个字符，已用 ${used} / ${budget}。`);
    this.name = 'LocalQuotaError';
    this.need = need;
    this.used = used;
    this.budget = budget;
  }
}

function storage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    // Safari 隐私模式、`file://`、被策略禁用的环境：`localStorage` 一碰就抛。
    // 上层据此退化成"不保存"，而不是让整个应用挂掉。
    return null;
  }
}

function readIndex(): LocalMapMeta[] {
  const raw = storage()?.getItem(LOCAL_INDEX_KEY);
  if (!raw) return [];
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    // 索引是**我们自己的**写入物，但用户可能手动改过、或上一版格式不同。
    // 逐项挡字段，一条坏的不能把整份索引废掉——那等于全部图都读不出来。
    return parsed.filter((item): item is LocalMapMeta => {
      if (!item || typeof item !== 'object') return false;
      const row = item as Partial<LocalMapMeta>;
      return typeof row.id === 'string'
        && typeof row.title === 'string'
        && typeof row.version === 'number'
        && typeof row.updated_at === 'string'
        && typeof row.units === 'number';
    });
  } catch {
    return [];
  }
}

function writeIndex(list: LocalMapMeta[]): void {
  storage()?.setItem(LOCAL_INDEX_KEY, JSON.stringify(list));
}

/** 抽屉列表要的那一半：只读索引，**不反序列化任何一张图**。 */
export function listLocalMaps(): LocalMapMeta[] {
  // 最近改过的排前面：抽屉是"接着上次继续"，不是档案馆。
  return readIndex().slice().sort((a, b) => b.updated_at.localeCompare(a.updated_at));
}

export function getLocalMap(id: string): LocalMapRecord | null {
  const raw = storage()?.getItem(LOCAL_MAP_PREFIX + id);
  if (!raw) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object') return null;
    const rec = parsed as Partial<LocalMapRecord>;
    if (typeof rec.id !== 'string' || !rec.content) return null;
    return rec as LocalMapRecord;
  } catch {
    return null;
  }
}

/** 当前用量（code unit）。索引里那些 `units` 求和，正文一条都不读。 */
export function localUsage(): { used: number; budget: number } {
  const used = readIndex().reduce((sum, item) => sum + (Number.isFinite(item.units) ? item.units : 0), 0);
  return { used, budget: LOCAL_BUDGET_UNITS };
}

/**
 * 写一张图。
 *
 * 顺序是有意的（**先算 → 先写正文 → 再写索引**）：
 *
 * 1. 先序列化、先算用量，**没写任何东西就拒掉**。超预算时抛 `LocalQuotaError`，
 *    已存在的图一条都没少——"存不下就把旧的删掉"是最坏的一种"帮用户决定"。
 * 2. 先写正文 `mindmap.local.map.<id>`，再写索引。失败回滚正文。
 * 3. 于是任何时刻索引与正文都自洽：宁可写不进去，也不留一个"索引里有、正文里没有"
 *    的条目（那个条目点开就是空白的画布）。
 */
export function putLocalMap(rec: LocalMapRecord): void {
  const store = storage();
  if (!store) throw new LocalQuotaError(0, 0, LOCAL_BUDGET_UNITS);

  const body = JSON.stringify(rec);
  const nextUnits = body.length;
  const index = readIndex();
  const existing = index.find(item => item.id === rec.id);
  const { used } = localUsage();
  const after = used - (existing?.units ?? 0) + nextUnits;
  if (after > LOCAL_BUDGET_UNITS) {
    throw new LocalQuotaError(nextUnits, used, LOCAL_BUDGET_UNITS);
  }

  const mapKey = LOCAL_MAP_PREFIX + rec.id;
  const meta: LocalMapMeta = {
    id: rec.id,
    title: rec.title,
    version: rec.version,
    updated_at: rec.updated_at,
    units: nextUnits,
  };
  const nextIndex = existing
    ? index.map(item => (item.id === rec.id ? meta : item))
    : [...index, meta];

  const previousBody = store.getItem(mapKey);
  try {
    store.setItem(mapKey, body);
  } catch {
    // 只有一种成因：`localStorage` 真的满了（我们自己的预检是按 code unit 算的，
    // 而浏览器还按 UTF-16 的另一套口径算）。这时正文没写成，索引也没动，状态是自洽的。
    throw new LocalQuotaError(nextUnits, used, LOCAL_BUDGET_UNITS);
  }

  try {
    writeIndex(nextIndex);
  } catch {
    // 索引没写成 → 正文也不能留：留着就是一条点不开的图，而且它占着空间
    // 却不在索引里，用户永远看不到、也删不掉。
    if (previousBody === null) store.removeItem(mapKey);
    else store.setItem(mapKey, previousBody);
    throw new LocalQuotaError(nextUnits, used, LOCAL_BUDGET_UNITS);
  }
}

export function deleteLocalMap(id: string): void {
  const store = storage();
  if (!store) return;
  store.removeItem(LOCAL_MAP_PREFIX + id);
  writeIndex(readIndex().filter(item => item.id !== id));
}

/** 生成一条新记录的 id。时间戳在前，同一毫秒内靠随机后缀区分。 */
export function newLocalId(): string {
  const stamp = Date.now().toString(36);
  const rand = Math.random().toString(36).slice(2, 8);
  return `local-${stamp}-${rand}`;
}

/**
 * 从内容里取一个能当标题的字符串。
 *
 * 三种形状各取一句"用户一眼认得"的话：树取根节点、鱼骨取主骨上那句问题
 * （`problem` 比 `title` 更像图本身的名字，后者是文件名）、流程取第一阶段的名字。
 * **不截断**——截断由列表的 `truncate` 样式负责；在这里截会让"存下来的标题"
 * 和"画布上看到的那句话"对不上。
 *
 * 判别用 `'root' in content` 这类**形状判别**，与 `mindmap/shape.ts` 同一口径
 * （契约靠形状判别，不靠 `diagram_type` 字段）。
 */
export function titleOf(content: DiagramContent | null): string {
  if (!content) return '未命名';
  if ('root' in content && content.root?.label?.trim()) return content.root.label.trim();
  if ('problem' in content && content.problem?.trim()) return content.problem.trim();
  if ('bones' in content) {
    const bone = content.bones?.find(item => item.root?.label?.trim());
    if (bone) return bone.root.label.trim();
  }
  if ('stages' in content) {
    const stage = content.stages?.find(item => item.root?.label?.trim());
    if (stage) return stage.root.label.trim();
  }
  const named = 'title' in content ? content.title?.trim() : '';
  return named || '未命名';
}
