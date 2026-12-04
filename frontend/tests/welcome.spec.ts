import { mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';

import WelcomeView from '../src/views/WelcomeView.vue';
import type { MindMapContent } from '../src/api/types';
import { useAuthStore } from '../src/stores/auth';
import { isPrefsRequest, prefsReply } from './helpers/prefs-stub';

/**
 * 欢迎页：一屏、四件东西、提交就下沉。
 *
 * 这一组钉住四条性质，每一条都对应一个"看起来能用、其实坏了"的形态：
 *
 * 1. **它在十秒内回答"这是干什么的"**：标题只有一个、示例主题恰好三个。
 * 2. **示例主题是真的入口**：点一颗＝填进输入框 + 提交 + 发请求，不是装饰。
 * 3. **下沉会真的算位移**：`--sink` 被设成非零、`data-sinking` 置位——如果只是
 *    "等 600ms 再切路由"，动画从来没发生过，而用户看到的是"闪了一下"。
 * 4. **`prefers-reduced-motion` 下不位移但仍切页**：跳过动画 ≠ 跳过跳转。
 */

// 画布是工作页的东西，欢迎页不渲染它，但它经 `ChatDock` 间接被引用时会拖进
// vue-flow 的一堆 DOM 依赖。桩掉它，与其余界面用例同一手法。
vi.mock('../src/canvas/MindMapCanvas.vue', () => ({
  default: { name: 'MindMapCanvasStub', template: '<div data-test="canvas" />' },
}));

const content = (): MindMapContent => ({
  title: '示例',
  root: { id: 'root', label: '根', children: [{ id: 'a', label: '甲', children: [] }] },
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

/** 只接住偏好与生成这一次请求；其余按空答复处理。 */
function stubBackend() {
  const runs: Array<Record<string, unknown>> = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/agent/runs/stream')) {
      runs.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      return agentReply([{ type: 'done', seq: 4, content: content() }]);
    }
    if (isPrefsRequest(url)) return prefsReply(url);
    if (url.includes('/auth/me')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ kind: 'guest', guest_id: 'g1', user: null }),
      } as unknown as Response;
    }
    return { ok: true, status: 200, json: async () => ({}) } as unknown as Response;
  }));
  return { runs };
}

/**
 * 只有 `/welcome` 与 `/app` 两条路由的迷你路由表。
 *
 * 用 `createMemoryHistory` 而不是项目那份 `router`：后者用 `createWebHistory`，
 * 在 jsdom 里会去读 `window.location`，而这里要断的正是"最后落在哪个 name 上"。
 */
function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/welcome', name: 'welcome', component: { template: '<div />' } },
      { path: '/app', name: 'app', component: { template: '<div />' } },
    ],
  });
}

async function mountWelcome(options: { reduced?: boolean } = {}) {
  const pinia = createPinia();
  setActivePinia(pinia);
  const router = makeRouter();
  await router.push('/welcome');
  await router.isReady();

  // jsdom 无布局：`getBoundingClientRect()` 一律返回 0，于是 `deltaY` 会算成
  // `innerHeight - 16`——那仍然是个非零值，够验"有没有设过位移"。但为了让数字
  // 可预期，这里给组合器一个稳定的盒子。
  const rect = {
    top: 400, bottom: 620, height: 220, left: 340, right: 1100, width: 760, x: 340, y: 400,
    toJSON: () => ({}),
  } as DOMRect;
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(rect);

  vi.stubGlobal('innerHeight', 900);
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: options.reduced ? query.includes('prefers-reduced-motion') : false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }));

  const wrapper = mount(WelcomeView, { global: { plugins: [pinia, router] } });
  return { wrapper, router };
}

const wrappers: VueWrapper[] = [];

afterEach(() => {
  wrappers.splice(0).forEach(w => w.unmount());
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

beforeEach(() => {
  setActivePinia(createPinia());
});

describe('欢迎页', () => {
  it('一屏四件东西：一个标题、一行副标题、组合器、三颗示例主题', async () => {
    stubBackend();
    const { wrapper, router } = await mountWelcome();
    wrappers.push(wrapper);
    // 身份在途时状态条**不渲染**（不留一个「正在确认身份…」的空壳）：这里只等标题出来。
    await vi.waitFor(() => expect(wrapper.find('[data-test="welcome-title"]').exists()).toBe(true));

    expect(wrapper.findAll('[data-test="welcome-title"]')).toHaveLength(1);
    expect(wrapper.findAll('[data-test="welcome-suggestion"]')).toHaveLength(3);
    // 组合器就在这一屏里，且只有一处
    expect(wrapper.findAll('[data-test="composer"]')).toHaveLength(1);
    expect(wrapper.find('[data-test="intent-box"]').exists()).toBe(true);

    // 这一屏没有画布、没有历史抽屉、没有图名输入框——"这是干什么的"要靠减法回答
    expect(wrapper.find('[data-test="canvas"]').exists()).toBe(false);
    expect(wrapper.find('input#title').exists()).toBe(false);
    expect(wrapper.find('[data-test="history-drawer"]').exists()).toBe(false);

    expect(router.currentRoute.value.name).toBe('welcome');
  });

  it('身份还没确认时顶栏仍有登录入口，点了能到 /auth', async () => {
    stubBackend();
    const { wrapper, router } = await mountWelcome();
    wrappers.push(wrapper);
    // `/me` 没回来（后端没起时它永远不回来）——`kind` 停在 `anonymous`。
    // 这一屏是全站唯一的首屏，如果这一态没有登录入口，有账号的人就进不去。
    expect(useAuthStore().kind).toBe('anonymous');

    const entry = wrapper.get('[data-test="welcome-identity"]');
    expect(entry.text()).toBe('登录');
    await entry.trigger('click');
    await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/auth'));
  });

  it('游客状态条指向 /auth；点它切到登录页', async () => {
    stubBackend();
    const { wrapper, router } = await mountWelcome();
    wrappers.push(wrapper);
    // `mount` 不会自动跑 pinia 的 store 初始化；这条用例手动给身份。
    useAuthStore().me = { kind: 'guest', guest_id: 'g1', user: null };
    await wrapper.vm.$nextTick();

    const status = wrapper.get('[data-test="welcome-status"]');
    expect(status.text()).toContain('免费体验');
    expect(status.text()).toContain('登录后可自行配置模型');
    await status.trigger('click');
    await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/auth'));
  });

  it('点一颗示例主题：填进输入框、真的发出生成请求、卡片开始下沉', async () => {
    const backend = stubBackend();
    const { wrapper, router } = await mountWelcome();
    wrappers.push(wrapper);
    await vi.waitFor(() => expect(backend.runs.length).toBe(0));

    const topic = wrapper.findAll('[data-test="welcome-suggestion"]')[0];
    await topic.trigger('click');

    // 1. 请求发出去了，而且带的是这颗胶囊上的那句原话
    await vi.waitFor(() => expect(backend.runs.length).toBe(1));
    const body = backend.runs[0] as {
      goal?: string;
      intent?: string;
      history?: Array<{ role: string; text: string }>;
    };
    expect(JSON.stringify(body)).toContain('搬家前一周要处理哪些事');

    // 2. 下沉：状态位与位移量都被写上去了
    const composer = wrapper.get('[data-test="composer"]');
    expect(composer.attributes('data-sinking')).toBe('true');
    expect((composer.element as HTMLElement).style.getPropertyValue('--sink')).toBe('264px');

    // 3. 600ms 之后才切路由——位移期间不切
    expect(router.currentRoute.value.name).toBe('welcome');
    await new Promise(resolve => { setTimeout(resolve, 700); });
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('app'));
  });

  it('prefers-reduced-motion：不设 data-sinking，但仍然切页', async () => {
    stubBackend();
    const { wrapper, router } = await mountWelcome({ reduced: true });
    wrappers.push(wrapper);

    await wrapper.findAll('[data-test="welcome-suggestion"]')[0].trigger('click');
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('app'));

    const composer = wrapper.get('[data-test="composer"]');
    // 位移被跳过：既没有状态位，也没有位移量
    expect(composer.attributes('data-sinking')).toBeUndefined();
    expect((composer.element as HTMLElement).style.getPropertyValue('--sink')).toBe('');
  });

  it('手打之后按提交也走同一条下沉路径', async () => {
    const backend = stubBackend();
    const { wrapper, router } = await mountWelcome();
    wrappers.push(wrapper);

    await wrapper.get('textarea#intent').setValue('随便写一个主题');
    await wrapper.get('[data-test="intent-box"] button').trigger('click');

    await vi.waitFor(() => expect(backend.runs.length).toBe(1));
    await vi.waitFor(() => expect(wrapper.get('[data-test="composer"]').attributes('data-sinking')).toBe('true'));
    await new Promise(resolve => { setTimeout(resolve, 700); });
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('app'));
  });
});
