/**
 * 冲突的**受众**（前端一侧）：那个"你的值没了"必须真的出现在屏幕上。
 *
 * ## 这一组补的是什么
 *
 * 后端把"谁的改动没了"按 owner 存下来了（`backend/tests/test_conflict_audience.py`
 * 钉的是那份数据）。但数据存在 ≠ 有人看见。这一组钉的是**产品侧的那一半**：
 *
 * 1. 打开图之后，与当前身份有关的那条冲突**出现在 `status` 一行上**；
 * 2. `lost` 与 `kept` 是**两句不同的话**（一个说"被覆盖了"，一个说"覆盖了别人"）；
 * 3. **没有冲突时一个字都不说**——缺了这一条，这条提示会变成每次打开图都响一次的
 *    噪声，而噪声的下场是被无视；
 * 4. 同一批记录在**同一次会话里只说一遍**（客户端每收一帧就拉一次，旧记录不会自己
 *    消失）；
 * 5. 拉取失败**静默**——它是旁路，不该盖掉画布上的状态行。
 *
 * ## 为什么是 `status`，不是一张卡片
 *
 * `mergeNotice` 那张卡片说的是"**你刚才那次保存**合了什么"，它跟着一次用户动作。
 * 这一条说的是"**你不在的时候**你的值被谁改了"，没有对应的动作；做成卡片就是一个
 * 没有来由的弹窗，而本项目没有 presence 时的判决是"不做实时通知"
 * （`docs/SCOPE.md` §3.1.9 第四点）。
 */
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { MapRecord, MergeConflictNotice, MindMapContent } from '../src/api/types';
import { useMindMapStore } from '../src/stores/mindmap';

const MAP_ID = 'map-1';

const sample = (): MindMapContent => ({
  title: '示例',
  root: { id: 'root', label: '根', children: [{ id: 'b1', label: '甲', children: [] }] },
});

const record = (version = 7, mapId = MAP_ID): MapRecord => ({
  id: mapId,
  version,
  content: sample(),
  updated_at: '2026-11-29T09:00:00.000Z',
} as MapRecord);

/** 一条 `role` 由读的人决定的记录：同一件事，两句不同的话。 */
function notice(role: 'lost' | 'kept'): MergeConflictNotice {
  return {
    kind: 'field',
    node_id: 'b1',
    field: 'label',
    kept: role === 'lost' ? 'B 的值' : 'C 的值',
    lost: role === 'lost' ? 'A 的值' : 'B 的值',
    detail: role === 'lost' ? '同一字段两边都改，保了后写的' : '同一字段两边都改，你后写',
    role,
    version: 6,
    at: '2026-11-29T09:30:00.000Z',
    kept_by: 'user:b',
    lost_by: 'user:a',
  } as MergeConflictNotice;
}

interface Call {
  url: string;
  method: string;
}

let conflictCalls = 0;

/**
 * 桩住 fetch：`GET /mindmaps/{id}` 回图，`GET .../conflicts` 回给定的 feed。
 *
 * `conflicts` 传 `'boom'` 时那条请求 500——用来钉"旁路失败静默"。
 */
function stubFetch(notices: MergeConflictNotice[] | 'boom', mapId = MAP_ID) {
  conflictCalls = 0;
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const call: Call = { url: String(input), method: init?.method ?? 'GET' };
    if (call.url.includes('/conflicts')) {
      conflictCalls += 1;
      if (notices === 'boom') {
        return {
          ok: false,
          status: 500,
          json: async () => ({ message: '读取失败' }),
        } as unknown as Response;
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          map_id: mapId,
          since: 0,
          version: 7,
          window: 20,
          notices,
          truncated: 0,
        }),
      } as unknown as Response;
    }
    return {
      ok: true,
      status: 200,
      json: async () => record(7, mapId),
    } as unknown as Response;
  }));
}

async function open(notices: MergeConflictNotice[] | 'boom', mapId = MAP_ID) {
  const store = useMindMapStore();
  stubFetch(notices, mapId);
  await store.openMap(mapId);
  return store;
}

/** 等那一次旁路请求落地（它不 `await`，由 `loadMap` 末尾 fire-and-forget）。 */
async function settle(store: ReturnType<typeof useMindMapStore>) {
  // `vi.waitFor` 的第二个参数是 options，**不是**一句人话——本仓那些 `waitFor(..., '建立流')`
  // 是各自 spec 里自己定义的 helper（`live-typing.spec.ts` 就是这么写的），照抄那个签名
  // 到这里会被 `vue-tsc` 判红（`npm run build` 里那道 `vue-tsc --noEmit` 抓到了）。
  await vi.waitFor(() => expect(conflictCalls).toBeGreaterThan(0), { timeout: 4000 });
  // 查询 resolve 之后 `status` 才被改写；再等一轮微任务。
  await new Promise((resolve) => setTimeout(resolve, 0));
  return store;
}

beforeEach(() => setActivePinia(createPinia()));
afterEach(() => vi.unstubAllGlobals());

describe('冲突的受众', () => {
  it('★ 被覆盖的人打开图就看到"你的一处改动被覆盖"', async () => {
    const store = await settle(await open([notice('lost')]));
    expect(store.status).toContain('你的一处改动被覆盖');
    // 三样东西必须都在那句话里：哪儿、现值、我写的那个值。
    expect(store.status).toContain('b1.label');
    expect(store.status).toContain('B 的值');
    expect(store.status).toContain('A 的值');
  });

  it('覆盖别人的人看到的是**另一句话**', async () => {
    const store = await settle(await open([notice('kept')]));
    expect(store.status).toContain('你的一处改动覆盖了别人');
    expect(store.status).not.toContain('你的一处改动被覆盖');
  });

  it('★ 没有冲突时一个字都不说', async () => {
    const store = await settle(await open([]));
    // 状态行必须还是"已打开导图"——被改成任何关于冲突的话都算噪声。
    expect(store.status).toBe('已打开导图，版本 7。');
  });

  it('同一批记录在同一次会话里只说一遍', async () => {
    const store = await settle(await open([notice('lost')]));
    const first = store.status;
    expect(first).toContain('你的一处改动被覆盖');
    // 再拉一次（模拟又收到一帧）：`loadMap` 不清它，于是同一批记录被认出来。
    await store.announceConflicts();
    expect(store.status).toBe(first);
  });

  it('★ 同一张图重开（同一会话）不重说——去重靠的是会话内的集合', async () => {
    const store = await settle(await open([notice('lost')]));
    const told = store.status;
    expect(told).toContain('你的一处改动被覆盖');
    // 同图重开：`loadMap` 不会清集合（清的判据是 `record.id !== mapId.value`），
    // 于是同一批记录被认出来，状态行停在别处——用户不会被同一件事反复打断。
    await store.openMap(MAP_ID);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(store.status).toBe('已打开导图，版本 7。');
  });

  it('换到另一张图，它自己的记录照常说话', async () => {
    const store = await settle(await open([notice('lost')]));
    expect(store.status).toContain('你的一处改动被覆盖');
    // 换图会清掉已念集合。不清的后果不只是"新图的话说不出来"：那张 Set 还会
    // 随会话无界增长，而它的生命周期本来就只该跟着"这一轮在看哪张图"。
    stubFetch([notice('lost')], 'map-2');
    await store.openMap('map-2');
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(store.status).toContain('你的一处改动被覆盖');
  });

  it('★ 拉取失败静默：状态行不被旁路的失败盖掉', async () => {
    const store = await settle(await open('boom'));
    expect(store.status).toBe('已打开导图，版本 7。');
  });

  it('两件事同时发生时说两句，各说各的', async () => {
    const store = await settle(await open([notice('lost'), notice('kept')]));
    expect(store.status).toContain('你的一处改动被覆盖');
    expect(store.status).toContain('你的一处改动覆盖了别人');
  });
});
