/**
 * 第 ③ 环的前端一侧：**服务端自动合并之后，界面必须把"合了什么、丢了什么"说出来**。
 *
 * 这一环的数据判据在后端（`backend/tests/test_concurrent_edits.py` 的 20 组并发编辑）。
 * 这里只钉三件前端才能判的事：
 *
 * 1. `save()` 收到带 `merge` 的回执时**返回 `'merged'`**（不是 `'saved'`）——界面靠它
 *    分流，混成 `'saved'` 就等于"合并与普通保存长得一样"；
 * 2. **画布换成合并结果**。不换的话，下一次保存又会把对方的改动当成差异提交一次，
 *    而人肉三选之所以烦人，正是因为它每次都回来；
 * 3. 冲突明细**出现在屏幕上**（不是只写进 `status` 那一行）。
 *
 * 第 3 条是这一整个契约的产品侧兑现：`MergeConflict.lost` 在屏幕上不可见的话，d 档
 * 语义与纯 LWW（静默覆盖）对用户就是同一件事，而纯 LWW 不满足判据。
 */
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount } from '@vue/test-utils';

import MergeNotice from '../src/components/MergeNotice.vue';
import type { MapRecord, MergeReport, MindMapContent, MindNode } from '../src/api/types';
import { useMindMapStore } from '../src/stores/mindmap';

const tree = (label = '根'): MindNode => ({
  id: 'root',
  label,
  children: [{ id: 'a', label: '甲', children: [] }],
});

const sample = (label = '我的标题'): MindMapContent => ({ title: '示例', root: tree(label) });

function jsonResponse(body: unknown, status = 200): Response {
  return { ok: status >= 200 && status < 300, status, json: async () => body } as unknown as Response;
}

interface Call {
  url: string;
  method: string;
  body: unknown;
}

let calls: Call[] = [];

function stubFetch(handler: (call: Call) => Response | Promise<Response>) {
  calls = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: string, init?: RequestInit) => {
      const call: Call = {
        url: String(input),
        method: init?.method ?? 'GET',
        body: init?.body ? JSON.parse(String(init.body)) : undefined,
      };
      calls.push(call);
      return handler(call);
    }),
  );
}

/** 服务端合出来的那一棵树：对方的 label 与我的 detail 都在。 */
function mergedContent(): MindMapContent {
  return {
    title: '示例',
    root: {
      id: 'root',
      label: '根',
      children: [{ id: 'a', label: '对方改的甲', detail: '我写的说明', children: [] }],
    },
  };
}

function mergeReport(): MergeReport {
  return {
    base_version: 1,
    server_version: 2,
    result_version: 3,
    changed: 2,
    applied: 1,
    dropped: 1,
    conflicts: [
      {
        kind: 'field',
        node_id: 'a',
        field: 'label',
        kept: '对方改的甲',
        lost: '我改的甲',
        detail: '「甲」的 label 两边都改了：保留你这一处（本次保存是后写者），对方那一处记在这里。',
      },
    ],
    truncated: 0,
    note: '已自动合并：你这次的 2 处改动里 1 处落地，1 处在树上没有位置（见冲突记录）。',
  };
}

function mergedRecord(merge: MergeReport | null): MapRecord & { merge: MergeReport | null } {
  return {
    id: 'map-1',
    version: merge ? merge.result_version : 3,
    content: mergedContent(),
    updated_at: '2026-11-29T10:00:00.000Z',
    merge,
  };
}

/** 先打开一张已保存的图（`mapId` / `version` 有值），再让下一次保存返回合并回执。 */
async function openThen(handler: (call: Call) => Response | Promise<Response>) {
  const store = useMindMapStore();
  const opened: MapRecord = {
    id: 'map-1',
    version: 1,
    content: sample(),
    updated_at: '2026-11-29T09:00:00.000Z',
  };
  stubFetch(call => (call.method === 'GET' ? jsonResponse(opened) : handler(call)));
  await store.openMap('map-1');
  return store;
}

beforeEach(() => {
  setActivePinia(createPinia());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('自动合并的回执', () => {
  it('保存被合并时返回 merged，并把画布换成合并结果', async () => {
    const record = mergedRecord(mergeReport());
    const store = await openThen(() => jsonResponse(record));

    store.commitLabel('a', '我改的甲');
    const result = await store.save();

    expect(result).toBe('merged');
    // 画布的 `a` 现在是**合并结果**里的那一个（对方的 label + 我的 detail），
    // 不是"我提交上去的那份"。这是判据"两处改动都在"在界面上的唯一证据。
    const node = (store.content as MindMapContent).root.children[0];
    expect(node.label).toBe('对方改的甲');
    expect(node.detail).toBe('我写的说明');
    // 版本必须跟着回执走，否则下一次保存又踩着旧 base 再合一遍。
    expect(store.version).toBe(record.version);
    expect(store.dirty).toBe(false);
  });

  it('把冲突明细放进 mergeNotice，而不是只写一句 status', async () => {
    const store = await openThen(() => jsonResponse(mergedRecord(mergeReport())));

    store.commitLabel('a', '我改的甲');
    await store.save();

    const conflicts = store.mergeNotice?.conflicts ?? [];
    expect(conflicts).toHaveLength(1);
    expect(conflicts[0].lost).toBe('我改的甲');
    expect(store.status).toContain('已自动合并');

    store.dismissMergeNotice();
    expect(store.mergeNotice).toBeNull();
  });

  it('没有合并的普通保存不长出 mergeNotice', async () => {
    const plain: MapRecord = {
      id: 'map-1', version: 2, content: sample('改后的'), updated_at: '2026-11-29T10:00:00.000Z',
    };
    const store = await openThen(() => jsonResponse(plain));

    store.commitLabel('root', '改后的');
    const result = await store.save();

    expect(result).toBe('saved');
    expect(store.mergeNotice).toBeNull();
  });

  it('换一张图时旧回执不再挂着', async () => {
    const store = await openThen(() => jsonResponse(mergedRecord(mergeReport())));
    store.commitLabel('a', '我改的甲');
    await store.save();
    expect(store.mergeNotice).not.toBeNull();

    store.newMap();

    expect(store.mergeNotice).toBeNull();
  });

  it('回执出现在界面上：冲突的"谁没了"必须看得见', async () => {
    const wrapper = mount(MergeNotice, { props: { report: mergeReport() } });

    const notice = wrapper.find('[data-test="merge-notice"]');
    expect(notice.exists()).toBe(true);
    expect(notice.text()).toContain('已自动合并');
    const conflicts = wrapper.find('[data-test="merge-conflicts"]');
    expect(conflicts.text()).toContain('同一字段两边都改');
    expect(conflicts.text()).toContain('的 label 两边都改了');
    // 至少一处"对方那一处"的字样要能出现在屏幕上——那是 `lost` 的价值所在。
    expect(conflicts.text()).toContain('对方那一处记在这里');

    await wrapper.find('[data-test="merge-notice-dismiss"]').trigger('click');
    expect(wrapper.emitted('dismiss')).toEqual([[]]);

    wrapper.unmount();
  });

  it('冲突为空时这条仍然出现（用户要知道"合并发生过"），但不画空列表', () => {
    const quiet: MergeReport = { ...mergeReport(), conflicts: [], dropped: 0, applied: 2,
                                  note: '已自动合并：你这次的 2 处改动里 2 处落地。与对方的改动不重叠，两处都在。' };
    const wrapper = mount(MergeNotice, { props: { report: quiet } });

    expect(wrapper.find('[data-test="merge-notice"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="merge-conflicts"]').exists()).toBe(false);
    expect(wrapper.text()).toContain('不重叠');

    wrapper.unmount();
  });
});
