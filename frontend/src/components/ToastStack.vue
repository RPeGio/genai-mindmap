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

const props = defineProps<{
  items: ToastItem[];
  /**
   * 底部组合器占掉的高度（px）。容器自己被抬这么高。
   *
   * **为什么需要这个数**：这条提示锚在左下角，而组合器是**底部居中的一张卡片**。
   * 窄屏（1028 宽）下卡片从 x=134 铺到 x=894，提示从 x=16 铺到 x=376——两者在
   * 水平方向就重叠；垂直方向又都贴底，于是提示整块盖住了卡片最下面那一行开关
   * （「深度思考 / 智能搜索 / 检查与建议」）。真机截图里那一行只剩上半截。
   *
   * 写死一个"再往上让 170px"不能修：卡片高度取决于材料芯片、状态行、提示行，
   * 任何一个状态变了就错。所以由 `ChatDock` 量出真实高度、经 `AppView` 传进来，
   * 与右下角缩放条用的是同一份数（`--composer-lift`）。
   */
  lift?: number;
  /**
   * 左侧被抽屉占掉的宽度（CSS 长度，如 `var(--history-drawer-width)`）。
   *
   * 左抽屉是**铺满高度的覆盖层**（`inset: 0 auto 0 0`），左下角那列提示正好落在它
   * 下半截上：1028 宽实测提示 `{l:16, r:376}`、抽屉 `{l:0, r:320}`——「本机空间
   * 0 / 3.5 M」与右侧那个「管理」被压住（真机截图里只剩上半截）。所以抽屉开着时
   * 整列右移一个抽屉宽。
   *
   * 窄屏（`<899px`）抽屉是整页宽（`width: 100%`），右移等于把提示推出屏幕，那一档
   * 在 CSS 里忽略这个值：屏幕上本来就没有"没被盖住的地方"，提示浮在最上层即可。
   */
  inset?: string;
}>();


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

    `bottom` 跟着组合器的高度走（`--toast-lift`，由 `lift` 写进内联样式）：坞是底
    对齐往上长的，提示若死钉在 `bottom-4`，窄屏下会被压在卡片底下——真机截图里
    「深度思考 / 智能搜索 / 检查与建议」那一行被整条提示盖住了下半截。多留的 12px
    在 CSS 里加（`bottom: calc(1rem + var(--toast-lift) + 12px)`），这样窄屏换 12px
    边距时也只改那一处。
     `left` 同理：左抽屉开着时整列右移一个抽屉宽（`--toast-inset`，由父层传），
     否则提示压在抽屉下半截的「本机空间」那一行上。
  -->
  <TransitionGroup
    tag="div"
    name="toast"
    aria-live="polite"
    :style="{ '--toast-lift': `${props.lift ?? 0}px`, '--toast-inset': props.inset ?? '0px' }"
    class="toast-stack pointer-events-none fixed right-4 z-(--z-toast) flex max-w-[min(360px,calc(100%-2rem))] flex-col-reverse gap-2 max-[899px]:right-3"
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
/*
  底部锚点：正常 16px 边距，窄屏 12px；再抬过组合器的实际高度（`--toast-lift`），
  外加 12px 间隙。`bottom` 不写在原子类里是因为它要把两个变长量加在一起，
  Tailwind 的任意值做不到跨断点改其中一项（见模板注释）。

  `left` 同理：左抽屉开着时它铺满左半边，整列要右移一个抽屉宽（`--toast-inset`）。
*/
.toast-stack {
  left: calc(1rem + var(--toast-inset, 0px));
  bottom: calc(1rem + var(--toast-lift, 0px) + 12px);
  transition:
    bottom 200ms ease,
    left 200ms ease;
}

@media (max-width: 899px) {
  .toast-stack {
    /* 抽屉在这一档是整页宽（`.app-drawer.app-drawer--left { width: 100% }`），
       右移会把提示推出屏幕，所以这里把 `--toast-inset` 的结果丢掉。 */
    left: 0.75rem;
    bottom: calc(0.75rem + var(--toast-lift, 0px) + 12px);
  }
}

/*
  再窄一档（手机竖屏）：缩放条 `[- 97% +]` 从右边跑过来了，水平方向与提示条撞在
  一起（390 宽实测：提示 12..370、缩放条 214..326）。缩放条在提示条**下面**，
  z-index 更低，于是被整条盖住 6 秒。这里是同一个思路：把它让开的距离也算进
  底部偏移里（缩放条 36px 高 + 8px 间隙 + 12px 留白）。

  断点取 559px：`right: 64px + 缩放条 108px` → 缩放条左缘 = `vw - 172`，与提示条
  右缘 376 相撞发生在 vw < 548；559 留了一点余量。
*/
@media (max-width: 559px) {
  .toast-stack {
    bottom: calc(0.75rem + var(--toast-lift, 0px) + 56px);
  }
}

@media (prefers-reduced-motion: reduce) {
  .toast-stack {
    transition: none;
  }
}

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
