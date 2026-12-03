import { mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from '../src/views/AppView.vue';
import type { MindMapContent, Pref } from '../src/api/types';
import { useMindMapStore } from '../src/stores/mindmap';
import { EXTERNAL_SEARCH_PREF_KEY, GRAPH_INGEST_PREF_KEY, usePrefsStore } from '../src/stores/prefs';
import { diagramPref, isPrefsRequest, prefsReply } from './helpers/prefs-stub';

/**
 * 「图谱」开关：界面上关得掉入图那一步的偏好（部署方开闸之后）。
 *
 * 与「联网检索」同一族，但压在它下面：入图吃的材料来自外部检索，搜索关着时
 * 这一步根本不会跑——所以提示行里有一个"搜索关着"的态排在开关之前。这里钉
 * 六件事：默认开、勾一下是写偏好、提示随状态走、改图时不生效要说明白、
 * 部署闸关着时不画成已开启、以及写失败把勾拨回。
 */

vi.mock('../src/canvas/MindMapCanvas.vue', () => ({
  default: { name: 'MindMapCanvasStub', template: '<div data-test="canvas" />' },
}));

const PILL = '[data-test="graph-ingest-pill"]';
const TOGGLE = '[data-test="graph-ingest"]';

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

/** 偏好接口 + 生成接口的桩（与 `external-search-toggle.spec.ts` 同一份的精简版）。 */
function stubBackend(
  prefs: Pref[] = [],
  options: { health?: Record<string, unknown>; failWrite?: boolean } = {},
) {
  const items = [...prefs];
  const writes: Array<{ key: string; value: string }> = [];
  const runs: Array<Record<string, unknown>> = [];

  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';

    if (url.includes('/agent/runs/stream')) {
      runs.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      return agentReply([doneFrame(content())]);
    }
    // `/api/health` 带着部署闸（`graph_ingest`）。没给就是"不知道"——与旧后端
    // 同形，正好钉住"拿不到时不能把开关画成没开"。
    if (url.includes('/api/health')) {
      return {
        ok: true, status: 200, json: async () => options.health ?? {},
      } as unknown as Response;
    }
    if (url.includes('/prefs/suggestions')) return prefsReply(url, [], []);
    if (isPrefsRequest(url)) {
      if (method === 'PUT') {
        if (options.failWrite) {
          return {
            ok: false, status: 500, json: async () => ({ detail: '库挂了' }),
          } as unknown as Response;
        }
        const body = JSON.parse(String(init?.body)) as { value: string; source: string };
        const pref: Pref = {
          ...diagramPref(body.value),
          key: decodeURIComponent(url.split('/prefs/')[1]),
          source: body.source as Pref['source'],
        };
        const index = items.findIndex(item => item.key === pref.key);
        if (index >= 0) items[index] = pref;
        else items.push(pref);
        writes.push({ key: pref.key, value: pref.value });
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

/** 一条图谱偏好。`false` = 用户在界面上关掉过。 */
function graphPref(value: string): Pref {
  return diagramPref(value, { key: GRAPH_INGEST_PREF_KEY });
}

/** 一条联网检索偏好。图谱压在它下面，提示要跟着变。 */
function externalPref(value: string): Pref {
  return diagramPref(value, { key: EXTERNAL_SEARCH_PREF_KEY });
}

function mountApp(): VueWrapper {
  const pinia = createPinia();
  setActivePinia(pinia);
  return mount(App, { global: { plugins: [pinia] } });
}

beforeEach(() => {
  setActivePinia(createPinia());
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('「图谱」开关', () => {
  it('没设偏好时默认开，提示说清它值多少时间', async () => {
    stubBackend();
    const wrapper = mountApp();
    await wrapper.vm.$nextTick();

    const pill = wrapper.get(PILL);
    expect(pill.attributes('aria-pressed')).toBe('true');
    expect(pill.attributes('title')).toBe('检索材料会收进图谱（约 17 秒），骨架更能贴着材料');
    expect(wrapper.get(TOGGLE).element as HTMLInputElement).toBeInstanceOf(HTMLInputElement);
    expect((wrapper.get(TOGGLE).element as HTMLInputElement).checked).toBe(true);
  });

  it('勾一下就是写偏好（不是发一次性字段），落库之后界面跟着变', async () => {
    const backend = stubBackend();
    const wrapper = mountApp();

    await wrapper.get(TOGGLE).setValue(false);
    await vi.waitFor(() => expect(backend.writes).toEqual([{ key: GRAPH_INGEST_PREF_KEY, value: 'false' }]));
    await vi.waitFor(() => expect(wrapper.get(PILL).attributes('title')).toBe('已关闭：检索材料不进图谱'));
    expect(wrapper.get(PILL).attributes('aria-pressed')).toBe('false');
  });

  it('库里写着 false 时勾是空的，提示说已关闭', async () => {
    stubBackend([graphPref('false')]);
    const wrapper = mountApp();

    await vi.waitFor(() =>
      expect((wrapper.get(TOGGLE).element as HTMLInputElement).checked).toBe(false));
    expect(wrapper.get(PILL).attributes('title')).toBe('已关闭：检索材料不进图谱');
  });

  it('智能搜索关着时排在它前面：没有材料可入图', async () => {
    stubBackend([graphPref('true'), externalPref('false')]);
    const wrapper = mountApp();

    await vi.waitFor(() =>
      expect(wrapper.get(PILL).attributes('title')).toBe('「智能搜索」关着时没有材料可入图'));
    // 开关照样点得动：它写的是偏好，不是这一次生不生效
    expect(wrapper.get(TOGGLE).attributes('disabled')).toBeUndefined();
  });

  it('有图（edit）时同样点得动，提示说明这次不入图', async () => {
    stubBackend();
    const wrapper = mountApp();
    useMindMapStore().preview(content(), 'right');
    await wrapper.vm.$nextTick();

    expect(wrapper.get(TOGGLE).attributes('disabled')).toBeUndefined();
    expect(wrapper.get(PILL).attributes('title')).toBe('这次是改图，不入图');
  });

  it('部署方没开闸时点不亮：胶囊不画成"已开启"，提示指向部署方', async () => {
    stubBackend([], { health: { status: 'ok', version: 'dev', graph_ingest: false } });
    const wrapper = mountApp();

    await vi.waitFor(() => expect(wrapper.get(PILL).attributes('title'))
      .toBe('这台机器没有开图谱：勾上也不会入图（由部署方控制）'));
    // 这一颗的"点亮"是两半取与：偏好开着、部署闸关着 → 不能是绿的。
    // 改之前它读的是偏好本身，于是用户勾着一颗绿的"已开启"、等十几秒、
    // 什么也没多出来。
    expect(wrapper.get(PILL).attributes('aria-pressed')).toBe('false');
    // 勾还是打得开：它写的是偏好，部署方以后开闸就生效
    expect(wrapper.get(TOGGLE).attributes('disabled')).toBeUndefined();
  });

  it('health 没带 graph_ingest（旧后端 / 替身）时按"不知道"处理，不画成没开', async () => {
    stubBackend();
    const wrapper = mountApp();

    await vi.waitFor(() => expect(wrapper.get(PILL).attributes('title'))
      .toBe('检索材料会收进图谱（约 17 秒），骨架更能贴着材料'));
    // 不知道 ≠ 没开：把一次真实的开启画成灰的，同样是谎，只是方向相反。
    expect(wrapper.get(PILL).attributes('aria-pressed')).toBe('true');
  });

  it('写偏好失败时把勾拨回去，并留下错误', async () => {
    stubBackend([], { failWrite: true });
    const wrapper = mountApp();

    const toggle = wrapper.get(TOGGLE);
    (toggle.element as HTMLInputElement).checked = false;
    await toggle.trigger('change');

    // 拨回的是"库里那一份"，不是刚才点的值：用户看到勾没动，就知道没写进去。
    await vi.waitFor(() =>
      expect((wrapper.get(TOGGLE).element as HTMLInputElement).checked).toBe(true));
    expect(usePrefsStore().error).toBeTruthy();
  });
});
