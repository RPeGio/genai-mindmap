<script setup lang="ts">
/**
 * 自动合并的回执（协作五环第 ③ 环）：**把"合了什么、丢了什么"说出来**。
 *
 * ## 为什么它不是 `status` 那一行的一句话
 *
 * 合并要说的是一件结构化的事——哪几处没能两全、活下来的是谁的、**没了的是谁的**。
 * 压成一句人话之后，"我改的字被抵掉了"就看不见了，而这一环承诺的恰恰是"不许静默"。
 * d 档语义（结构按 id 合、字段按 LWW + 记冲突）与纯 LWW（静默覆盖）在用户眼里唯一的
 * 区别，就是这个列表。
 *
 * ## 为什么冲突为零时这条也要出现一次
 *
 * 用户需要知道"刚才那次保存把对方的改动并进来了"——否则他会以为画布自己变了。
 *
 * ## 为什么它是个独立组件
 *
 * 它只依赖一个 `MergeReport` 与一个 `dismiss` 事件，不需要画布、不需要 store。做成组件
 * 之后它能在 jsdom 里被单独挂载断言（见 `tests/merge-notice.spec.ts` 的最后一条），
 * 而挂整个 `App` 需要替掉 Vue Flow 的画布——为了一条提示去替整个画布不值得。
 */
import { computed } from 'vue';

import type { MergeConflict, MergeReport } from '../api/types';

const props = defineProps<{ report: MergeReport }>();
const emit = defineEmits<{ dismiss: [] }>();

/** 生成的类型里 `conflicts` 是可选的（后端有 `default_factory`），这里归一成数组。 */
const conflicts = computed(() => props.report.conflicts ?? []);

/**
 * 冲突种类 → 界面上的一句话。
 *
 * 服务端只回一个 `kind`（契约里的字面量联合），文案在界面这一侧：同一件事在回执里叫
 * `field`、在屏幕上不能也叫 `field`。**认不出来的 `kind` 原样显示**——静默换成一句
 * "合并冲突"会把一种新冲突藏起来，而它可能正是最要紧的那一种。
 */
const CONFLICT_LABELS: Record<string, string> = {
  field: '同一字段两边都改',
  structure: '新节点 id 撞车',
  order: '孩子顺序两边都动过',
  move: '搬家撞车',
  removed: '你删掉的那处，对方刚改过',
  orphan: '被删的父下面还有新节点',
  edge: '附加边没能落地',
  relation: '跨节点关系没能落地',
  top: '顶层设置两边都改',
};

function labelOf(item: MergeConflict): string {
  const name = CONFLICT_LABELS[item.kind] ?? item.kind;
  if (!item.node_id) return name;
  const field = item.field ? `.${item.field}` : '';
  return `${name}（${item.node_id}${field}）`;
}
</script>

<template>
  <div
    class="fixed bottom-4 right-4 z-40 w-full max-w-sm rounded-lg border border-amber-300 bg-amber-50 p-4 shadow-lg"
    role="status"
    data-test="merge-notice"
  >
    <div class="flex items-start justify-between gap-3">
      <h2 class="text-sm font-semibold text-amber-900">已自动合并</h2>
      <button
        type="button"
        class="text-xs text-amber-700 hover:text-amber-900"
        data-test="merge-notice-dismiss"
        @click="emit('dismiss')"
      >
        知道了
      </button>
    </div>
    <p class="mt-1 text-xs leading-relaxed text-amber-800">
      {{ report.note }}
    </p>
    <ul
      v-if="conflicts.length"
      class="mt-2 max-h-48 space-y-1 overflow-y-auto text-xs text-amber-900"
      data-test="merge-conflicts"
    >
      <li
        v-for="(item, index) in conflicts"
        :key="`${item.kind}-${item.node_id ?? ''}-${item.field ?? ''}-${index}`"
        class="rounded border border-amber-200 bg-white/60 px-2 py-1"
      >
        <span class="font-medium">{{ labelOf(item) }}</span>
        <span class="text-amber-800">{{ item.detail }}</span>
      </li>
    </ul>
    <p v-if="report.truncated" class="mt-1 text-xs text-amber-700">
      还有 {{ report.truncated }} 条没列出来。
    </p>
  </div>
</template>
