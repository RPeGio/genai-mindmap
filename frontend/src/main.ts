import { createPinia } from 'pinia';
import { createApp } from 'vue';

import '@vue-flow/core/dist/style.css';
import '@vue-flow/core/dist/theme-default.css';

import './styles.css';
import App from './App.vue';
import { router } from './router';
import { useAuthStore } from './stores/auth';
import { useMindMapStore } from './stores/mindmap';

const pinia = createPinia();
/**
 * **`router` 不在这里 `use`。** 它晚一步、在 `probe()` 之后挂。
 *
 * `app.use(router)` 会**当场**触发一次 `push(当前地址)`（vue-router 的 `install`
 * 里就是这么写的：`if (isBrowser && !started && currentRoute.value ===
 * START_LOCATION_NORMALIZED) push(routerHistory.location)`）。那一次 `push` 会解析
 * `/` 这条记录，而它的 `redirect` 是同步函数、只能读当时的 `auth.kind`——那一刻
 * `probe()` 还没回来，`kind` 是 `anonymous`，于是**已登录的人打开根地址也落进
 * `/welcome`**。等 `probe()` 回来再去 `router.isReady()` 已经晚了：导航早跑完了。
 *
 * 这正是下面第 2 段注释里写的那个坑——注释早就在，代码没兑现。晚一步 `use` 才是
 * 兑现：`install` 时 `probe()` 已经 `await` 过，`auth.kind` 是服务端给的答案。
 */
const app = createApp(App).use(pinia);

/**
 * 顺序是三段，**前两段都不能和后一段换位**。
 *
 * 1. 先确认身份（`probe()`）。整站的门禁只放行"有身份"的请求，而新的游客 cookie
 *    只有 `GET /api/auth/me` 会发。先 mount 的话，挂载时立刻发出的那批请求（偏好、
 *    知识库、可恢复的运行）会赶在 cookie 之前到达后端，一起 401——现象是"页面一打开
 *    就报错，刷新一下又好了"，因为第二次进来 cookie 已经在了。
 * 2. 再装路由并等它就绪（`app.use(router)` → `router.isReady()`）。`/` 的 `redirect`
 *    要读 `auth.kind` 才决定去 `/welcome` 还是 `/app`；如果路由先装，那一次分流读到
 *    的是还没 probe 完的 `anonymous`，**所有人都会被送去欢迎页**（登录过的也一样）。
 * 3. 最后挂载。
 *
 * 代价是首屏等一个请求。那个请求不发模型调用、只读一行会话（没会话时连库都不读），
 * 与"白屏一次 + 报错一次"相比是便宜的。失败静默：`probe()` 内部已经咽掉了，它拿不到
 * 身份时 `me` 保持 `null`，界面显示"正在确认身份"而不是断言一个身份。
 *
 * 用 `.then()` 而不是 `await`：顶层 `await` 要求构建目标支持它，而这个项目
 * `target: ES2020`。为两行挂载逻辑去改全局构建目标不划算。
 */
void useAuthStore(pinia)
  .probe()
  .then(() => {
    app.use(router);
    return router.isReady();
  })
  .then(() => {
    app.mount('#app');

    // 进页面再问一句"有没有我还没接住的结果"（上次生成完/被中断、但那棵已经落进
    // 画布里的树没保存下来）。
    //
    // 放在入口而不是视图的 `onMounted` 里：这是**一次页面加载一次**的副作用，与界面
    // 生命周期无关；挂在组件上会让每个 mount 视图的地方（包括界面测试）都多发一次
    // 请求，而那些测试断言的是"点了按钮发什么请求"——多出来的一条会把它们全部变成
    // 噪声级的失败。失败静默，`probeResumableRun` 内部已经咽掉了。
    void useMindMapStore(pinia).probeResumableRun();
  });
