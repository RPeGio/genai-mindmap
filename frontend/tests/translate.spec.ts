import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia, type Pinia } from 'pinia';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h } from 'vue';

import type { MindMapContent, NodeTranslation, TargetLang, TranslateReport, TranslationView } from '../src/api/types';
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
 * 多语言译文的接线（`backend/app/translate/router.py` 三个端点 → 界面）。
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
 * 另加两条界面的：收起时不发请求（右抽屉常驻，多一次往返是每个会话都要付的），
 * 以及「重译这一条」真的只发一个 `node_ids`（后端实测「译 1 / 跳 79 / 一次调用」）。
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
    ...patch,
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

interface Calls {
  loads: TargetLang[];
  posts: Array<{ url: string; body: Record<string, unknown> }>;
  langs: number;
}

function stubFetch(): Calls {
  const calls: Calls = { loads: [], posts: [], langs: 0 };
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? 'GET').toUpperCase();
    if (url.includes('/languages')) {
      calls.langs += 1;
      return json([
        { node_id: 'n1', lang: 'zh', script: 'han', confidence: 0.9, alternatives: [] },
      ]);
    }
    if (url.includes('/translations')) {
      if (method === 'POST') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
        calls.posts.push({ url, body });
        return json(reportOf(body.lang as TargetLang));
      }
      const lang = new URL(url, 'http://local').searchParams.get('lang') as TargetLang;
      calls.loads.push(lang);
      return json(viewOf(lang));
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
function setupStore(): { store: ReturnType<typeof useMindMapStore>; calls: Calls; pinia: Pinia } {
  const calls = stubFetch();
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useMindMapStore();
  store.loadMap(CONTENT, { id: 'm1', version: 4, updated_at: '2026-11-30T00:00:00.000Z' });
  return { store, calls, pinia };
}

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

  it('stale 原样透传后端：不按"原文与译文像不像"自己判', async () => {    const { store } = setupStore();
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

describe('译文面板', () => {
  it('收起时不发任何请求（右抽屉常驻，开页面不该多一次往返）', async () => {
    const { calls, pinia } = setupStore();
    mountPanel(pinia);
    await flushPromises();
    expect(calls.loads).toHaveLength(0);
    expect(calls.posts).toHaveLength(0);
    expect(calls.langs).toBe(0);
  });

  it('stale 行有角标与「重译这一条」，点它只发一个 node_id', async () => {
    const { store, calls, pinia } = setupStore();
    await store.loadTranslations('en');

    const wrapper = mountPanel(pinia);
    await wrapper.get('[data-test="translate-toggle"]').trigger('click');
    await flushPromises();

    // 展开时已经有快照，所以不该再补一次 GET。
    expect(calls.loads).toHaveLength(1);

    const staleRows = wrapper.findAll('[data-test="translate-stale-row"]');
    expect(staleRows).toHaveLength(1);
    expect(staleRows[0].text()).toContain('原文：分支一');
    expect(staleRows[0].find('[data-test="translate-one"]').exists()).toBe(true);
    // 界面把"原文已改"这件事说出来，并给出预期修正的那句话。
    // 这一句是本轮重写的：原来只说"标成原文已改"，真跑之后发现用户看到节点变回中文
    // 会以为译文丢了，所以第③问的答案必须写进界面文案里（画布上那个框先退回原文）。
    expect(wrapper.get('[data-test="translate-expectation"]').text())
      .toContain('不会跟着你的修改自动更新');
    expect(wrapper.get('[data-test="translate-expectation"]').text())
      .toContain('先退回原文');

    await staleRows[0].get('[data-test="translate-one"]').trigger('click');
    await flushPromises();

    expect(calls.posts).toHaveLength(1);
    expect(calls.posts[0].body).toEqual({ lang: 'en', node_ids: ['n2'], force: false });
    // 译完按同一语向重读一次快照（`stale` 只有后端算得出来），而**不是**整图重译。
    expect(calls.posts[0].body).not.toHaveProperty('force', true);
    expect(store.translateReport?.translated).toBe(1);
    expect(store.translateReport?.skipped).toBe(79);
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
