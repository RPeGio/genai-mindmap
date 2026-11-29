/**
 * 协作五环第 ⑤ 环的前端一侧：**收到"这张图变了"之后，画布自己变**。
 *
 * 判据与后端同一条：*我改了，他不用刷新就能看到*。后端那一侧由 `backend/tests/
 * test_live_channel.py` 钉住（帧从哪来、断线怎么补、房间怎么隔离）；这个文件只钉
 * **收到帧之后前端做的判断**，而那几条判断每一条都能错得很难看：
 *
 * 1. 不脏 → 拉一次最新内容换到画布上（这就是"不用刷新"）；
 * 2. **脏 → 绝不换画布**，只提示。换掉等于替用户决定"你手上这几处不要了"，而合并
 *    的入口是保存（第 ③ 环），不是推送；
 * 3. 版本不大于本地 → 什么都不做（自己刚保存的那一帧会回到自己面前）；
 * 4. `hello` 带当前版本 → 断线期间落后的话，重连的第一帧就把差距补上；
 * 5. `deleted` → 说出"被删了"并清空画布，而不是让用户对着一条已经不存在的图编辑。
 */
import { setActivePinia, createPinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { MapChange, MapRecord, MindMapContent, MindNode } from '../src/api/types';
import { useMindMapStore } from '../src/stores/mindmap';

const node = (id: string, label: string): MindNode => ({ id, label, children: [] });

const content = (label: string): MindMapContent => ({
  title: '示例',
  root: { id: 'root', label, children: [node('a', '甲')] },
});

function record(version: number, label = '示例'): MapRecord {
  return {
    id: 'map-1',
    version,
    content: content(label),
    updated_at: '2026-11-29T10:00:00.000Z',
  };
}

function jsonResponse(body: unknown, status = 200): Response {
  return { ok: status >= 200 && status < 300, status, json: async () => body } as unknown as Response;
}

/** 一条能被测试推帧的假 SSE 响应（`readSse` 只用到 `body.getReader()`）。 */
class FakeStream {
  private controller!: ReadableStreamDefaultController<Uint8Array>;
  readonly response: Response;

  constructor() {
    const stream = new ReadableStream<Uint8Array>({
      start: controller => {
        this.controller = controller;
      },
    });
    this.response = {
      ok: true,
      status: 200,
      body: stream,
      json: async () => ({}),
    } as unknown as Response;
  }

  push(change: MapChange): void {
    const frame = `data: ${JSON.stringify(change)}\n\n`;
    this.controller.enqueue(new TextEncoder().encode(frame));
  }

  /** 服务端关掉这条连接（图被删、后端重启、网络断了）。 */
  end(): void {
    this.controller.close();
  }
}

interface Call {
  url: string;
  method: string;
}

let calls: Call[] = [];
let streams: FakeStream[] = [];

/**
 * `GET …/events` 交给一条新的假流（并记下来，测试自己往里推帧），其余请求走 `handler`。
 */
function stubFetch(handler: (call: Call) => Response | Promise<Response>): void {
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
    return handler(call);
  }));
}

const streamCalls = (): Call[] => calls.filter(call => call.url.endsWith('/events'));
const fetchCalls = (): Call[] => calls.filter(call => !call.url.endsWith('/events'));

/** 让点击之后那一串 promise（fetch → reader → 回调 → refetch）跑完。
 *
 * 假时钟只 fake `setTimeout` / `clearTimeout`（`beforeEach` 里那几个），所以推进 0 毫秒
 * 只是把微任务与"0 毫秒的定时器"一起冲干净——正是重连退避要的那个推进方式。 */
async function tick(times = 4): Promise<void> {
  for (let index = 0; index < times; index += 1) {
    await vi.advanceTimersByTimeAsync(0);
  }
}

let server: MapRecord;

async function openMap(version = 1): Promise<ReturnType<typeof useMindMapStore>> {
  server = record(version);
  stubFetch(() => jsonResponse(server));
  const store = useMindMapStore();
  await store.openMap('map-1');
  return store;
}

beforeEach(() => {
  setActivePinia(createPinia());
  // 只 fake 定时器：重连退避要能被推进，而 `Date` / `performance` 保持真实（其余
  // 断言里没有一处依赖它们，fake 它们只会多出一种失败形态）。
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('常驻通道：收到"变了"之后画布自己变', () => {
  it('打开一张图就连上它，首帧 hello 把状态置成 live', async () => {
    const store = await openMap(1);
    store.startLive();
    await tick();

    expect(streamCalls()).toHaveLength(1);
    expect(streamCalls()[0].url).toContain('/mindmaps/map-1/events');
    expect(streamCalls()[0].method).toBe('GET');
    expect(store.liveState).toBe('connecting');

    streams[0].push({ map_id: 'map-1', version: 1, kind: 'hello' });
    await tick();

    expect(store.liveState).toBe('live');
    // hello 的版本与本地一致 → **不**多发一次读。
    expect(fetchCalls()).toHaveLength(1); // 只有 openMap 那一次
    expect(store.status).not.toContain('已同步');
  });

  it('对方保存后（本地不脏）→ 自动拉一次并把画布换成新的', async () => {
    const store = await openMap(1);
    store.startLive();
    await tick();
    streams[0].push({ map_id: 'map-1', version: 1, kind: 'hello' });
    await tick();

    // 服务端已经在第 2 版了：内容是对方改的。
    server = record(2, '对方改的');
    streams[0].push({ map_id: 'map-1', version: 2, kind: 'saved' });
    await tick(6);

    expect(store.version).toBe(2);
    expect((store.content as MindMapContent).root.label).toBe('对方改的');
    expect(store.status).toContain('已同步');
    expect(store.liveSeen).toBe(2);
    // 只拉了那一次：拉完不发第二次（否则每次推送都变成两读一写）。
    expect(fetchCalls()).toHaveLength(2);
  });

  it('本地有未保存改动时**不换画布**，只说出来', async () => {
    const store = await openMap(1);
    store.startLive();
    await tick();
    streams[0].push({ map_id: 'map-1', version: 1, kind: 'hello' });
    await tick();

    store.commitLabel('a', '我正在改的');
    expect(store.dirty).toBe(true);

    server = record(2, '对方改的');
    streams[0].push({ map_id: 'map-1', version: 2, kind: 'saved' });
    await tick(6);

    // 画布还是我这份：对方那一版要等我保存时按第 ③ 环的路径并进来。
    expect((store.content as MindMapContent).root.label).toBe('示例');
    expect(store.version).toBe(1);
    expect(store.status).toContain('另一个人刚保存');
    expect(store.status).toContain('自动合并');
    // **没有**发那次 GET：不发是刻意的，发了也只会拿到一份我们不会用的内容。
    expect(fetchCalls()).toHaveLength(1);
  });

  it('版本不大于本地就什么都不做（自己那次保存的回声）', async () => {
    const store = await openMap(2);
    store.startLive();
    await tick();
    streams[0].push({ map_id: 'map-1', version: 2, kind: 'hello' });
    await tick();

    streams[0].push({ map_id: 'map-1', version: 2, kind: 'saved' });
    await tick(6);
    streams[0].push({ map_id: 'map-1', version: 1, kind: 'saved' });
    await tick(6);

    expect(fetchCalls()).toHaveLength(1);
    expect(store.version).toBe(2);
  });

  it('断线期间错过的改动由重连的第一帧补上（hello 带版本）', async () => {
    const store = await openMap(1);
    store.startLive();
    await tick();
    streams[0].push({ map_id: 'map-1', version: 1, kind: 'hello' });
    await tick();

    // 服务端关掉这条连接（后端重启），期间对方存了两次。
    streams[0].end();
    server = record(3, '断线期间改的');
    await tick();

    expect(store.liveState).toBe('connecting');
    // 退避一秒之后重连：第二条流建立，hello 说"现在第 3 版"。
    await vi.advanceTimersByTimeAsync(1100);
    await tick();

    expect(streams.length).toBe(2);
    streams[1].push({ map_id: 'map-1', version: 3, kind: 'hello' });
    await tick(6);

    expect(store.version).toBe(3);
    expect((store.content as MindMapContent).root.label).toBe('断线期间改的');
    expect(store.liveState).toBe('live');
  });

  it('图被删掉 → 说出来并清空画布，不再重连', async () => {
    const store = await openMap(1);
    store.startLive();
    await tick();
    streams[0].push({ map_id: 'map-1', version: 1, kind: 'hello' });
    await tick();

    streams[0].push({ map_id: 'map-1', version: 0, kind: 'deleted' });
    await tick(6);

    expect(store.mapId).toBeNull();
    expect(store.status).toContain('已被删除');
    expect(store.liveState).toBe('off');
  });

  it('不是当前这张图的帧不会动当前画布', async () => {
    const store = await openMap(1);
    store.startLive();
    await tick();
    streams[0].push({ map_id: 'map-1', version: 1, kind: 'hello' });
    await tick();

    streams[0].push({ map_id: 'map-2', version: 9, kind: 'saved' });
    await tick(6);

    expect(store.version).toBe(1);
    expect(fetchCalls()).toHaveLength(1);
  });

  it('stopLive 之后不再有新连接，且 abort 传下去了', async () => {
    const store = await openMap(1);
    store.startLive();
    await tick();
    const signals = (vi.mocked(fetch).mock.calls as unknown as [string, RequestInit][])
      .filter(([url]) => String(url).endsWith('/events'))
      .map(([, init]) => init.signal as AbortSignal);
    expect(signals).toHaveLength(1);
    expect(signals[0].aborted).toBe(false);

    store.stopLive();
    await tick();

    expect(signals[0].aborted).toBe(true);
    expect(store.liveState).toBe('off');
    expect(streamCalls()).toHaveLength(1);
  });

  it('startLive 幂等：同一张图连调两次不会开出第二条流', async () => {
    const store = await openMap(1);
    store.startLive();
    await tick();
    store.startLive();
    await tick();

    expect(streamCalls()).toHaveLength(1);
  });

  it('换图之后旧连接断开，新图连自己那条', async () => {
    const store = await openMap(1);
    store.startLive();
    await tick();
    expect(streamCalls()).toHaveLength(1);

    server = { ...record(1), id: 'map-2' };
    await store.openMap('map-2');
    store.startLive();
    await tick();

    expect(streamCalls()).toHaveLength(2);
    expect(streamCalls()[1].url).toContain('/mindmaps/map-2/events');
  });
});
