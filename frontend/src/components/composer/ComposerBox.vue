<script setup lang="ts">
/**
 * 组合器外壳：**欢迎页与工作页共用的那一张卡片**。
 *
 * 它只提供两样东西——卡片材质（毛玻璃 / 描边 / 焦点环，样式在 `styles.css` 的
 * `.composer`）与 `data-test="intent-box"` 那一圈分组。**不碰 store**，也不认识
 * "生成中 / 空闲"：那是调用方的状态机，而两页的差别（工作页多一行材料、一行提示、
 * 三颗开关胶囊；欢迎页只有输入框、上传、提交）正是这一版要保留的差别。
 *
 * ## 为什么只有一个默认插槽，而不是四个具名插槽
 *
 * 四个具名插槽（leading / input / actions / footer）在纸面上更好看，但它和一条
 * **既有契约**冲突：`[data-test="intent-box"] button` 取文档顺序第一个按钮当提交
 * 按钮，一批用例靠它；而 `data-test="intent-box"` 又必须包住标签、下拉、提示与
 * 状态行。插槽把 DOM 切成互不相邻的几段之后，就没有任何一个元素能既包住它们、
 * 又排在材料行之后。所以外壳只负责"卡片 + 分组"，里面怎么排由调用方决定，
 * 而排法靠的是共用的一套类名（`.composer-actions` / `.composer-pill` …）。
 *
 * `leading` 单独留着，是因为材料行**必须**在 `intent-box` 之外：那一行里有 ✕ 和
 * 「管理材料」两个按钮，一旦进了分组，`button` 取到的第一个就不再是提交按钮。
 * `trailing` 同理：材料面板里全是按钮（粘贴框、上传、录音），也必须排在分组之外。
 */
defineProps<{
  /** 分组在无障碍树里的名字。欢迎页说"开始生成"，工作页说"生成与改图"。 */
  groupLabel?: string;
}>();
</script>

<template>
  <div class="composer">
    <slot name="leading" />
    <div
      data-test="intent-box"
      role="group"
      :aria-label="groupLabel ?? '生成与改图'"
      class="flex min-w-0 flex-col"
    >
      <slot />
    </div>
    <slot name="trailing" />
  </div>
</template>
