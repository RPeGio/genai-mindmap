import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router';

import AppView from '../views/AppView.vue';
import AuthView from '../views/AuthView.vue';
import WelcomeView from '../views/WelcomeView.vue';
import { useAuthStore } from '../stores/auth';

/**
 * 路由表。
 *
 * ```
 * /            无组件，按身份分流（账号 → /app，其余 → /welcome）
 * /welcome     欢迎页。永远可以直接访问
 * /app         工作页。**不设守卫**：游客也有 3 次免费生成
 * /auth        登录 / 注册。`?mode=register` 落到注册态
 * /:path(.*)   重定向 `/`，老书签不 404
 * ```
 *
 * ## 为什么 `/app` 与 `/welcome` 是**静态** import
 *
 * `check_reachability.mjs` 沿 import 图做 BFS，只走"值边"：`defineAsyncComponent(() =>
 * import(...))` 是一条**动态**边，那里判出来的档不一样，而视图是整站的入口——把入口
 * 写成懒加载，闸门就没法用"从 main.ts 走得到"来证明它存在。
 *
 * ## 为什么要分流，而不是让 `/` 永远渲染欢迎页
 *
 * 账号态的用户每次打开站点都先看到一屏"免费体验 · 登录后可用自己的模型"，那是**错
 * 的身份**。分流让他们直接落到自己的图上，而游客看到的第一屏才是欢迎页。
 *
 * ## 为什么分流放在 `main.ts` 的 probe 之后
 *
 * 分流要读 `auth.kind`，而它只有 `/me` 回来之后才知道。`main.ts` 的顺序是
 * `probe()` → `router.isReady()` → `mount()`：路由先跑会读到还没问到的 `anonymous`，
 * 于是账号用户也被送进 `/welcome`。见 `main.ts` 的注释。
 */
export const routes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'root',
    // 纯分流点：它自己永远不渲染，一进来就把人送走。
    //
    // 用 `redirect` 函数而不是 `beforeEnter` 为什么：`RouteRecordRaw` 要求一条没有
    // 组件的记录必须有 `redirect`（`beforeEnter` 那版过不了类型检查）。而这里要的
    // 正是"一个不渲染任何东西的记录"，所以 `redirect` 是它本来的形状。
    //
    // `useAuthStore()` 在这里才调（不是模块顶层）：pinia 在 `main.ts` 里 `use(pinia)`
    // 之后才可用，而这条函数跑的时机一定在挂载之后。
    redirect: () => ({ name: useAuthStore().kind === 'user' ? 'app' : 'welcome' }),
  },
  { path: '/welcome', name: 'welcome', component: WelcomeView },
  { path: '/app', name: 'app', component: AppView },
  { path: '/auth', name: 'auth', component: AuthView },
  { path: '/:path(.*)', redirect: { name: 'root' } },
];

export const router = createRouter({
  // history 模式：`deploy/nginx.conf` 的 `try_files $uri $uri/ /index.html` 已经兜住
  // 刷新与直接访问深链。
  history: createWebHistory(),
  routes,
});
