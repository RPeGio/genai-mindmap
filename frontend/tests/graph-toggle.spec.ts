import { mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from '../src/views/AppView.vue';
import type { MindMapContent, Pref } from '../src/api/types';
import { useMindMapStore } from '../src/stores/mindmap';
import { EXTERNAL_SEARCH_PREF_KEY, GRAPH_INGEST_PREF_KEY } from '../src/stores/prefs';
import { diagramPref, isPrefsRequest, prefsReply } from './helpers/prefs-stub';

/**
 * 「图谱」开关：界面上关得掉入图那一步的偏好（部署方开闸之后）。
 *
 * 与「联网检索」同一族，但压在它下面：入图吃的材料来自外部检索，搜索关着时
 * 这一步根本不会跑——所以提示行里有一个"搜索关着"的态排在开关之前。这里钉
 * 四件事：默认开、勾一下是写偏好、提示随状态走、改图时不生效要说明白。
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
function stubBackend(prefs: Pref[] = []) {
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
    if (url.includes('/prefs/suggestions')) return prefsReply(url, [], []);
    if (isPrefsRequest(url)) {
      if (method === 'PUT') {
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
    expect(pill.attributes('title')).toBe('检索材料会收进图谱（约 15 秒），骨架更能贴着材料');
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
});
