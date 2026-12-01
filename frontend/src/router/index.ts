import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router';

import AppView from '../views/AppView.vue';

/**
 * 路由表。这一版只有工作页；欢迎页与登录页随各自的阶段接入。
 *
 * ## 为什么 `/app` 是**静态** import
 *
 * `check_reachability.mjs` 沿 import 图做 BFS，只走"值边"：`defineAsyncComponent(() =>
 * import(...))` 是一条**动态**边，那里判出来的档不一样，而视图是整站的入口——把入口写成
 * 懒加载，闸门就没法用"从 main.ts 走得到"来证明它存在。
 *
 * ## 为什么 `/app` 不设守卫
 *
 * 游客也能用工作页（每天 3 次免费生成）。需要身份的只有"用自己的模型"与"保存到账号"，
 * 那两件事各自的入口在那里就地拦，不是在路由上。
 */
export const routes: RouteRecordRaw[] = [
  { path: '/', redirect: { name: 'app' } },
  { path: '/app', name: 'app', component: AppView },
  { path: '/:path(.*)', redirect: { name: 'app' } },
];

export const router = createRouter({
  // history 模式：`deploy/nginx.conf` 的 `try_files $uri $uri/ /index.html` 已经兜住
  // 刷新与直接访问深链。
  history: createWebHistory(),
  routes,
});
