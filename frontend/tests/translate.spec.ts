import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia, type Pinia } from 'pinia';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, nextTick } from 'vue';

import type {
  MindMapContent,
  NodeTranslation,
  TargetLang,
  TranslateFrame,
  TranslateReport,
  TranslationView,
} from '../src/api/types';
import MindNode from '../src/canvas/MindNode.vue';
import {
  nodeLabelView,
  provideNodeTranslation,
  showTranslatedLabels,
  TRANSLATED_TITLE_CHARS,
  type NodeTranslationSource,
} from '../src/canvas/node-translation';
import MapTranslate from '../src/components/MapTranslate.vue';
import { useMindMapStore, type MindNodeData } from '../src/stores/mindmap';

/**
 * 多语言译文的接线（`backend/app/translate/router.py` 五条端点 → 界面）。
 *
 * 这里盯的不是样式，是**三条后端设计决定的硬约束**有没有在接线的过程中被磨掉：
 *
 *  1. 译文**不进 `content`**。后端把译文放在独立表，因为 `Node` 参与第 ③ 环的三方
 *     合并；前端一旦把译文写进节点，`snapshot()`（撤销栈）、`save()`（保存体）、
 *     `diffEdits`（改动账本）会同时被污染——而症状只是"切一下语言，撤销栈多一步"。
 *  2. `stale` **只认后端**。它是读时算的（`source_hash` 与当前源文案比一次），落库的
 *     只有指纹；前端自己推导就等于造出第二个判据。所以那条"原文与译文明显不同、
 *     后端却说没过期"的样本必须原样显示成没过期。
 *  3. 切换语言**不重算布局**。坐标是共享状态（协作第 ④ 环）；只换 label，结构不变。
 *     用引用相等钉它——`layout` / `nodes` 重算了就换对象。
 *
 * 另加两条界面的：浮层上**只有一个「翻译」按钮**（其余三个动作被自动化或删掉，判据在
 * `components/MapTranslate.vue` 的文件头），以及**逐条呈现**——流里每来一帧 `batch`，
 * 那几条就进译文表，**不等整条流结束**。
 */

const CONTENT: MindMapContent = {
  title: '测试图',
  root: {
    id: 'n1',
    label: '中心主题',
    children: [{ id: 'n2', label: '分支一', children: [] }],
  },
};

function node(patch: Partial<NodeTranslation> & { node_id: string; label: string }): NodeTranslation {
  return {
    detail: null,
    source_hash: 'h',
    stale: false,
    source_lang: 'zh',
    confidence: 0.9,
    updated_at: '2026-11-30T00:00:00.000Z',
    ...patch,
  };
}

/**
 * 两条样本，第二条是"原文已改"，第一条是**故意设的反例**：
 *
 *   - `n1` 的原文是「中心主题」，译文是 `Central Topic`（看起来"完全对不上"），
 *     但后端说 `stale: false`。前端不许自己判它过期——这就是约束 ②的探针。
 *   - `n2` 的原文与译文**一模一样**（「分支一」），后端说 `stale: true`。前端也不许
 *     因为"看起来一样"就把它判成没过期。
 */
const NODES: NodeTranslation[] = [
  node({ node_id: 'n1', label: 'Central Topic', stale: false }),
  node({ node_id: 'n2', label: '分支一', stale: true }),
];

function viewOf(lang: TargetLang): TranslationView {
  return {
    map_id: 'm1',
    map_version: 4,
    lang,
    lang_label: lang === 'ja' ? '日语' : '英语',
    nodes: NODES,
    // 四个数**故意与 `nodes` 对不上**（80/63/17/7 而 nodes 只有 2 条）：界面要显示的是
    // 后端算的那份全局读数，不是眼前这一屏。任何"自己数一遍"的实现都会在这里露馅。
    total: 80,
    translated: 63,
    stale: 17,
    missing: 7,
    glossary_terms: 3,
  };
}

function reportOf(lang: TargetLang, patch: Partial<TranslateReport> = {}): TranslateReport {
  return {
    map_id: 'm1',
    lang,
    lang_label: lang === 'ja' ? '日语' : '英语',
    translated: 1,
    skipped: 79,
    considered: 80,
    glossary_used: 0,
    glossary_missed: [],
    rewritten_tokens: [],
    detail_deferred: 0,
    failures: [],
    batches: 1,
    calls: 1,
    retries: 0,
    ...patch,
  };
}

function frameOf(patch: Partial<TranslateFrame> & { type: TranslateFrame['type'] }): TranslateFrame {
  return {
    seq: 1,
    map_id: 'm1',
    lang: 'en',
    lang_label: '英语',
    total: 80,
    considered: 80,
    skipped: 0,
    done: 0,
    stale: 0,
    missing: 0,
    items: [],
    retries: 0,
    message: '',
    ...patch,
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

/**
 * 一条**可控的** SSE 响应：用例自己决定什么时候推下一帧。
 *
 * 这是"逐条呈现"唯一钉得住的方式——把整条流一次性包好再断言，只能证明"最后全好了"，
 * 而这一轮改的恰恰是"中途就已经在好了"。
 */
function controlledStream() {
  let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
  const stream = new ReadableStream<Uint8Array>({
    start(ctrl) { controller = ctrl; },
  });
  const encoder = new TextEncoder();
  return {
    response: new Response(stream, {
      status: 200,
      headers: { 'content-type': 'text/event-stream' },
    }),
    push(frame: TranslateFrame) {
      controller?.enqueue(encoder.encode(`data: ${JSON.stringify(frame)}\n\n`));
    },
    close() { controller?.close(); },
  };
}

interface Calls {
  loads: TargetLang[];
  streams: Array<{ url: string; body: Record<string, unknown> }>;
  saves: number;
  langs: number;
}

interface StubOptions {
  /** 这条流由用例推：`handle` 拿到推帧的把手。 */
  stream?: (handle: ReturnType<typeof controlledStream>) => void | Promise<void>;
}

function stubFetch(options: StubOptions = {}): Calls {
  const calls: Calls = { loads: [], streams: [], saves: 0, langs: 0 };
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? 'GET').toUpperCase();
    if (url.includes('/languages')) {
      calls.langs += 1;
      return json([
        { node_id: 'n1', lang: 'zh', script: 'han', confidence: 0.9, alternatives: [] },
      ]);
    }
    if (url.includes('/translations/stream')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      calls.streams.push({ url, body });
      const handle = controlledStream();
      await options.stream?.(handle);
      return handle.response;
    }
    if (url.includes('/translations')) {
      const lang = new URL(url, 'http://local').searchParams.get('lang') as TargetLang;
      calls.loads.push(lang);
      return json(viewOf(lang));
    }
    if (url.startsWith('/api/mindmaps') && method === 'PUT') {
      calls.saves += 1;
      return json({
        id: 'm1', version: 5, updated_at: '2026-11-30T00:00:00.000Z',
        content: CONTENT, merge: null,
      });
    }
    if (url.includes('/health')) return json({ status: 'ok', version: 'test' });
    return json({});
  });
  vi.stubGlobal('fetch', mock);
  return calls;
}

const wrappers: VueWrapper[] = [];

/**
 * 一个用例一份 pinia：组件与用例必须**看同一个 store 实例**，否则 UI 读到的是一份
 * 空状态（`map-members.spec.ts` 的 `mountPanel` 是同一个套路）。
 */
function setupStore(options: StubOptions & { mapId?: string } = {}): {
  store: ReturnType<typeof useMindMapStore>;
  calls: Calls;
  pinia: Pinia;
} {
  const calls = stubFetch(options);
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useMindMapStore();
  // `mapId` 是给"本机图"那一档用的（`local-…`）：默认 `m1` 是服务端的图。
  store.loadMap(CONTENT, { id: options.mapId ?? 'm1', version: 4, updated_at: '2026-11-30T00:00:00.000Z' });
  return { store, calls, pinia };
}

/** 浮层只在打开时挂载（`v-if`），所以这里挂它就是"用户点开了翻译"。 */
function mountPanel(pinia: Pinia): VueWrapper {
  const wrapper = mount(MapTranslate, { global: { plugins: [pinia] } });
  wrappers.push(wrapper);
  return wrapper;
}

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.unstubAllGlobals();
  showTranslatedLabels.value = false;
});

describe('译文状态：不碰 content、不缓存 stale、不重算布局', () => {
  it('拉译文与切语言都不改 content / 撤销栈 / 脏标记 / 改动账本', async () => {
    const { store } = setupStore();
    const before = JSON.stringify(store.content);
    const revision = store.clientRevision;

    await store.loadTranslations('en');
    await store.loadTranslations('ja');

    expect(store.translationLang).toBe('ja');
    expect(store.translations.size).toBe(2);
    // 内容一个字节都没动，节点对象上也没有多出任何字段。
    expect(JSON.stringify(store.content)).toBe(before);
    expect(store.content?.root).not.toHaveProperty('translations');
    expect(store.dirty).toBe(false);
    expect(store.clientRevision).toBe(revision);
    expect(store.undoDepth).toBe(0);
    expect(store.pendingEdits).toHaveLength(0);
  });

  it('切换语言时 layout / nodes / flatNodes 的引用一个都不变（没重算）', async () => {
    const { store } = setupStore();
    await store.loadTranslations('en');

    // 先读一次，让 computed 算出来并缓存。
    const layout = store.layout;
    const nodes = store.nodes;
    const flat = store.flatNodes;

    await store.loadTranslations('ja');

    expect(store.layout).toBe(layout);
    expect(store.nodes).toBe(nodes);
    expect(store.flatNodes).toBe(flat);
  });

  it('**流式逐条 patch 同样不重算布局**：坐标是共享状态，切语言不动它', async () => {
    const handle: { push: (frame: TranslateFrame) => void; close: () => void }[] = [];
    const { store } = setupStore({
      stream: h => { handle.push(h); },
    });
    const layout = store.layout;
    const nodes = store.nodes;
    const flat = store.flatNodes;

    const running = store.translateStreaming({ lang: 'en' });
    await flushPromises();

    handle[0].push(frameOf({ type: 'start' }));
    handle[0].push(frameOf({
      type: 'batch', seq: 2, done: 1,
      items: [{ node_id: 'n1', label: 'Central Topic', detail: null }],
    }));
    await flushPromises();

    // 译文已经进去了，而布局三个引用一个都没变。
    expect(store.translations.get('n1')?.label).toBe('Central Topic');
    expect(store.layout).toBe(layout);
    expect(store.nodes).toBe(nodes);
    expect(store.flatNodes).toBe(flat);

    handle[0].push(frameOf({ type: 'done', seq: 3, done: 1, stale: 0, missing: 79 }));
    handle[0].close();
    await running;
  });

  it('stale 原样透传后端：不按"原文与译文像不像"自己判', async () => {
    const { store } = setupStore();
    await store.loadTranslations('en');

    // n1 看起来完全对不上，后端说没过期 → 就是没过期。
    expect(store.translations.get('n1')?.stale).toBe(false);
    // n2 看起来一模一样，后端说原文已改 → 就是原文已改。
    expect(store.translations.get('n2')?.stale).toBe(true);

    // 摘要的四个数也原样是后端那份全局读数（与这一屏的两条节点无关）。
    expect(store.translationSummary).toMatchObject({
      total: 80,
      translated: 63,
      stale: 17,
      missing: 7,
      glossaryTerms: 3,
      langLabel: '英语',
    });
  });

  it('第四条：本地改了源文案之后，快照被标成"不是这一版"（不拿旧 stale 当现状）', async () => {
    const { store } = setupStore();
    await store.loadTranslations('en');
    // 刚读出来的快照就是现在这一版，界面不该多说一句。
    expect(store.translationSnapshotLag).toBeNull();

    // 改一个节点的标题：**源文案变了**，而译文快照还是刚才那一版。
    store.commitLabel('n2', '分支一（改过）');

    expect(store.content?.root.children[0]?.label).toBe('分支一（改过）');
    // 版本号没变（还没保存），只有 `dirty` 变了——这正是"只看 map_version 会漏"的
    // 那条缝隙：本地改了源文案，而库里的那一版还是旧的，重新 GET 也读不到这次改动。
    expect(store.dirty).toBe(true);
    expect(store.translationSnapshotLag).toEqual({
      mapVersion: 4,
      currentVersion: 4,
      unsaved: true,
    });
    // 译文原样留着（等重译），**没有**被写进 content。
    expect(store.translations.get('n2')?.label).toBe('分支一');
  });
});

describe('流式翻译：逐条呈现', () => {
  it('点「翻译」只开一条 SSE（不再走同步 POST），且第一帧就到了画布', async () => {
    const handles: ReturnType<typeof controlledStream>[] = [];
    const { store, calls, pinia } = setupStore({
      stream: handle => { handles.push(handle); },
    });
    const wrapper = mountPanel(pinia);
    await flushPromises();
    // 挂载即拉一次快照（**免费**）：用户得先看见"已经译了 63/80"才知道要不要花钱。
    expect(calls.loads).toHaveLength(1);

    // 那条"译文不会跟着原文自动更新"的说明按审计删掉了：只留「重译 / 过期」这层机制，
    // 不再在面板里解释译文与原文的关系。它删掉之后不该换个地方长回来。
    expect(wrapper.find('[data-test="translate-expectation"]').exists()).toBe(false);

    await wrapper.get('[data-test="translate-run"]').trigger('click');
    await flushPromises();

    expect(calls.streams).toHaveLength(1);
    expect(calls.streams[0].url).toContain('/translations/stream');
    expect(calls.streams[0].body).toEqual({ lang: 'en', force: false });
    // **画布自动切到译文**：点翻译的意图就是"我要看译文"。
    expect(showTranslatedLabels.value).toBe(true);

    handles[0].push(frameOf({ type: 'start', considered: 2 }));
    handles[0].push(frameOf({
      type: 'batch', seq: 2, done: 1, considered: 2,
      items: [{ node_id: 'n1', label: 'Central Topic', detail: null }],
    }));
    await flushPromises();

    // 流**还没结束**，第一条已经在了 —— 这就是"逐步呈现"。
    expect(store.translationStreaming).toBe(true);
    expect(store.translations.get('n1')?.label).toBe('Central Topic');
    // 第二条还是快照里那一条（`stale` 的那份旧译文），这一帧没碰它。
    expect(store.translations.get('n2')?.label).toBe('分支一');
    expect(store.translationProgress).toMatchObject({ done: 1, considered: 2 });

    handles[0].push(frameOf({
      type: 'batch', seq: 3, done: 2, considered: 2,
      items: [{ node_id: 'n2', label: 'Branch One', detail: null }],
    }));
    await flushPromises();
    expect(store.translations.get('n2')?.label).toBe('Branch One');

    handles[0].push(frameOf({
      type: 'done', seq: 4, done: 2, considered: 2, stale: 0, missing: 0,
      report: reportOf('en', { translated: 2, skipped: 0, considered: 2 }),
    }));
    handles[0].close();
    await flushPromises();

    expect(store.translationStreaming).toBe(false);
    expect(store.translateReport?.translated).toBe(2);
    // 收尾按同一语向**重读一次**：流里的行没有 `source_hash`，指纹与 stale 要服务端给。
    expect(calls.loads).toHaveLength(2);
  });

  it('界面上的按钮只有「翻译」一个（其余三个动作被自动化或删掉）', async () => {
    const { pinia } = setupStore();
    const wrapper = mountPanel(pinia);
    await flushPromises();

    expect(wrapper.find('[data-test="translate-run"]').exists()).toBe(true);
    for (const gone of ['translate-force', 'translate-reload', 'translate-check-langs',
      'translate-one', 'translate-toggle']) {
      expect(wrapper.find(`[data-test="${gone}"]`).exists()).toBe(false);
    }
    // 事件列表也一起没有了：译文在画布上逐条出现，不再靠一块报表。
    expect(wrapper.find('[data-test="translate-row"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="translate-stale-row"]').exists()).toBe(false);
    // 那句「再点一次『翻译』」的预期纠正说明按审计删掉了：浮层只报「重译 / 过期」这层
    // 事实，不再替用户推演译文会变成什么样。这条钉住它没有换个地方长回来。
    expect(wrapper.find('[data-test="translate-expectation"]').exists()).toBe(false);
  });

  it('撞上限折半这件事在浮层上说得出（retries 来自流帧）', async () => {
    const handles: ReturnType<typeof controlledStream>[] = [];
    const { store, pinia } = setupStore({ stream: handle => { handles.push(handle); } });
    const wrapper = mountPanel(pinia);
    await flushPromises();

    await wrapper.get('[data-test="translate-run"]').trigger('click');
    await flushPromises();

    handles[0].push(frameOf({ type: 'start', considered: 40 }));
    handles[0].push(frameOf({
      type: 'batch', seq: 2, done: 17, considered: 40, retries: 1,
      items: [{ node_id: 'n1', label: 'Central Topic', detail: null }],
    }));
    await flushPromises();

    const progress = wrapper.get('[data-test="translate-progress"]');
    expect(progress.text()).toContain('17');
    expect(progress.text()).toContain('40');
    // 自动缩批次是机制解释，按审计不进界面；但那个数仍然要如实记下来——
    // 这条钉的正是"数据还在、只是不说"，所以两半都得断言。
    expect(progress.text()).not.toContain('长度上限');
    expect(store.translationProgress.retries).toBe(1);

    handles[0].close();
    await flushPromises();
  });

  it('本地有未保存改动时，浮层说"先保存，存成功后自动重算"（不再叫人点刷新）', async () => {
    const { store, pinia } = setupStore();
    await store.loadTranslations('en');
    store.commitLabel('n2', '分支一（改过）');

    const wrapper = mountPanel(pinia);
    await flushPromises();
    const lag = wrapper.get('[data-test="translate-lag"]').text();
    expect(lag).toContain('还没保存');
    expect(lag).not.toContain('重新读一次');
  });

  /**
   * 本机导图（`local-` id）是"已经存下来了，只是存在本机"，与"还没保存"不是一件事。
   *
   * 用户反馈：右抽屉四块在本机图上全是红字「导图不存在」——这块也拿本机 id 去读了译文
   * 快照。这条钉住"打开浮层、切语言都不发请求"，且那句话讲的是「本机图」而不是
   * 「这张图还没保存过」。
   */
  it('本机导图：打开浮层与切语言都不发请求，只说"这是本机图"', async () => {
    const { calls, pinia } = setupStore({ mapId: 'local-9c4f2d' });

    const wrapper = mountPanel(pinia);
    await flushPromises();

    const note = wrapper.get('[data-test="translate-unsaved"]');
    // 「本机图」与「还没保存」是两件事：前者是已经存在本机、后者是根本还没落过盘。
    // 审计把这段压成一句「本机导图没有译文。」，所以这里钉的是它讲的是「本机」。
    expect(note.text()).toContain('本机导图');
    expect(note.text()).toContain('没有译文');
    expect(note.text()).not.toContain('这张图还没保存过');
    expect(calls.loads).toHaveLength(0);
    expect(calls.streams).toHaveLength(0);
    expect(calls.langs).toBe(0);
    // 语言选择器与「翻译」都不出现：它们只会把本机 id 送到服务端。
    expect(wrapper.find('[data-test="translate-lang"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="translate-run"]').exists()).toBe(false);
  });
});

describe('「重新读一次」不再是一个按钮：它跟着保存与同步自动发生', () => {
  it('保存成功之后自动重读译文快照（`stale` 只会在源文案变了之后变）', async () => {
    const { store, calls } = setupStore();
    await store.loadTranslations('en');
    const before = calls.loads.length;

    store.commitLabel('n2', '分支一（改过）');
    const result = await store.save();
    await flushPromises();

    expect(result).toBe('saved');
    expect(calls.saves).toBe(1);
    expect(calls.loads.length).toBe(before + 1);
    // 重读是 `quiet` 的：不许把"已保存版本 5"盖成"已切到英语…"。
    expect(store.status).toContain('已保存');
  });

  it('没有在看任何译文时不额外发这一次 GET', async () => {
    const { store, calls } = setupStore();
    const before = calls.loads.length;
    store.commitLabel('n2', '分支一（改过）');
    await store.save();
    await flushPromises();
    expect(calls.loads.length).toBe(before);
  });
});

/**
 * 画布上的那一行字：**框里画的是译文还是原文**。
 *
 * 这一组是"真跑之后补上的"——在此之前译文只出现在右抽屉的列表里，画布上一条都没有，
 * 于是"翻译"这个功能在界面上等于一个报表。判据写在 `canvas/node-translation.ts`。
 */
describe('画布上的译文', () => {
  const DATA: MindNodeData = {
    label: '中心主题',
    body: '中心主题',
    fullLabel: '中心主题',
    depth: 1,
    out: [],
    in: [],
  };

  function mountNode(source: NodeTranslationSource, over: Partial<MindNodeData> = {}) {
    const Host = defineComponent({
      setup() {
        provideNodeTranslation(source);
        return () => h(MindNode, { id: 'n1', data: { ...DATA, ...over } });
      },
    });
    const wrapper = mount(Host);
    wrappers.push(wrapper);
    return wrapper;
  }

  function sourceOf(map: Map<string, NodeTranslation>, show = true): NodeTranslationSource {
    return {
      get: id => (show ? map.get(id) ?? null : null),
      show: () => show,
      lang: () => 'en',
    };
  }

  const normal = node({ node_id: 'n1', label: 'Central Topic', stale: false });
  const stale = node({ node_id: 'n1', label: 'Old Topic', stale: true });

  it('四态判据：没有译文 / 开关关着 / 原文已改 / 正常译文', () => {
    const input = { shown: '中心主题', source: '中心主题', translation: normal, lang: 'en' };

    // 没有译文：画原文，title 就是原文。
    expect(nodeLabelView({ ...input, translation: null, show: true }))
      .toMatchObject({ text: '中心主题', translated: false, stale: false, lang: null, title: '中心主题' });

    // 有译文但开关关着：还是原文，title 里带上译文（悬停能看到"译过什么"）。
    expect(nodeLabelView({ ...input, show: false }))
      .toMatchObject({ text: '中心主题', translated: false, stale: false, lang: 'en' });

    // stale：**不画过期译文**，退回原文并标记；title 说清"译文已不适用"。
    const staleView = nodeLabelView({ ...input, translation: stale, show: true });
    expect(staleView).toMatchObject({ text: '中心主题', translated: false, stale: true });
    expect(staleView.title).toContain('原文已改');

    // 正常译文：画译文，原文仍在 title 里。
    const on = nodeLabelView({ ...input, show: true });
    expect(on).toMatchObject({ text: 'Central Topic', translated: true, stale: false, lang: 'en' });
    expect(on.title).toContain('中心主题');
  });

  it('译文只在字符上限处截断，剩下的交给 CSS（裁剪要看得见，不是被字符串悄悄吃掉）', () => {
    const long = node({ node_id: 'n1', label: 'a'.repeat(TRANSLATED_TITLE_CHARS + 10) });
    const view = nodeLabelView({ shown: '中心主题', source: '中心主题', translation: long, lang: 'en', show: true });
    expect(Array.from(view.text)).toHaveLength(TRANSLATED_TITLE_CHARS + 1); // 48 字 + 省略号
    expect(view.text.endsWith('…')).toBe(true);
  });

  it('有 provider 时框里真的换了字，并且画出一枚语向角标', () => {
    showTranslatedLabels.value = true;
    const wrapper = mountNode(sourceOf(new Map([['n1', normal]])));
    expect(wrapper.text()).toContain('Central Topic');
    expect(wrapper.text()).not.toContain('中心主题');
    expect(wrapper.find('[data-test="node-lang-badge"]').text()).toBe('EN');
    // 原文没丢：悬停标题里仍然是它。
    expect(wrapper.get('[tabindex="0"]').attributes('title')).toContain('中心主题');
  });

  it('原文已改的那条：框里退回原文，角标仍在（用另一套颜色说明"有一份过期的译文"）', () => {
    showTranslatedLabels.value = true;
    const wrapper = mountNode(sourceOf(new Map([['n1', stale]])));
    expect(wrapper.text()).toContain('中心主题');
    expect(wrapper.text()).not.toContain('Old Topic');
    const badge = wrapper.get('[data-test="node-lang-badge"]');
    expect(badge.text()).toContain('EN');
    expect(badge.classes()).toContain('bg-amber-500');
  });

  it('没有 provider（单测 / 导出预览）：一个字都不变，仍然是原文', () => {
    showTranslatedLabels.value = true; // 开关是模块级单例：它开着也不该影响没 provider 的渲染
    const wrapper = mount(MindNode, { props: { id: 'n1', data: DATA } });
    wrappers.push(wrapper);
    expect(wrapper.text()).toContain('中心主题');
    expect(wrapper.find('[data-test="node-lang-badge"]').exists()).toBe(false);
  });
});

// `nextTick` 在某些断言里要显式等一拍（可控流的分帧不是同步到达的）。
void nextTick;
