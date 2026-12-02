<script lang="ts">
/**
 * 左下角的堆叠式一次性提示（toast）。
 *
 * ## 为什么自己写，不装库
 *
 * `frontend/package.json` 里没有 toast 库，而部署目标是 2C2G 单机（见 AGENTS.md）：
 * 为"淡入淡出 + 排一列"引入一整套依赖不划算。需要的只有三件事——进出场过渡、
 * 堆叠让位、按 id 增删——`<TransitionGroup>` 正好把这三件包完了，剩下的全是 CSS。
 *
 * ## 为什么放在左下角
 *
 * 这条提示原来贴在顶栏下沿、水平居中。窄屏（390 宽）时画布工具条从 x=8 铺到 x=332，
 * 居中的提示条会整块压在它上面（实测遮住九颗里的七颗，「适应宽度」也在里面），
 * 于是曾给它打过一条"窄屏再往下 92px"的补丁。左下角没有这个问题，也不需要补丁：
 * 工具条在顶部、组合器在底部居中，左下角那一块是空的。
 *
 * ## 为什么是 `flex-col-reverse` + 倒序遍历
 *
 * 要求是"新的一条在最下面，旧的被顶上去"。`column-reverse` 的主轴起点在**底部**，
 * 所以**第一个 DOM 子节点落在最下面**。于是这里把数组倒过来遍历（`ordered`），
 * 最新的一条成为第一个子节点 → 显示在最下面；容器锚在 `bottom-4`，整列只往上长，
 * 旧的那几条就被顶上去一格。`<TransitionGroup>` 的 `toast-move` 过渡负责让这一格
 * 是"滑上去"而不是"跳上去"。
 *
 * 读屏顺序因此也是"新的在前"，这是有意的：一次性提示里最新那条最要紧，而且每条都
 * 通过自己的 `role` 单独播报，容器只声明 `aria-live="polite"`。
 *
 * ## 为什么容器上不挂 `role`
 *
 * 错误要被打断式播报（`role="alert"`），成功/撤销是静默播报（`role="status"`）。
 * 容器再声明一次就变成两个匹配——测试里 `wrapper.get('[role="status"]')` 是单数
 * 语义（`tests/app.spec.ts` 用它读组合器那一行），多一个就抛错。
 */

/** 一条提示。`id` 既是 `v-for` 的 key，也是父层取消计时器时的凭据。 */
export interface ToastItem {
  id: number;
  text: string;
  /** `error` 走 `role="alert"` 与 danger 色；`ok` 走 `role="status"` 与 ok 色。 */
  kind: 'ok' | 'error';
  /** 撤销入口（「新对话」清材料那句）。带动作的那条用中性色，不抢错误的红。 */
  action?: { label: string; run: () => void };
}
</script>

<script setup lang="ts">
import { computed } from 'vue';

const props = defineProps<{ items: ToastItem[] }>();

/**
 * 动作按钮点下去之后**由父层执行 `run()`、再撤下这条**（父层持有 `run` 和计时器）。
 * 组件自己不调 `action.run()`：那样父层就不知道要取消哪个计时器，8 秒后还会来删一次。
 *
 * 没有 `dismiss` 事件：自动消失是父层计时器的事（时长在那边，见 `AppView.flash`），
 * 组件自己只管把 DOM 渲染成一列、把点击转成一个 id。
 */
const emit = defineEmits<{ action: [id: number] }>();

/**
 * 倒序遍历：`column-reverse` 里第一个子节点在最下面（见文件头），所以最新的一条要在
 * 数组最前面。不直接 `props.items.reverse()`——那会把父层那个数组原地改掉。
 */
const ordered = computed(() => [...props.items].reverse());

/**
 * 一条提示的配色：左侧 3px 竖条 + 文字色。
 *
 * 带撤销动作的那条用中性色：它说的是"清掉了什么"，不是故障；染成红色会让人以为
 * 出了错，而这时更该被看见的是"可以撤销"。
 */
function toneOf(item: ToastItem): { bar: string; text: string } {
  if (item.action) return { bar: 'var(--color-ink-mute)', text: 'var(--color-ink-soft)' };
  return item.kind === 'error'
    ? { bar: 'var(--color-danger)', text: 'var(--color-danger)' }
    : { bar: 'var(--color-ok)', text: 'var(--color-ok)' };
}
</script>

<template>
  <!--
    容器本身 `pointer-events-none`：它盖在画布上，不该把画布那一块变成死的；
    每条自己 `pointer-events-auto`，只有撤销按钮真正可点。

    `left-4 right-4` + `max-w-[min(360px,calc(100%-2rem))]`：固定定位下两端都锚住时
    宽度取"可用宽度"，`max-width` 再把它压到 360——两者合起来就是
    `min(360px, calc(100% - 2rem))`，宽屏不出 360、窄屏不会顶到边。

    窄屏（`max-[899px]`）把边距收到 12px：390 宽的屏幕上 16px 边距会把可用宽度压到
    358，360 的上限就永远够不到了。
  -->
  <TransitionGroup
    tag="div"
    name="toast"
    aria-live="polite"
    class="pointer-events-none fixed bottom-4 left-4 right-4 z-(--z-toast) flex max-w-[min(360px,calc(100%-2rem))] flex-col-reverse gap-2 max-[899px]:bottom-3 max-[899px]:left-3 max-[899px]:right-3"
  >
    <div
      v-for="item in ordered"
      :key="item.id"
      data-test="notice"
      :role="item.kind === 'error' ? 'alert' : 'status'"
      :style="{ borderLeftWidth: '3px', borderLeftColor: toneOf(item).bar, color: toneOf(item).text }"
      class="pointer-events-auto flex w-full items-start gap-2 rounded-control border border-line bg-white px-3 py-2 text-xs leading-relaxed shadow-panel"
    >
      <span class="min-w-0 flex-1 break-words">{{ item.text }}</span>
      <button
        v-if="item.action"
        type="button"
        data-test="notice-action"
        class="shrink-0 rounded px-1 text-xs text-ink-soft underline underline-offset-2 hover:bg-hover"
        @click="emit('action', item.id)"
      >{{ item.action.label }}</button>
    </div>
  </TransitionGroup>
</template>

<!--
  过渡类只能靠 CSS 落地：`.toast-enter-from` 这些类是 Vue 在运行期加/删的，写不进
  内联样式。所以这是本仓第一个带 `<style>` 的 SFC——它只管自己这四个类，不进
  `styles/*.css`（那些文件按"哪一屏"分，而这条提示不属于任何一屏）。
-->
<style scoped>
/* 入场：从下方 8px 滑上来 + 淡入。 */
.toast-enter-from {
  opacity: 0;
  transform: translateY(8px);
}

.toast-enter-active {
  transition:
    opacity 180ms cubic-bezier(0.22, 0.61, 0.36, 1),
    transform 180ms cubic-bezier(0.22, 0.61, 0.36, 1);
}

/* 退场：淡出 + 轻微下移（比入场短 20ms：走得比来得干脆）。 */
.toast-leave-to {
  opacity: 0;
  transform: translateY(8px);
}

.toast-leave-active {
  transition:
    opacity 160ms ease,
    transform 160ms ease;
}

/* 让位：新的进来时，旧的那几条整列往上滑一格，而不是瞬移。 */
.toast-move {
  transition: transform 180ms cubic-bezier(0.22, 0.61, 0.36, 1);
}

/*
  尊重 `prefers-reduced-motion`：只留瞬时显隐，位移与补间全部关掉。本仓其它
  reduced-motion 分节散在各屏样式文件里（canvas-tools / composer / drawer-* /
  welcome），这条提示的规则跟着组件走，所以放在这里。
*/
@media (prefers-reduced-motion: reduce) {
  .toast-enter-from,
  .toast-leave-to {
    transform: none;
  }

  .toast-enter-active,
  .toast-leave-active,
  .toast-move {
    transition: none;
  }
}
</style>
