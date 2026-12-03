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
 *
 * ## 这套用例**不用假时钟**，而这正是它第二次才写对的原因
 *
 * 第一版用 `vi.useFakeTimers` 推退避定时器，本地 3/3 绿、CI 红在 `app.spec.ts`。
 * 根因不在断言，在产品：**退避定时器当时是 store 实例级的**，组件不卸载就没人取消它，
 * 于是它在**下一段用例**里复活并发了一条 `/api/mindmaps/m1/events`（1 秒退避跨过了
 * 用例边界——CI 的 jsdom 挂载比本机慢一倍，一条用例就够慢过 1 秒）。
 *
 * 所以现在两件事一起改：退避状态提到**模块级**（`stores/mindmap.ts` 顶部那段注释），
 * 且每个 store 实例创建时先 `stopLive()` 清掉上一段；而这里的等待一律用
 * **真实时间 + 条件轮询**（`waitFor`），不用"推进 N 毫秒"去猜时序。最后一条用例
 * 就是那个缺陷的回归。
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
/**
 * 数"拉**内容**"的请求。
 *
 * 两类要排除，各有理由：
 *   - `/events`：常驻通道，单列在 `streamCalls` 里；
 *   - `/conflicts`：**另一条读路径**（`docs/SCOPE.md` §3.1.9 的受众查询，打开图与收到
 *     `saved` 帧时各拉一次）。它不是"多拉了一次那棵树"，所以不该算进这几条断言。
 *
 * 下面那些 `toHaveLength(1)` / `(2)` 钉的是**版本没变就不重新 `GET` 那棵树**。把
 * `/conflicts` 算进去会让它们变成"数所有请求"，那时一条真实的多余内容请求会被一个
 * 合法的冲突查询掩盖过去——而它们本来就是用来抓那件事的。
 */
const fetchCalls = (): Call[] =>
  calls.filter(call => !call.url.endsWith('/events') && !call.url.includes('/conflicts'));

const sleep = (ms: number): Promise<void> => new Promise(resolve => setTimeout(resolve, ms));

/**
 * 等到条件成立。**真实时间轮询**，不用假时钟推进——
 * "推进 N 毫秒"钉的是时序，而时序在更慢的机器上就不是那样（CI 那条红就是）。
 */
async function waitFor(predicate: () => boolean, label: string, timeoutMs = 4000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (!predicate()) {
    if (Date.now() > deadline) throw new Error(`等待超时：${label}`);
    await sleep(5);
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
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('常驻通道：收到"变了"之后画布自己变', () => {
  it('打开一张图就连上它，首帧 hello 把状态置成 live', async () => {
    const store = await openMap(1);
    store.startLive();
    await waitFor(() => streamCalls().length === 1, '建立第一条流');

    expect(streamCalls()[0].url).toContain('/mindmaps/map-1/events');
    expect(streamCalls()[0].method).toBe('GET');
    expect(store.liveState).toBe('connecting');

    streams[0].push({ map_id: 'map-1', version: 1, kind: 'hello' });
    await waitFor(() => store.liveState === 'live', 'hello 之后置 live');

    // hello 的版本与本地一致 → **不**多发一次读（只有 openMap 那一次）。
    await sleep(40);
    expect(fetchCalls()).toHaveLength(1);
    expect(store.status).not.toContain('已同步');
  });

  it('对方保存后（本地不脏）→ 自动拉一次并把画布换成新的', async () => {
    const store = await openMap(1);
    store.startLive();
    await waitFor(() => streamCalls().length === 1, '建立第一条流');
    streams[0].push({ map_id: 'map-1', version: 1, kind: 'hello' });
    await waitFor(() => store.liveState === 'live', 'hello');

    // 服务端已经在第 2 版了：内容是对方改的。
    server = record(2, '对方改的');
    streams[0].push({ map_id: 'map-1', version: 2, kind: 'saved' });
    await waitFor(() => store.version === 2, '收到 saved 后同步');

    expect((store.content as MindMapContent).root.label).toBe('对方改的');
    expect(store.status).toContain('已同步');
    expect(store.liveSeen).toBe(2);
    // 只拉了那一次：拉完不发第二次（否则每次推送都变成两读一写）。
    await sleep(40);
    expect(fetchCalls()).toHaveLength(2);
  });

  it('本地有未保存改动时**不换画布**，只说出来', async () => {
    const store = await openMap(1);
    store.startLive();
    await waitFor(() => streamCalls().length === 1, '建立第一条流');
    streams[0].push({ map_id: 'map-1', version: 1, kind: 'hello' });
    await waitFor(() => store.liveState === 'live', 'hello');

    store.commitLabel('a', '我正在改的');
    expect(store.dirty).toBe(true);

    server = record(2, '对方改的');
    streams[0].push({ map_id: 'map-1', version: 2, kind: 'saved' });
    await waitFor(() => store.status.includes('另一个人刚保存'), '提示对方保存过');

    // 画布还是我这份：对方那一版要等我保存时按第 ③ 环的路径并进来。
    expect((store.content as MindMapContent).root.label).toBe('示例');
    expect(store.version).toBe(1);
    expect(store.status).toContain('自动合并');
    // **没有**发那次 GET：发了也只会拿到一份我们不会用的内容。
    expect(fetchCalls()).toHaveLength(1);
  });

  it('版本不大于本地就什么都不做（自己那次保存的回声）', async () => {
    const store = await openMap(2);
    store.startLive();
    await waitFor(() => streamCalls().length === 1, '建立第一条流');
    streams[0].push({ map_id: 'map-1', version: 2, kind: 'hello' });
    await waitFor(() => store.liveState === 'live', 'hello');

    streams[0].push({ map_id: 'map-1', version: 2, kind: 'saved' });
    streams[0].push({ map_id: 'map-1', version: 1, kind: 'saved' });
    await sleep(80);

    expect(fetchCalls()).toHaveLength(1);
    expect(store.version).toBe(2);
  });

  it('断线期间错过的改动由重连的第一帧补上（hello 带版本）', async () => {
    const store = await openMap(1);
    store.startLive();
    await waitFor(() => streamCalls().length === 1, '建立第一条流');
    streams[0].push({ map_id: 'map-1', version: 1, kind: 'hello' });
    await waitFor(() => store.liveState === 'live', 'hello');

    // 服务端关掉这条连接（后端重启），期间对方存了两次。
    streams[0].end();
    server = record(3, '断线期间改的');
    await waitFor(() => store.liveState === 'connecting', '进入重连等待');

    // 第一次退避是 1 秒：**真实等待**，不用假时钟推进（那条路在 CI 上骗过人）。
    await waitFor(() => streams.length === 2, '退避之后重连', 4000);
    streams[1].push({ map_id: 'map-1', version: 3, kind: 'hello' });
    await waitFor(() => store.version === 3, 'hello 补齐落后');

    expect((store.content as MindMapContent).root.label).toBe('断线期间改的');
    expect(store.liveState).toBe('live');
  });

  it('图被删掉 → 说出来并清空画布，不再重连', async () => {
    const store = await openMap(1);
    store.startLive();
    await waitFor(() => streamCalls().length === 1, '建立第一条流');
    streams[0].push({ map_id: 'map-1', version: 1, kind: 'hello' });
    await waitFor(() => store.liveState === 'live', 'hello');

    streams[0].push({ map_id: 'map-1', version: 0, kind: 'deleted' });
    await waitFor(() => store.mapId === null, 'deleted 之后清空画布');

    expect(store.status).toContain('已被删除');
    expect(store.liveState).toBe('off');
    // 不再重连：删掉的图没有"以后会变"。
    await sleep(1200);
    expect(streamCalls()).toHaveLength(1);
  });

  it('不是当前这张图的帧不会动当前画布', async () => {
    const store = await openMap(1);
    store.startLive();
    await waitFor(() => streamCalls().length === 1, '建立第一条流');
    streams[0].push({ map_id: 'map-1', version: 1, kind: 'hello' });
    await waitFor(() => store.liveState === 'live', 'hello');

    streams[0].push({ map_id: 'map-2', version: 9, kind: 'saved' });
    await sleep(60);

    expect(store.version).toBe(1);
    expect(fetchCalls()).toHaveLength(1);
  });

  it('stopLive 之后不再有新连接，且 abort 传下去了', async () => {
    const store = await openMap(1);
    store.startLive();
    await waitFor(() => streamCalls().length === 1, '建立第一条流');
    const signals = (vi.mocked(fetch).mock.calls as unknown as [string, RequestInit][])
      .filter(([url]) => String(url).endsWith('/events'))
      .map(([, init]) => init.signal as AbortSignal);
    expect(signals).toHaveLength(1);
    expect(signals[0].aborted).toBe(false);

    store.stopLive();
    await sleep(20);

    expect(signals[0].aborted).toBe(true);
    expect(store.liveState).toBe('off');
    await sleep(150);
    expect(streamCalls()).toHaveLength(1);
  });

  it('startLive 幂等：同一张图连调两次不会开出第二条流', async () => {
    const store = await openMap(1);
    store.startLive();
    await waitFor(() => streamCalls().length === 1, '建立第一条流');
    store.startLive();
    await sleep(60);

    expect(streamCalls()).toHaveLength(1);
  });

  it('换图之后旧连接断开，新图连自己那条', async () => {
    const store = await openMap(1);
    store.startLive();
    await waitFor(() => streamCalls().length === 1, '建立第一条流');

    server = { ...record(1), id: 'map-2' };
    await store.openMap('map-2');
    store.startLive();
    await waitFor(() => streamCalls().length === 2, '新图连上');

    expect(streamCalls()[1].url).toContain('/mindmaps/map-2/events');
  });

  it('★ 换一个 store 实例之后，上一实例的退避定时器不会再发请求（CI 那条红的回归）', async () => {
    const first = await openMap(1);
    first.startLive();
    await waitFor(() => streamCalls().length === 1, '建立第一条流');
    // 服务端关掉这条流 → 排一次 1 秒的退避。
    streams[0].end();
    await waitFor(() => first.liveState === 'connecting', '进入重连等待');

    // 模拟"页面被换掉"：新 pinia + 新 store，**故意不调 stopLive**（组件没卸载那种情形）。
    // 修之前：上一实例的定时器在 1 秒后复活，用**新的** fetch 发一条 `/map-1/events`，
    // 而那一刻这一页看的是别的图（或者根本没打开图）——CI 上那条红就是这个形状。
    setActivePinia(createPinia());
    const second = useMindMapStore();
    const callsAtBirth = calls.length;

    await sleep(1300);

    expect(streamCalls()).toHaveLength(1);
    expect(calls.length).toBe(callsAtBirth);
    expect(second.liveState).toBe('off');
    second.stopLive();
  });

  it('退避公式是纯函数且封顶（时序不进用例，公式进）', () => {
    const store = useMindMapStore();
    expect([1, 2, 3, 4, 5, 9].map(attempt => store.liveRetryDelay(attempt)))
      .toEqual([1000, 2000, 4000, 8000, 15000, 15000]);
  });
});
