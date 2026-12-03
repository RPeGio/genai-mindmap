import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter, type Router } from 'vue-router';

import AuthView from '../src/views/AuthView.vue';
import { useAuthStore } from '../src/stores/auth';

/**
 * 登录 / 注册页。
 *
 * 这一页只有一件事要证明：**它能把人送进去，并且说清楚为什么送不进去。**
 * 样式细节（420px 卡片、分段控件、图案层）在 `docs/previews/04-auth.html` 里定过，
 * 这里只钉行为——尤其是三条容易在改版里悄悄丢掉的：
 *
 *   1. 错误行放的是**后端原文**，不套前缀。后端的 message 本身就是人话，
 *      前端再包一层"操作失败："只是把同一件事说两遍。
 *   2. 提示行**只在"已经输了但还不够长"时出现**。一进页面就挂红字，
 *      是在用户还没犯错之前先训他一顿。
 *   3. 登录成功后去 `?redirect=`，但只认站内路径——`https://…` 会把
 *      "点一下登录"变成一次跳转诱饵。
 */
const wrappers: VueWrapper[] = [];

function makeRouter(): Router {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      // `/` 在真应用里是分流点（账号 → `/app`，其余 → `/welcome`）。这里给它名字
      // `root` 并收成"游客的 `/`"，因为这一组用例跑的都是游客态。
      { path: '/', name: 'root', redirect: { name: 'welcome' } },
      { path: '/auth', name: 'auth', component: AuthView },
      { path: '/app', name: 'app', component: { template: '<div data-test="app" />' } },
      { path: '/welcome', name: 'welcome', component: { template: '<div data-test="welcome" />' } },
    ],
  });
}

interface MountOptions {
  mode?: 'register';
  redirect?: string;
  path?: string;
}

async function mountAuth(options: MountOptions = {}): Promise<{ wrapper: VueWrapper; router: Router }> {
  const pinia = createPinia();
  setActivePinia(pinia);
  const router = makeRouter();
  const path = options.path ?? '/auth';
  const query = {
    ...(options.mode ? { mode: options.mode } : {}),
    ...(options.redirect ? { redirect: options.redirect } : {}),
  };
  await router.push({ path, query });
  await router.isReady();
  const wrapper = mount(AuthView, { global: { plugins: [pinia, router] } });
  wrappers.push(wrapper);
  await flushPromises();
  return { wrapper, router };
}

/** `/me` 回答什么，决定这一页一进来是表单还是"已经在里面了"。 */
function stubFetch(handler: (url: string, init?: RequestInit) => Response | Promise<Response>): void {
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    return handler(url, init);
  }));
}

function json(body: unknown, status = 200): Response {
  return { ok: status < 400, status, json: async () => body } as unknown as Response;
}

function guestMe(): Response {
  return json({ user: null, kind: 'guest', guest_id: 'g1' });
}

beforeEach(() => {
  stubFetch(() => guestMe());
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.unstubAllGlobals();
});

describe('登录 / 注册页', () => {
  it('默认是登录态，两种模式靠分段控件切换（不是 tab 下划线）', async () => {
    const { wrapper } = await mountAuth();
    expect(wrapper.find('[data-test="auth-page"]').exists()).toBe(true);
    expect(wrapper.get('form').attributes('data-mode')).toBe('login');    expect(wrapper.get('[data-test="auth-mode-login"]').attributes('aria-selected')).toBe('true');
    expect(wrapper.get('[data-test="auth-mode-register"]').attributes('aria-selected')).toBe('false');
    expect(wrapper.get('[data-test="auth-submit"]').text()).toBe('登录');

    await wrapper.get('[data-test="auth-mode-register"]').trigger('click');
    expect(wrapper.get('form').attributes('data-mode')).toBe('register');
    expect(wrapper.get('[data-test="auth-submit"]').text()).toBe('注册并登录');
  });

  it('`?mode=register` 直接落到注册态', async () => {
    const { wrapper } = await mountAuth({ mode: 'register' });
    expect(wrapper.get('form').attributes('data-mode')).toBe('register');
  });

  it('空字段时按钮禁用——但只挡空，不挡格式', async () => {
    const { wrapper } = await mountAuth();
    const submit = wrapper.get('[data-test="auth-submit"]');
    expect(submit.attributes('disabled')).toBeDefined();

    await wrapper.get('[data-test="auth-username"]').setValue('chen');
    expect(wrapper.get('[data-test="auth-submit"]').attributes('disabled')).toBeDefined();

    // 密码只有一个字符：仍然可提交。格式错由后端说了算——它才是唯一知道
    // 规则有几条的地方，前端先挡一道会让"后端其实接受"的情况变成点不动的按钮。
    await wrapper.get('[data-test="auth-password"]').setValue('x');
    expect(wrapper.get('[data-test="auth-submit"]').attributes('disabled')).toBeUndefined();
  });

  it('密码规则只在「注册态 + 已输入 + 还不够长」时出现', async () => {
    const { wrapper } = await mountAuth({ mode: 'register' });
    expect(wrapper.find('[data-test="auth-password-hint"]').exists()).toBe(false);

    await wrapper.get('[data-test="auth-password"]').setValue('abc');
    expect(wrapper.get('[data-test="auth-password-hint"]').text()).toBe('密码至少 8 位');

    await wrapper.get('[data-test="auth-password"]').setValue('abcdefgh');
    expect(wrapper.find('[data-test="auth-password-hint"]').exists()).toBe(false);
  });

  it('失败时把后端原文放进错误行，不套前缀', async () => {
    // 错误体是 `app/core/errors.py` 的信封：**`code`/`message` 在顶层**，
    // `detail` 是原始细节。写成 `{detail: {message}}` 会解析成"请求失败（HTTP 401）"——
    // 这正是这一条要防的形状：后端说了人话，前端却把它吞掉换成状态码。
    stubFetch((url) => {
      if (url.endsWith('/auth/login')) {
        return json({ code: 'auth_bad_credentials', message: '账号或密码不对，再试一次。' }, 401);
      }
      return guestMe();
    });
    const { wrapper } = await mountAuth();
    await wrapper.get('[data-test="auth-username"]').setValue('chen');
    await wrapper.get('[data-test="auth-password"]').setValue('wrong');
    await wrapper.get('form').trigger('submit');
    await flushPromises();

    const error = wrapper.get('[data-test="auth-error"]');
    expect(error.text()).toBe('账号或密码不对，再试一次。');
    expect(error.text()).not.toContain('操作失败');
    expect(error.attributes('role')).toBe('alert');
  });

  it('登录成功之后去 /app', async () => {
    stubFetch((url) => {
      if (url.endsWith('/auth/login')) return json({ id: 'u1', username: 'chen' });
      if (url.endsWith('/auth/me')) return json({ user: { id: 'u1', username: 'chen' }, kind: 'user' });
      return guestMe();
    });
    const { wrapper, router } = await mountAuth();
    await wrapper.get('[data-test="auth-username"]').setValue('chen');
    await wrapper.get('[data-test="auth-password"]').setValue('secret123');
    await wrapper.get('form').trigger('submit');
    await flushPromises();

    expect(router.currentRoute.value.path).toBe('/app');
    expect(useAuthStore().kind).toBe('user');
  });

  it('注册成功之后也去 /app', async () => {
    stubFetch((url) => {
      if (url.endsWith('/auth/register')) return json({ id: 'u2', username: 'newbie' });
      if (url.endsWith('/auth/me')) return json({ user: { id: 'u2', username: 'newbie' }, kind: 'user' });
      return guestMe();
    });
    const { wrapper, router } = await mountAuth({ mode: 'register' });
    await wrapper.get('[data-test="auth-username"]').setValue('newbie');
    await wrapper.get('[data-test="auth-password"]').setValue('secret123');
    await wrapper.get('form').trigger('submit');
    await flushPromises();

    expect(router.currentRoute.value.path).toBe('/app');
  });

  it('`?redirect=` 只认站内路径，外站地址一律回 /app', async () => {
    stubFetch((url) => {
      if (url.endsWith('/auth/login')) return json({ id: 'u1', username: 'chen' });
      if (url.endsWith('/auth/me')) return json({ user: { id: 'u1', username: 'chen' }, kind: 'user' });
      return guestMe();
    });
    // `//evil.example` 是协议相对 URL，同样算外站——只判 `startsWith('/')` 会漏掉它。
    const { wrapper, router } = await mountAuth({ redirect: '//evil.example/x' });
    await wrapper.get('[data-test="auth-username"]').setValue('chen');
    await wrapper.get('[data-test="auth-password"]').setValue('secret123');
    await wrapper.get('form').trigger('submit');
    await flushPromises();

    expect(router.currentRoute.value.path).not.toContain('evil');
    expect(router.currentRoute.value.path).toBe('/app');
  });

  it('已经在登录态的人一进来就被送走，不停在表单上', async () => {
    stubFetch((url) => {
      if (url.endsWith('/auth/me')) return json({ user: { id: 'u1', username: 'chen' }, kind: 'user' });
      return guestMe();
    });
    const pinia = createPinia();
    setActivePinia(pinia);
    await useAuthStore().probe();
    expect(useAuthStore().isSignedIn).toBe(true);

    const router = makeRouter();
    await router.push('/auth');
    await router.isReady();
    const wrapper = mount(AuthView, { global: { plugins: [pinia, router] } });
    wrappers.push(wrapper);
    await flushPromises();

    expect(router.currentRoute.value.path).toBe('/app');
  });

  it('「返回主页以游客身份使用」回 /，那里分流到欢迎页', async () => {
    const { wrapper, router } = await mountAuth();
    const back = wrapper.get('[data-test="auth-back"]');
    expect(back.text()).toContain('返回主页以游客身份使用');
    await back.trigger('click');
    await flushPromises();
    // 走 `/` 而不是写死 `/welcome`：账号态的人从登录页点「返回」应当回到工作页，
    // 而"回哪一屏"这件事只有分流点知道。
    expect(router.currentRoute.value.path).toBe('/welcome');
  });
});
