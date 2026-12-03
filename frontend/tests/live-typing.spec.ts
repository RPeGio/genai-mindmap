/**
 * **★ "B 正在打字时 A 保存"**：协作里唯一一处会直接伤到人的地方。
 *
 * ## 为什么单独一个文件
 *
 * `live-channel.spec.ts` 钉的是"收到帧之后前端做的五个判断"，其中第二条是
 * **本地脏 → 绝不换画布**。那条判据用的是 `dirty`——而 `dirty` 的定义是"本地树与
 * 服务端树不同"，它**不包含"用户正在输入框里打字"**：
 *
 *   - 用户按 F2 / 双击进入编辑，`draft` 是 `MindNode.vue` 的局部 ref；
 *   - 他打了十个字，**还没按回车** → `content` 没变 → `dirty === false`；
 *   - 这时对方保存，帧到达 → `onLiveChange` 认为"本地不脏"，走 `syncFromChannel()`
 *     → `loadMap()` 把 `editingId` 置 `null`、整棵树换掉。
 *
 * 结果是：输入框消失（`v-if="editing"`），`draft` 没有被 `finish()` 提交过
 * （`editing` 变 false 不会触发 `commit`，见 `MindNode.vue` 的两个 watcher），而
 * 那十个字**不在撤销栈里、不在 `content` 里、也没有一句提示**。
 *
 * 这就是"静默丢失"在**界面层**的形态——服务端的 `merge.conflicts` 管不到它：
 * 那份内容从来没提交过，服务端根本不知道它存在。
 *
 * ## 判据
 *
 *     别人保存时，我正在输入的东西不能消失；而且要有一句话说清"现在为什么没同步"。
 *
 * 只提示"对方保存了"不够：输入框照旧被卸载、字照旧丢，提示只会变成"刚才那次丢
 * 你知道吗"。
 */
import { mount } from '@vue/test-utils';
import { setActivePinia, createPinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import MindNode from '../src/canvas/MindNode.vue';
import type {
  MapChange, MapRecord, MindMapContent, MindNode as MindNodeShape,
} from '../src/api/types';
import { useMindMapStore, type MindNodeData } from '../src/stores/mindmap';

/** 树形状的那一份记录：`MapRecord.content` 是三种形状的联合，这一组只碰树。 */
type TreeRecord = Omit<MapRecord, 'content'> & { content: MindMapContent };

const node = (id: string, label: string): MindNodeShape => ({ id, label, children: [] });

function content(label = '示例'): MindMapContent {
  return { title: '示例', root: { id: 'root', label, children: [node('a', '甲'), node('b', '乙')] } };
}

function record(version: number, aLabel = '甲'): TreeRecord {
  const body = content();
  body.root.children = [node('a', aLabel), node('b', '乙')];
  return { id: 'map-1', version, content: body, updated_at: '2026-11-30T10:00:00.000Z' };
}

function jsonResponse(body: unknown, status = 200): Response {
  return { ok: status >= 200 && status < 300, status, json: async () => body } as unknown as Response;
}

class FakeStream {
  private controller!: ReadableStreamDefaultController<Uint8Array>;
  readonly response: Response;

  constructor() {
    const stream = new ReadableStream<Uint8Array>({
      start: controller => {
        this.controller = controller;
      },
    });
    this.response = { ok: true, status: 200, body: stream, json: async () => ({}) } as unknown as Response;
  }

  push(change: MapChange): void {
    this.controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(change)}\n\n`));
  }
}

interface Call { url: string; method: string }

let calls: Call[] = [];
let streams: FakeStream[] = [];
let server: TreeRecord;

function stubFetch(): void {
  calls = [];
  streams = [];
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const call: Call = { url: String(input), method: init?.method ?? 'GET' };
    calls.push(call);
    if (call.url.endsWith('/events')) {
      const stream = new FakeStream();
      streams.push(stream);
      return stream.response;
    }
    return jsonResponse(server);
  }));
}

const sleep = (ms: number): Promise<void> => new Promise(resolve => setTimeout(resolve, ms));

async function waitFor(predicate: () => boolean, label: string, timeoutMs = 4000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (!predicate()) {
    if (Date.now() > deadline) throw new Error(`等待超时：${label}`);
    await sleep(5);
  }
}

async function openLive(version = 1): Promise<ReturnType<typeof useMindMapStore>> {
  stubFetch();
  server = record(version);
  const store = useMindMapStore();
  await store.openMap('map-1');
  store.startLive();
  await waitFor(() => streams.length === 1, '建立流');
  streams[0].push({ map_id: 'map-1', version, kind: 'hello' });
  await waitFor(() => store.liveState === 'live', 'hello');
  return store;
}

const labelOf = (store: ReturnType<typeof useMindMapStore>, id: string): string | null => {
  const tree = store.content as MindMapContent | null;
  return tree?.root.children.find(child => child.id === id)?.label ?? null;
};

beforeEach(() => {
  setActivePinia(createPinia());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('★ B 正在打字时 A 保存', () => {
  it('正在输入的那个节点不会因为对方保存而失去编辑态', async () => {
    const store = await openLive(1);
    store.beginEdit('a');
    expect(store.editingId).toBe('a');

    // A 改了**另一个**节点并保存：B 正在编辑的 a 没被碰。
    server = record(2, '甲');
    server.content.root.children[1] = node('b', '乙（A 改的）');
    streams[0].push({ map_id: 'map-1', version: 2, kind: 'saved' });
    await sleep(200);

    // 输入框必须还开着：否则 B 打的字既没提交、也没人告诉他。
    expect(store.editingId).toBe('a');
  });

  it('对方保存时，我正在编辑的那个节点必须给出一句指名道姓的提示', async () => {
    const store = await openLive(1);
    store.beginEdit('a');

    // A 改的正是 B 正在编辑的 a。
    server = record(2, 'A 改的甲');
    streams[0].push({ map_id: 'map-1', version: 2, kind: 'saved' });
    await sleep(200);

    expect(store.editingId).toBe('a');
    expect(store.status).toContain('甲');
    expect(store.status).toMatch(/正在编辑|编辑中/);
    // 画布**没有**换成 A 那一版：B 手上那个输入框还在，字还在。
    expect(labelOf(store, 'a')).toBe('甲');
  });

  it('编辑结束之后，被推迟的那一次同步自己补上', async () => {
    const store = await openLive(1);
    store.beginEdit('a');
    server = record(2, '甲');
    server.content.root.children[1] = node('b', '乙（A 改的）');
    streams[0].push({ map_id: 'map-1', version: 2, kind: 'saved' });
    await sleep(150);
    expect(store.version).toBe(1);

    store.endEdit();
    await waitFor(() => store.version === 2, '编辑结束之后补同步', 4000);
    expect(labelOf(store, 'b')).toBe('乙（A 改的）');
  });

  it('延迟同步不会漏掉中间那几帧：版本最终停在最新', async () => {
    const store = await openLive(1);
    store.beginEdit('a');
    server = record(2, '甲');
    streams[0].push({ map_id: 'map-1', version: 2, kind: 'saved' });
    await sleep(120);
    server = record(3, '甲');
    server.content.root.children[1] = node('b', '乙（第三版）');
    streams[0].push({ map_id: 'map-1', version: 3, kind: 'saved' });
    await sleep(120);
    expect(store.version).toBe(1);

    store.endEdit();
    await waitFor(() => store.version === 3, '补齐到最新版本', 4000);
    expect(labelOf(store, 'b')).toBe('乙（第三版）');
  });

  it('★ 组件层：编辑框被关掉时，输入框里那十个字不会进 content（现状的证据）', async () => {
    const data: MindNodeData = {
      label: '甲', body: '甲', fullLabel: '甲', depth: 1, out: ['right'], in: ['left'], refs: 0,
    };
    const wrapper = mount(MindNode, {
      props: { id: 'a', data, editing: true },
      global: { stubs: { Handle: true } },
      attachTo: document.body,
    });
    const input = wrapper.get('input');
    await input.setValue('我正在打的十个字');

    // 父组件把 `editing` 关掉（`loadMap` 里的 `editingId = null` 就是这个动作）。
    await wrapper.setProps({ editing: false });

    // 没有 commit、也没有 cancel：`finish()` 只在回车/Esc/Tab/blur 里被调用，
    // 而 `v-if` 卸载 input 不会派发 blur（jsdom 与浏览器都一样）。
    expect(wrapper.emitted('commit')).toBeUndefined();
    expect(wrapper.emitted('cancel')).toBeUndefined();
    expect(wrapper.find('input').exists()).toBe(false);

    // 再次进入编辑时，草稿被重置成节点的当前标题——那十个字彻底消失。
    await wrapper.setProps({ editing: true });
    expect((wrapper.get('input').element as HTMLInputElement).value).toBe('甲');
    wrapper.unmount();
  });
});
