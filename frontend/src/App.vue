<script setup lang="ts">
import { RouterView } from 'vue-router';
</script>

<template>
  <!--
    壳。**这里故意不渲染任何界面**。

    `App.vue` 曾经是 2394 行的整页；它现在叫 `views/AppView.vue`，原样搬过去、一行模板
    没改。这一层只做一件事：把 URL 交给路由表。

    测试的挂载点也跟着从 `App` 改成 `AppView`——它们要的是那一屏，而这一屏现在在
    路由后面。`mount(App)` 在这里只会得到一团空白，因为 `RouterView` 在测试里没有
    路由实例可用（那正是"挂载点选错了"的样子，比静默通过好）。
  -->
  <RouterView />
</template>
