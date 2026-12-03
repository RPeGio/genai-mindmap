import { mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from '../src/views/AppView.vue';
import type { MindMapContent, Pref } from '../src/api/types';
import { textSource } from '../src/sources/input';
import { useMindMapStore } from '../src/stores/mindmap';
import { EXTERNAL_SEARCH_PREF_KEY } from '../src/stores/prefs';
import { useSourcesStore } from '../src/stores/sources';
import { diagramPref, isPrefsRequest, prefsReply } from './helpers/prefs-stub';

/**
 * 「联网检索」开关：界面上真的关得掉的那个东西。
 *
 * 它与此前所有生成面板里的控件都不同——图型和拆解方式只是给模型的参数，关不掉任何
 * 一步；这个开关关掉时**一次外网往返都不发**（后端 `tools.external_knowledge_off_reason`
 * 是唯一的判定点）。所以这一组要钉住三件事：
 *
 *   1. 勾一下就是**写偏好**（不是发一个请求字段）：下次生成、下次开页面都跟着变；
 *   2. 关掉之后这次生成**记进 `prefs_applied`**，面板上的"上次生效"才会亮起来
 *      （那一条是这张表是不是死表的探测器）；
 *   3. 图已经在画布上之后它**不可点**——那时整张图已经落地，再开一次不会有任何
 *      一次外网往返，亮着可点等于给了个空档。
 *
 * 曾经还钉着第四条：勾选框旁那行说明（`external-search-hint`）与提交行下面那行
 * （`intent-hint`）说的是同一件事。两行都被用户划掉了（"把可能出现在这里的说明全部
 * 删掉"），所以现在钉的是**它们一行都不在**。
 */

vi.mock('../src/canvas/MindMapCanvas.vue', () => ({
  default: { name: 'MindMapCanvasStub', template: '<div data-test="canvas" />' },
}));

const INTENT = 'textarea#intent';
const SUBMIT = '[data-test="intent-box"] button';
const TOGGLE = '[data-test="external-search"]';
const PANEL_TOGGLE = `[data-test="pref-toggle-${EXTERNAL_SEARCH_PREF_KEY}"]`;
/** 被整批删掉的那两行说明：现在一个都不许出现。 */
const GONE = ['[data-test="external-search-hint"]', '[data-test="intent-hint"]'];

function expectNoHint(wrapper: VueWrapper): void {
  for (const selector of GONE) expect(wrapper.find(selector).exists()).toBe(false);
}

const content = (label = '根'): MindMapContent => ({
  title: '示例',
  root: { id: 'root', label, children: [{ id: 'a', label: '甲', children: [] }] },
});

function agentReply(frames: unknown[]): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const frame of frames) {
        controller.enqueue(encoder.encode(`data: ${JSON.stringify(frame)}\n\n`));
      }
      controller.enqueue(encoder.encode('data: [DONE]\n\n'));
      controller.close();
    },
  });
  return { ok: true, status: 200, body, json: async () => ({}) } as unknown as Response;
}

const doneFrame = (payload: MindMapContent) => ({ type: 'done', seq: 4, content: payload });

interface Recorded {
  url: string;
  method: string;
  body: unknown;
}

/** 偏好接口 + 生成接口的桩。与 `prefs.spec.ts` 里那个同源，只少建议那一路。 */
function stubBackend(prefs: Pref[] = []) {
  const items = [...prefs];
  const writes: Recorded[] = [];
  const runs: Array<{ url: string; body: Record<string, unknown> }> = [];

  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';

    if (url.includes('/agent/runs/stream')) {
      runs.push({ url, body: JSON.parse(String(init?.body)) as Record<string, unknown> });
      return agentReply([doneFrame(content())]);
    }
    if (url.includes('/prefs/suggestions')) return prefsReply(url, [], []);
    if (isPrefsRequest(url)) {
      if (method === 'PUT') {
        const body = JSON.parse(String(init?.body)) as { value: string; source: string };
        writes.push({ url, method, body });
        const pref: Pref = {
          ...diagramPref(body.value),
          key: decodeURIComponent(url.split('/prefs/')[1]),
          source: body.source as Pref['source'],
        };
        const index = items.findIndex(item => item.key === pref.key);
        if (index >= 0) items[index] = pref;
        else items.push(pref);
        return {
          ok: true, status: 200, json: async () => ({ pref, changed: true }),
        } as unknown as Response;
      }
      return prefsReply(url, items);
    }
    return agentReply([]);
  }));
  return { writes, runs, items };
}

/** 一条联网检索偏好。`false` = 用户在界面上关掉过。 */
function externalPref(value: string, extra: Partial<Pref> = {}): Pref {
  return diagramPref(value, { key: EXTERNAL_SEARCH_PREF_KEY, ...extra });
}

function mountApp(): VueWrapper {
  const pinia = createPinia();
  setActivePinia(pinia);
  return mount(App, { global: { plugins: [pinia] } });
}

/** 往材料区塞一份"已就绪"的来源。字数决定后端会不会真的用它当语料。 */
function addMaterial(text: string): void {
  const source = {
    ...textSource(text), id: 'doc-1', kind: 'document' as const, filename: '材料.pdf',
  };
  useSourcesStore().items = [{
    key: 's1', id: 's1', label: '材料.pdf', kind: 'document', state: 'ready',
    source, error: '', seconds: 0,
  }];
}

beforeEach(() => {
  setActivePinia(createPinia());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('开关本身', () => {
  it('没材料时默认开着，并且版面上不再有解释那一行', async () => {
    stubBackend();
    const wrapper = mountApp();

    const toggle = wrapper.get(TOGGLE);
    expect((toggle.element as HTMLInputElement).checked).toBe(true);
    expect(toggle.attributes('disabled')).toBeUndefined();
    expectNoHint(wrapper);
  });

  it('勾一下就是写偏好（不是发一次性字段），落库之后界面跟着变', async () => {
    const backend = stubBackend();
    const wrapper = mountApp();

    await wrapper.get(TOGGLE).setValue(false);
    await vi.waitFor(() => expect(backend.writes).toHaveLength(1));

    expect(backend.writes[0].url).toContain(EXTERNAL_SEARCH_PREF_KEY);
    expect(backend.writes[0].body).toEqual({ value: 'false', source: 'user_explicit' });
    // 写完之后那个勾要自己变成"关"。提示不再有了：勾本身就是全部反馈。
    await vi.waitFor(() =>
      expect((wrapper.get(TOGGLE).element as HTMLInputElement).checked).toBe(false));
    expectNoHint(wrapper);
  });

  it('库里写着 false 时勾是空的，且这一次生成把它记进 prefs_applied', async () => {
    const backend = stubBackend([externalPref('false')]);
    const wrapper = mountApp();

    await vi.waitFor(() =>
      expect((wrapper.get(TOGGLE).element as HTMLInputElement).checked).toBe(false));

    await wrapper.get(INTENT).setValue('碳中和');
    await wrapper.get(SUBMIT).trigger('click');
    await vi.waitFor(() => expect(backend.runs).toHaveLength(1));

    // 这一列是面板"上次生效"的唯一数据源：不记的话，用户刚关过的开关永远显示
    // "尚未生效"——那是死表的形状，而它其实是活的。
    expect(backend.runs[0].body.prefs_applied).toEqual([`${EXTERNAL_SEARCH_PREF_KEY}=false`]);
  });

  it('没设过这条偏好时什么都不记：默认开，没有条目可报', async () => {
    const backend = stubBackend();
    const wrapper = mountApp();
    await vi.waitFor(() => expect(wrapper.find(TOGGLE).exists()).toBe(true));

    await wrapper.get(INTENT).setValue('碳中和');
    await wrapper.get(SUBMIT).trigger('click');
    await vi.waitFor(() => expect(backend.runs).toHaveLength(1));

    expect('prefs_applied' in backend.runs[0].body).toBe(false);
  });
});

describe('有材料时它不生效', () => {
  it('材料够长：开关照样点得动（它写的是偏好），且不拿一行字解释', async () => {
    stubBackend();
    const wrapper = mountApp();
    addMaterial('字'.repeat(320));
    await wrapper.vm.$nextTick();

    // 早先这颗胶囊在这条路上是 `disabled`：带材料的人点它毫无反应，看到的就是
    // "智能搜索点击后无法启用"。它写的是**偏好**（下一次还用不用），所以只有
    // "正在跑"、"图已经生成"、"偏好正在存"三种情形能拦住它。
    expect(wrapper.get(TOGGLE).attributes('disabled')).toBeUndefined();
    expectNoHint(wrapper);
  });

  it('材料够长时点它仍然会存偏好：不生效不等于不许改', async () => {
    const backend = stubBackend();
    const wrapper = mountApp();
    addMaterial('字'.repeat(320));
    await wrapper.vm.$nextTick();

    await wrapper.get(TOGGLE).setValue(false);
    await vi.waitFor(() => expect(backend.writes.length).toBeGreaterThan(0));
  });

  it('材料太短时仍然可用：那种材料会被降级成主题提示，后端照样联网补依据', async () => {
    stubBackend();
    const wrapper = mountApp();
    addMaterial('rust 学习路线');
    await wrapper.vm.$nextTick();

    expect(wrapper.get(TOGGLE).attributes('disabled')).toBeUndefined();
    expectNoHint(wrapper);
  });

  it('带够长的材料时也不记进 prefs_applied：那条路根本没走外部检索', async () => {
    const backend = stubBackend([externalPref('true')]);
    const wrapper = mountApp();
    addMaterial('字'.repeat(320));
    await wrapper.vm.$nextTick();

    await wrapper.get(INTENT).setValue('整理这份材料');
    await wrapper.get(SUBMIT).trigger('click');
    await vi.waitFor(() => expect(backend.runs).toHaveLength(1));

    expect('prefs_applied' in backend.runs[0].body).toBe(false);
  });

  it('有图（edit）时它不可点：这张图已经落地，再搜一次没有地方放引用', async () => {
    stubBackend();
    const wrapper = mountApp();
    useMindMapStore().preview(content('原图'), 'right');
    await wrapper.vm.$nextTick();

    // 上一轮这里断言的是"照样点得动"——理由是它写的是全局偏好。用户看出来的问题是
    // 另一半：图都生成完了，"智能搜索"还亮着可点，点下去什么也不会发生。偏好当然还能
    // 改（偏好面板里随时改），但**在这一屏、这一颗**上，可点等于给了一个空档。
    const toggle = wrapper.get(TOGGLE);
    expect(toggle.attributes('disabled')).toBeDefined();
    expectNoHint(wrapper);

    // tooltip 也不许挂着那句解释：`title` 现在是开关自己的意思，与意图无关。
    // `TOGGLE` 选的是里面那个 `input`，`title` 挂在包它的 `label` 上。
    const label = wrapper.get(TOGGLE).element.closest('label');
    expect(label?.getAttribute('title') ?? '').not.toContain('联网检索');
  });
});

/**
 * 这两行曾经各写一份文案：勾选框旁那行说"会不会联网"，提交行下面那行跟着复述一遍；
 * 开关关掉之后前者说"不会有引用"、后者还在说"会先去外部搜资料"，两行同时挂在一个
 * 面板上互相打脸。后来它们被收成一份判据，现在则**整批删掉**——用户对这两行的原话是
 * "把可能出现在这里的说明全部删掉"。所以这一组钉的是"删干净了"，而不是"怎么说"。
 *
 * 留着一条正向断言：删掉说明**不能连带把开关的可用性一起删掉**（两种材料长度下都
 * 还要点得动）。只断言"不存在"的话，把开关整个删掉也能绿。
 */
describe('那两行说明已经整批删掉', () => {
  it('开关关着：版面上没有任何一行提示，开关自己仍然可点', async () => {
    stubBackend([externalPref('false')]);
    const wrapper = mountApp();
    await vi.waitFor(() =>
      expect((wrapper.get(TOGGLE).element as HTMLInputElement).checked).toBe(false));

    await wrapper.get(INTENT).setValue('碳中和');
    expectNoHint(wrapper);
    expect(wrapper.get(TOGGLE).attributes('disabled')).toBeUndefined();
  });

  it('材料太短 + 开关开着：也没有提示，开关可点', async () => {
    stubBackend();
    const wrapper = mountApp();
    addMaterial('rust 学习路线');
    await wrapper.vm.$nextTick();

    await wrapper.get(INTENT).setValue('整理成学习路线');
    expectNoHint(wrapper);
    expect(wrapper.get(TOGGLE).attributes('disabled')).toBeUndefined();
  });

  it('材料够长：同样没有提示', async () => {
    stubBackend();
    const wrapper = mountApp();
    addMaterial('字'.repeat(320));
    await wrapper.vm.$nextTick();

    await wrapper.get(INTENT).setValue('整理这份材料');
    expectNoHint(wrapper);
  });
});

describe('偏好面板里也能改', () => {  it('布尔型偏好画成勾选框，勾一下发 PUT，标签跟着变', async () => {
    const backend = stubBackend([externalPref('true')]);
    const wrapper = mountApp();
    await vi.waitFor(() => expect(wrapper.find(PANEL_TOGGLE).exists()).toBe(true));

    const panel = wrapper.get('[data-test="prefs-panel"]');
    expect(panel.text()).toContain('联网检索');
    expect(panel.text()).toContain('已开启');

    await wrapper.get(PANEL_TOGGLE).setValue(false);
    await vi.waitFor(() => expect(backend.writes).toHaveLength(1));

    expect(backend.writes[0].body).toEqual({ value: 'false', source: 'user_explicit' });
    await vi.waitFor(() =>
      expect(wrapper.get('[data-test="prefs-panel"]').text()).toContain('已关闭'));
  });

  it('布尔型没有「改」按钮：值域只有两个，勾选框就是全部编辑面', async () => {
    stubBackend([externalPref('false')]);
    const wrapper = mountApp();
    await vi.waitFor(() => expect(wrapper.find(PANEL_TOGGLE).exists()).toBe(true));

    expect(wrapper.find(`[data-test="pref-edit-btn-${EXTERNAL_SEARCH_PREF_KEY}"]`).exists())
      .toBe(false);
    // 删除仍然在：删了就回到默认（开）
    expect(wrapper.find(`[data-test="pref-del-${EXTERNAL_SEARCH_PREF_KEY}"]`).exists())
      .toBe(true);
  });
});
