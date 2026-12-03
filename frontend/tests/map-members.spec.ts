import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { MapMembers } from '../src/api/types';
import MapMembersPanel from '../src/components/MapMembers.vue';
import { useMindMapStore } from '../src/stores/mindmap';

/**
 * 成员面板（协作五环的第 ② 环的全部界面）。
 *
 * 这块界面背后是一条**权限判据**，所以这里盯的不是样式，是四件会悄悄变成越权或
 * 静默失效的事：
 *
 *  1. **收起时不发请求**。抽屉里已经有四块自发请求的区块，多一块"一挂载就问后端"
 *     会让打开任何一张图都多一次往返——而这一块的数据（谁能改）默认不需要。
 *  2. **按钮不是判据**。`write` 成员不许看到"收回"与授权表单；但即便看到，点下去
 *     服务端也会 403。这条用例只钉前一半（少画一个必然失败的按钮）。
 *  3. **授权回来就用响应重画**，不再补一次 GET：补的那次会读到别人的改动，于是名单与
 *     刚做的操作对不上。
 *  4. **创建者那一项收不回来**（`is_owner`），而它也要显示在名单里——它是"谁能管"的
 *     唯一一处真相。
 */

const OWNER = 'user:owner-uuid';
const WRITER = 'user:writer-uuid';

/** 一份名单：创建者 + 一个 write 成员。 */
function roster(role: 'write' | 'manage'): MapMembers {
  return {
    map_id: 'm1',
    owner: OWNER,
    owner_name: 'alice',
    members: [
      { owner_id: OWNER, role: 'manage', name: 'alice', is_owner: true, is_me: false,
        created_at: null },
      { owner_id: WRITER, role, name: 'bob', is_owner: false, is_me: true,
        created_at: '2026-11-30T10:00:00.000Z' },
    ],
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

interface Calls {
  get: number;
  post: Array<{ url: string; body: unknown }>;
  del: string[];
}

function stubFetch(reply: MapMembers) {
  const calls: Calls = { get: 0, post: [], del: [] };
  let current = reply;
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/health')) return json({ status: 'ok', version: 'test' });
    const method = init?.method ?? 'GET';
    if (method === 'GET') {
      calls.get += 1;
      return json(current);
    }
    if (method === 'POST') {
      calls.post.push({ url, body: JSON.parse(String(init?.body ?? '{}')) });
      // 服务端回"改完之后"的整份名单：这里模拟成多了一个 carol。
      current = {
        ...current,
        members: [
          ...current.members,
          { owner_id: 'user:carol-uuid', role: 'read', name: 'carol', is_owner: false,
            is_me: false, created_at: '2026-11-30T11:00:00.000Z' },
        ],
      };
      return json(current);
    }
    calls.del.push(url);
    current = { ...current, members: current.members.filter(item => !url.endsWith(item.owner_id.replace(':', '%3A'))) };
    return json(current);
  });
  vi.stubGlobal('fetch', mock);
  return calls;
}

const wrappers: VueWrapper[] = [];

function mountPanel(mapId: string | null = 'm1'): { wrapper: VueWrapper; store: ReturnType<typeof useMindMapStore> } {
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useMindMapStore();
  store.mapId = mapId;
  const wrapper = mount(MapMembersPanel, { global: { plugins: [pinia] } });
  wrappers.push(wrapper);
  return { wrapper, store };
}

beforeEach(() => {
  setActivePinia(createPinia());
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.unstubAllGlobals();
});

describe('成员面板', () => {
  it('收起时不发请求', async () => {
    const calls = stubFetch(roster('manage'));
    mountPanel();
    await flushPromises();
    expect(calls.get).toBe(0);
  });

  it('展开后才读名单，创建者与"你"各有一处标记', async () => {
    const calls = stubFetch(roster('write'));
    const { wrapper } = mountPanel();

    await wrapper.get('[data-test="members-toggle"]').trigger('click');
    await flushPromises();

    expect(calls.get).toBe(1);
    const rows = wrapper.findAll('[data-test="members-row"]');
    expect(rows).toHaveLength(2);
    expect(rows[0].text()).toContain('创建者');
    expect(rows[1].text()).toContain('你');
    expect(rows[1].get('[data-test="members-role"]').text()).toBe('可写');
  });

  it('write 成员看不到授权表单与收回按钮', async () => {
    stubFetch(roster('write'));
    const { wrapper } = mountPanel();

    await wrapper.get('[data-test="members-toggle"]').trigger('click');
    await flushPromises();

    expect(wrapper.find('[data-test="members-form"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="members-revoke"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="members-readonly"]').exists()).toBe(true);
  });

  it('manage 成员能授权，且用响应直接重画（不再补一次 GET）', async () => {
    const calls = stubFetch(roster('manage'));
    const { wrapper } = mountPanel();

    await wrapper.get('[data-test="members-toggle"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-test="members-username"]').setValue('carol');
    await wrapper.get('[data-test="members-role-select"]').setValue('read');
    await wrapper.get('[data-test="members-form"]').trigger('submit');
    await flushPromises();

    expect(calls.post).toHaveLength(1);
    expect(calls.post[0].body).toEqual({ username: 'carol', role: 'read' });
    expect(calls.get).toBe(1);
    expect(wrapper.findAll('[data-test="members-row"]')).toHaveLength(3);
    expect(wrapper.get('[data-test="members-username"]').element).toHaveProperty('value', '');
  });

  it('创建者那一项没有收回按钮，成员那一项有', async () => {
    stubFetch(roster('manage'));
    const { wrapper } = mountPanel();

    await wrapper.get('[data-test="members-toggle"]').trigger('click');
    await flushPromises();

    const rows = wrapper.findAll('[data-test="members-row"]');
    expect(rows[0].find('[data-test="members-revoke"]').exists()).toBe(false);
    expect(rows[1].find('[data-test="members-revoke"]').exists()).toBe(true);
  });

  it('收回按 owner 串发 DELETE（冒号要被转义），名单少一行', async () => {
    const calls = stubFetch(roster('manage'));
    const { wrapper } = mountPanel();

    await wrapper.get('[data-test="members-toggle"]').trigger('click');
    await flushPromises();
    await wrapper.findAll('[data-test="members-row"]')[1]
      .get('[data-test="members-revoke"]').trigger('click');
    await flushPromises();

    expect(calls.del).toHaveLength(1);
    expect(calls.del[0]).toContain('/mindmaps/m1/members/user%3Awriter-uuid');
    expect(wrapper.findAll('[data-test="members-row"]')).toHaveLength(1);
  });

  it('没保存过的图不发请求，只说一句"保存后才能授权"', async () => {
    const calls = stubFetch(roster('manage'));
    const { wrapper } = mountPanel(null);

    await wrapper.get('[data-test="members-toggle"]').trigger('click');
    await flushPromises();

    expect(calls.get).toBe(0);
    expect(wrapper.find('[data-test="members-unsaved"]').exists()).toBe(true);
  });

  /**
   * 本机导图（`local-` id）是**另一种**"没有服务端记录"，不能与未保存共用一句话。
   *
   * 用户反馈：游客保存的图在右抽屉里四块全是红字「导图不存在」——那些请求拿本机 id
   * 去问服务端，答回来就是 404。所以这里钉两件事：**一个请求都不发**，以及那句话
   * 说的是"本机图不参与授权"，不是"还没保存"（后者会让用户以为点了保存就好了）。
   */
  it('本机导图不发请求，也不说"还没保存"', async () => {
    const calls = stubFetch(roster('manage'));
    const { wrapper } = mountPanel('local-0f3c9a');

    await wrapper.get('[data-test="members-toggle"]').trigger('click');
    await flushPromises();

    expect(calls.get).toBe(0);
    const note = wrapper.get('[data-test="members-unsaved"]');
    expect(note.text()).toBe('本机导图不参与成员授权。保存到账号后才可以。');
    expect(note.text()).not.toContain('这张图还没保存过');
    // 授权表单与名单都不该出现：它们读的是服务端那份名单。
    expect(wrapper.find('[data-test="members-form"]').exists()).toBe(false);
  });
});
