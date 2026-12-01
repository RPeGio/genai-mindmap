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
const app = createApp(App).use(pinia).use(router);

/**
 * 顺序是三段，**前两段都不能和后一段换位**。
 *
 * 1. 先确认身份（`probe()`）。整站的门禁只放行"有身份"的请求，而新的游客 cookie
 *    只有 `GET /api/auth/me` 会发。先 mount 的话，挂载时立刻发出的那批请求（偏好、
 *    知识库、可恢复的运行）会赶在 cookie 之前到达后端，一起 401——现象是"页面一打开
 *    就报错，刷新一下又好了"，因为第二次进来 cookie 已经在了。
 * 2. 再等路由就绪（`router.isReady()`）。`/` 的 `beforeEnter` 要读 `auth.kind` 才决定
 *    去 `/welcome` 还是 `/app`；如果路由先跑，那一次分流读到的是还没 probe 完的
 *    `anonymous`，所有人都会被送去欢迎页。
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
  .then(() => router.isReady())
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
