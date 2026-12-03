import { onBeforeUnmount, onMounted, ref, watch, type Ref } from 'vue';

/**
 * 角落浮层（右下缩放、左下提示）要不要给底部的坞让位。
 *
 * ## 为什么这是一道"重叠"判断，而不是一个"抬多高"的常数
 *
 * 坞是**底部居中**的一张卡片（最大 760）。它占的横向区间随视口宽度变化：1440 宽时
 * 它只覆盖 `340..1100`，而缩放条在 `1256..1368`——两者在屏幕上根本不接触，缩放条
 * **不需要**被抬起来。反过来 390 宽时卡片铺到 `16..318`、缩放条落在 `214..326`，
 * 两块真的叠在一起，不抬就被整块盖住。
 *
 * 上一版只报"坞有多高"，两处浮层**无条件**抬那么多。于是宽屏下缩放条与提示条悬在
 * 画布中段、底下空着一大片——那不是让位，是把所有屏幕都当成窄屏处理。
 *
 * 所以判据必须是**两块矩形在横向相不相交**，而这只能量。量出相交之后抬多少是另一
 * 件事：贴着卡片上沿，也就是坞报上来的 `clearance`。
 *
 * ## 为什么按"角"分左右两档
 *
 * 两个浮层锚在不同的角：缩放条在右（`right: 72px`），提示条在左（`left: 16px`）。
 * 右锚那块要问"坞的右缘有没有越过我的左缘"，左锚的正好相反。写成同一个方向会让
 * 其中一边在坞很窄时误判——那不是对称的几何。
 */
export interface DockMetrics {
  /** 坞下沿到画布底沿的让位量：卡片高度 + 它距底的那 16px。 */
  clearance: number;
  /** 坞（卡片本身，不是铺满全宽的容器）的左右缘，视口坐标。 */
  left: number;
  right: number;
}

/**
 * 浮层锚在哪一侧的角上。
 */
export type CornerSide = 'left' | 'right';

/**
 * 一块角落浮层最终该怎么摆。
 *
 * 两档，按"坞的旁边还有没有位置"分：
 *
 *  - **挤得下**：`lift` 为 0（贴底），`maxWidth` 收到坞左缘之外。提示条于是仍然
 *    在左下角，只是窄一点——这是宽屏该有的样子。
 *  - **挤不下**：`lift` 是坞的让位量（抬到卡片上沿），`maxWidth` 不限。
 *
 * 为什么不是只有"抬 / 不抬"两档：1440 宽时坞从 x=340 开始，而提示条从 x=16 铺到
 * 376——两者只重叠 36px。只按"重叠了就抬"处理，就会为这 36px 把整条提示顶到
 * 画布中段、底下空一大片（用户报的"飘在上面"）。而完全不处理，那 36px 就会压在
 * 坞最左边那颗胶囊上。收窄是唯一既不飘、也不压的做法。
 */
export interface CornerLayout {
  /** 要抬多少像素；0 = 贴底。 */
  lift: number;
  /** 横向可用宽度上限（px）；`null` = 沿用样式表里的上限。 */
  maxWidth: number | null;
}

/** 与坞之间留的横向空隙。 */
const DOCK_GAP = 12;
/** 低于这个宽度就不值得收窄了：一行放不下几个字，宁可抬上去。 */
const MIN_USABLE_WIDTH = 240;

/**
 * 纯判据：这块矩形与坞在**横向**上相交吗。
 *
 * 只判横向：两个浮层都贴底，竖向本来就在坞那个带子里，决定要不要让位的唯一变量是
 * 横向能不能撞上。把竖向也拉进来，坞一矮就会误判成"不重叠"——可它那时仍然压在
 * 卡片下沿上。
 *
 * `own` 退化成全 0（jsdom、或元素 `display: none`）时一律判"不相交"：没有可见的
 * 东西需要让位。
 */
export function overlapsDock(
  own: { left: number; right: number },
  dock: DockMetrics | null,
  side: CornerSide,
): boolean {
  if (!dock) return false;
  if (own.right <= own.left) return false;
  return side === 'right' ? dock.right > own.left : dock.left < own.right;
}

/**
 * 纯判据：这块浮层最终怎么摆。见 `CornerLayout` 的两档。
 *
 * `own` / `viewWidth` 都给全了才算得出来；缺一个就退化成"贴底、不限宽"，也就是
 * 没有坞时的常态。
 */
export function cornerLayout(
  own: { left: number; right: number } | null,
  dock: DockMetrics | null,
  side: CornerSide,
  viewWidth: number,
): CornerLayout {
  const rest: CornerLayout = { lift: 0, maxWidth: null };
  if (!own || !dock || !viewWidth) return rest;
  if (own.right <= own.left) return rest;
  if (!overlapsDock(own, dock, side)) return rest;

  // 坞左边那块（或右边那块）还剩多宽。两侧的"空闲区"是镜像的：
  //  - `left` 锚的浮层占 `[margin, dock.left]`；
  //  - `right` 锚的浮层占 `[dock.right, view - margin]`。
  const margin = side === 'left' ? own.left : Math.max(0, viewWidth - own.right);
  const room = side === 'left' ? dock.left - DOCK_GAP - margin : viewWidth - dock.right - DOCK_GAP - margin;

  if (room >= MIN_USABLE_WIDTH) return { lift: 0, maxWidth: Math.floor(room) };
  // 挤不下：抬到卡片上沿，宽度交还给样式表。
  return { lift: dock.clearance, maxWidth: null };
}

/**
 * 把 `cornerLayout` 接到真实 DOM 上：量自己、跟着坞与视口的变化重算。
 *
 * 量的是**自己的原始位置**（还没被收窄时的那块），所以判据不会被自己的副作用带偏：
 * 收窄之后右缘左移，下一次量出来"不相交"，宽度就会弹回来——那是一个两帧振荡。
 * `own` 传的是外层锚点（不受 `max-width` 影响的那个容器），就是为了避开这件事。
 */
export function useCornerLayout(
  own: Ref<HTMLElement | null>,
  dock: Ref<DockMetrics | null>,
  side: CornerSide,
): Ref<CornerLayout> {
  const layout = ref<CornerLayout>({ lift: 0, maxWidth: null });
  let observer: ResizeObserver | null = null;
  /** 收窄前的自然宽度：`max-width` 是我们自己写的，量回来会把结果越收越小。 */
  let naturalWidth = 0;

  /**
   * 只在**算出不同结果**时赋值。
   *
   * `measure()` 会被 resize、坞变化、自身尺寸变化反复调用，每次都写一个新对象等于
   * 每次触发一轮重渲染。这不是洁癖：画布正把节点一个一个塞进 Vue Flow 时，一次多
   * 余的重渲染会让正在追加的节点丢一个（`tests/canvas-preview.spec.ts` 的"生成过程
   * 中真的长出节点"就是这样红的——期望 2 个、实际 1 个）。
   */
  function commit(next: CornerLayout): void {
    const current = layout.value;
    if (current.lift === next.lift && current.maxWidth === next.maxWidth) return;
    layout.value = next;
  }

  function measure(): void {
    const el = own.value;
    if (!el) {
      naturalWidth = 0;
      commit({ lift: 0, maxWidth: null });
      return;
    }
    const rect = el.getBoundingClientRect();
    // 自己已经被收窄过：用一个"没有收窄时"的宽度重建右缘，否则判据会自我压缩。
    const ownRect = layout.value.maxWidth === null
      ? rect
      : { left: rect.left, right: rect.left + naturalWidth };
    if (layout.value.maxWidth === null && rect.width > 0) naturalWidth = rect.width;

    commit(cornerLayout(ownRect, dock.value, side, window.innerWidth));
  }

  // `ResizeObserver` 在 jsdom 里没有；量不到就退化成"贴底、不限宽"，界面上少一次
  // 让位，不是错误（与 `ChatDock` 那边同一个口径）。
  if (typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(measure);
    watch(own, el => {
      observer?.disconnect();
      if (el) observer?.observe(el);
      measure();
    }, { immediate: true, flush: 'post' });
  } else {
    watch(own, measure, { immediate: true, flush: 'post' });
  }

  // 坞的左右缘随视口宽度与抽屉开合变化，那两种情况都不一定改变坞的**尺寸**，
  // 所以不能只靠 `ResizeObserver`。
  watch(dock, measure, { flush: 'post' });
  // 提示条的内容变长会改变自己的宽度（进而改变右缘），所以它自己也要跟着量。
  watch(() => own.value?.scrollWidth, measure, { flush: 'post' });
  onMounted(() => {
    window.addEventListener('resize', measure);
    measure();
  });
  onBeforeUnmount(() => {
    window.removeEventListener('resize', measure);
    observer?.disconnect();
    observer = null;
  });

  return layout;
}
