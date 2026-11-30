/**
 * 画布上一个节点此刻该画「原文」还是「译文」——这一小段是纯函数，单测钉得住。
 *
 * ## 为什么它不在 store 里
 *
 * 译文状态（`translations` / `translationLang`）已经在 `stores/mindmap.ts` 里了，而
 * **节点数据的构造**（`nodes` computed）刻意不依赖它们：那样切一次语言就会重建整份
 * `FlowNode[]`，坐标虽然一样、引用却变了，而 `tests/translate.spec.ts` 用引用相等钉着
 * "切语言不重算布局"。所以这里不把译文塞进 `MindNodeData`，而是让渲染层（`MindNode`）
 * 按 id 直接查那张旁路表——查表不进 `nodes` 的依赖，引用一次都不变。
 *
 * ## 三条判据，顺序有意义
 *
 * 1. **开关没开 → 画原文。** 「看译文」是一个显式动作，不是默认状态：绝大多数会话
 *    用不到翻译，画布不该因为用户展开过一次面板就永远说英文。
 * 2. **有译文但 `stale` → 画原文，并标出来。** 过期的译文是"给上一版源文案写的"，把它
 *    画在节点上等于对用户撒谎——他看到的既不是当前内容、也不是当前内容的译文。这也
 *    正是后端"不删、不自动重译、只标 stale"那条决定的界面侧写法：**过期就退回原文，
 *    让待办留在面板里**。
 * 3. **有译文且没过期 → 画译文。** 这才是"这张图在另一种语言里的读法"。
 *
 * ## 截断为什么按字符数而不是按宽度
 *
 * 节点的几何是布局算出来的（180×48，见 `layout/tidy.ts::NODE_SIZE`），**宽度不能为了
 * 一句话去改**——坐标是协作共享状态。所以框里能画多少字只能靠 CSS 的 `line-clamp-2`
 * 兜底，而这里的字符上限只负责一件事：别把四百个字符塞进 `title` 与悬停卡片之外还
 * 指望它显示。中文原文的 24 字上限（`TRUNCATE_CHARS`）是为中文定的，英文按字符数
 * 一眼就截断，所以译文单独一档。
 */
import { inject, provide, ref } from 'vue';
import type { InjectionKey } from 'vue';

import type { NodeTranslation } from '../api/types';

/**
 * 画布是否显示译文。
 *
 * **模块级单例**而不是 Pinia 状态：它的寿命与 `translationLang` 一样（刷新就回原文），
 * 而放进 store 会让"切语言"多一条改动路径，也就多一次与协作同步互相干扰的机会。
 * 写入方只有 `MapTranslate`（用户在面板上拨开关），读者只有 `MindNode`。
 */
export const showTranslatedLabels = ref(false);

/**
 * 译文在节点框里最多画多少个字符。
 *
 * 这个数是**实测**出来的，不是拍的。真跑两张图（80 节点那张 + 一张专门造的长标题图）：
 *
 * - 英文译文平均 31 字符、最长 62；同一把尺子量中文原文，80 条里 74 条**一行**就够。
 *   也就是说英文字面上就是中文的两倍长，而框是 180×48，不会为一句译文去改几何
 *   （坐标是协作共享状态，改一次全图重排）。
 * - 12px 字号、`line-clamp-3`、154px 可用宽度下，一行约 26 个字符、三行约 78 个。
 *   取 80 让"三行放得下的"一条都不必提前加省略号，放不下的由 CSS 裁——**裁剪发生在
 *   看得见的地方**（省略号），而不是被字符串截断悄悄吃掉。
 */
export const TRANSLATED_TITLE_CHARS = 80;

/** 一个节点这一刻的标题呈现。 */
export interface NodeLabelView {
  /** 真正画在框里的字。 */
  text: string;
  /** 框里这句话是译文吗。 */
  translated: boolean;
  /** 有译文、但对应的是旧源文案（于是框里退回原文）。 */
  stale: boolean;
  /** 译文语向（`translated` 时非空；stale 时也带上，面板与读屏要说出"哪条过期了"）。 */
  lang: string | null;
  /** 悬停时给完整信息：原文 + （有译文时）译文。 */
  title: string;
}

/**
 * 按字符（码点）截断，超出加省略号。
 *
 * 用 `Array.from` 而不是 `slice`：中文与 emoji 都是一个码点一个字，而 `slice` 按 UTF-16
 * 单元切，会把代理对切一半、在界面上留一个方块。
 */
function clip(text: string, limit: number): string {
  const chars = Array.from(text.trim());
  return chars.length > limit ? `${chars.slice(0, limit).join('')}…` : chars.join('');
}

/** 组装 `title`：原文永远在里面，译文附在后面。 */
function describe(source: string, translation: NodeTranslation | null, stale: boolean): string {
  if (!translation) return source;
  const head = stale ? `译文（原文已改，暂不显示）：${translation.label}` : `译文：${translation.label}`;
  return `${source}\n\n${head}`;
}

export interface NodeLabelInput {
  /** 节点此刻画着的短标题（已按中文口径截断，`displayTitle` 的结果）。 */
  shown: string;
  /** 完整原文（`MindNodeData.fullLabel`）。 */
  source: string;
  /** 这条节点的译文；没有就是 `null`。 */
  translation: NodeTranslation | null;
  /**
   * 这份译文是哪条语向的。
   *
   * **不在 `NodeTranslation` 上**：那条记录是"一个节点在一条语向下的译文"，语向由
   * 查询参数决定（`GET …/translations?lang=`），所以它不重复存在每一行里。界面要显示
   * 语言（角标 `EN`）就得把查询时的语向一起带进来。
   */
  lang?: string | null;
  /** 用户有没有拨开「看译文」。 */
  show: boolean;
}

export function nodeLabelView(input: NodeLabelInput): NodeLabelView {
  const { shown, source, translation, show } = input;
  if (!translation) {
    return { text: shown, translated: false, stale: false, lang: null, title: source };
  }
  const lang = input.lang ?? null;
  if (!show) {
    return { text: shown, translated: false, stale: false, lang, title: describe(source, translation, false) };
  }
  if (translation.stale) {
    // 过期译文不画在框里，但**要说出来**：用户看到的是原文，而"这条有一份过期的译文"
    // 这件事只在面板里看得见——所以 title 里带上它，hover 一次就能读到。
    return { text: shown, translated: false, stale: true, lang, title: describe(source, translation, true) };
  }
  return {
    text: clip(translation.label, TRANSLATED_TITLE_CHARS),
    translated: true,
    stale: false,
    lang,
    title: describe(source, translation, false),
  };
}

// ---------------------------------------------------------------------------
// 谁把译文递给节点：`provide/inject`，而不是 store，也不是新 props
// ---------------------------------------------------------------------------
//
// 三条路都试过，只有这条同时满足三件事：
//
// 1. **不碰 `MindNodeData`。** 把译文塞进节点数据就得改 `nodes` computed，而它一旦
//    依赖 `translations`，切一次语言就重建整份 `FlowNode[]`——坐标不变、引用变了，
//    正好推翻"切语言不重算布局"那条用例所要钉的性质。
//
// 2. **不让 `MindNode` 依赖 Pinia。** 它在这条链上一直是纯展示组件（props + emit），
//    十来个单测直接 `mount(MindNode, { props })` 裸挂、不装 Pinia。组件内部改成
//    `useMindMapStore()` 会让那些用例全部红在一个与它们无关的地方——"没有 active
//    Pinia"——而那不是它们要证明的事。
//
// 3. **默认什么都查不到。** 没有 provider 时 `useNodeTranslation()` 回一份空实现，
//    于是任何没挂画布的用法（单测、导出预览）拿到的都是原文，行为与加这个功能之前
//    逐字节相同。

/** 一个节点向它的容器要译文的那组问题。全是函数：读的那一刻必须能追踪到响应式依赖。 */
export interface NodeTranslationSource {
  /** 这条节点在**当前语向**下的译文；没有、或用户没在看译文，都是 `null`。 */
  get(id: string): NodeTranslation | null;
  /** 用户有没有拨开「看译文」。 */
  show(): boolean;
  /** 当前语向（`en` / `ja` …），没在看译文时是 `null`。角标上的那两个字母用它。 */
  lang(): string | null;
}

/** 没有 provider 时的回答：永远原文。 */
const NO_TRANSLATION: NodeTranslationSource = {
  get: () => null,
  show: () => false,
  lang: () => null,
};

const NODE_TRANSLATION_KEY: InjectionKey<NodeTranslationSource> = Symbol('mindmap.nodeTranslation');

/** 画布那一层调用：把"按 id 查译文"这件事交给 `MindNode`。 */
export function provideNodeTranslation(source: NodeTranslationSource): void {
  provide(NODE_TRANSLATION_KEY, source);
}

/** 节点那一层调用。没有 provider 时是空实现（见上面第 3 条）。 */
export function useNodeTranslation(): NodeTranslationSource {
  return inject(NODE_TRANSLATION_KEY, NO_TRANSLATION);
}
