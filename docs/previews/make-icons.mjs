#!/usr/bin/env node
/* ============================================================================
 * 把品牌 SVG 从 `frontend/public/brand/` 展开成 `docs/previews/brand-icons.css`。
 *
 *     node docs/previews/make-icons.mjs            # 重新生成
 *     node docs/previews/make-icons.mjs --check    # 只校验有没有过期，过期退出 1
 *
 * 为什么需要这一步（而不是 CSS 里直接 `url("../../frontend/public/brand/x.svg")`）：
 *
 * 直接引用在 http 下没问题，但**用 `file://` 打开预览页时 Chrome 把外部 SVG
 * 当跨源资源拦掉**，`mask-image` 取不到图，图标整块消失——不是"没颜色"，
 * 是"语音按钮变成看不见的可点区域、提交按钮变成一块纯色圆"。
 * 内置成 data URI 之后没有跨源这回事。
 *
 * 代价：svg 内容被复制了一份，源文件改了这里不会自动跟。所以有 `--check`。
 * 判据必须取在 `git ls-files` 里——两个文件都在，干净 checkout 上也成立。
 *
 * 转换是机械的、不留手工痕迹：去掉 XML 声明与根节点的 `style`（那是 Lottie
 * 导出带的 `width:100%;height:100%;transform:translate3d(...)`，在遮罩里没有
 * 意义且会把内容顶偏），其余原样保留。颜色不动——遮罩只看 alpha。
 * ========================================================================= */

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(HERE, "..", "..");
const BRAND = path.join(REPO_ROOT, "frontend", "public", "brand");
const OUT = path.join(HERE, "brand-icons.css");

/** 类名 → [源文件名, 图标尺寸]。
 *  尺寸是"这个图标该多大"，不是源文件的 width 属性：三个 20px 的线性图标
 *  在 32px 圆里按 17~18px 放，reasoning 那枚细节密，13px 才不糊。 */
const ICONS = [
  ["submit", "submit.svg", "17px"],
  ["image", "image.svg", "11px"],
  ["mic", "mic.svg", "18px"],
  ["reasoning", "reasoning.svg", "13px"],
  // 左抽屉脚上那四颗「更多操作」。12px 与按钮字号齐平：按钮高 26、字号 12，
  // 图标放大到 14 就会成为这一行最高的东西，把按钮顶到 28、四颗排下来多占一行。
  ["import", "import.svg", "12px"],
  ["export", "export.svg", "12px"],
  ["knowledge-base", "knowledge-base.svg", "12px"],
  ["preference", "preference.svg", "12px"],
  // 画布工具条第三组：导图朝向。四颗都是双人字，方向只由朝向表达，
  // 不用「箭头 + 一条轴」那种自造图形——自造图形会和视档组的「适应宽度」撞形，
  // 两组隔一条分隔线并排摆着，用户读不出哪颗改视图、哪颗改结构。
  // 16px：工具条按钮 28px，图标 16 是这一档的通用值（顶栏 32px 用 18）。
  ["chevron-right", "chevrons-right.svg", "16px"],
  ["chevron-left", "chevrons-left.svg", "16px"],
  ["chevron-down", "chevrons-down.svg", "16px"],
  ["chevron-up", "chevrons-up.svg", "16px"],
];

function toDataUri(svg) {
  const cleaned = svg
    .replace(/<\?xml[^>]*\?>/g, "")
    .replace(/\s+/g, " ")
    .trim()
    // 根节点的 style：Lottie 导出会带 width/height/transform，在遮罩里无意义
    .replace(/(<svg\b[^>]*?)\sstyle="[^"]*"/, "$1");

  // 只转义会破坏 CSS url() 或 data URI 的字符。
  // 尖括号与井号必须转；引号换成单引号（CSS 里用双引号包 url）。
  const encoded = cleaned
    .replace(/"/g, "'")
    .replace(/</g, "%3C")
    .replace(/>/g, "%3E")
    .replace(/#/g, "%23")
    .replace(/\s{2,}/g, " ");

  if (/[<>"\n]/.test(encoded)) {
    throw new Error("data URI 里还有未转义的字符，会让 CSS 解析当场断掉");
  }
  return `data:image/svg+xml,${encoded}`;
}

function render() {
  const parts = ICONS.map(([name, file, size]) => {
    const full = path.join(BRAND, file);
    if (!fs.existsSync(full)) {
      throw new Error(`缺源文件：${path.relative(REPO_ROOT, full)}`);
    }
    const uri = toDataUri(fs.readFileSync(full, "utf8"));
    return `.ico-${name} {\n  --ico: ${size};\n  --ico-src: url("${uri}");\n}`;
  });

  return `/* ============================================================================
 * 02 · 品牌图标（**生成文件，别手改**）
 *
 * 由 \`docs/previews/make-icons.mjs\` 从 \`frontend/public/brand/*.svg\` 生成：
 *
 *     node docs/previews/make-icons.mjs
 *     node docs/previews/make-icons.mjs --check   # 只校验有没有过期
 *
 * 为什么要把 svg 内容搬进 data URI，而不是直接 \`url("../../frontend/public/brand/x.svg")\`：
 *
 * 直接引用在 http 下是好的（\`shot.mjs\` 起的服务、\`npm run dev\` 都没问题），
 * 但**用 \`file://\` 打开预览页时 Chrome 会把外部 SVG 当跨源资源拦掉**——
 * \`mask-image\` 取不到图，图标直接是空的。这不是"降级成没颜色"，是"整块消失"：
 * 语音按钮变成一个看不见的可点区域，提交按钮变成一块纯色圆。
 *
 * 用 \`<img>\` 也不成立：那三个 SVG 写的是 \`stroke="currentColor"\`，作为独立文档
 * 加载时 \`currentColor\` 解析成黑色，永远不跟着按钮的 \`color\` 走；而
 * \`reasoning.svg\` 是 Lottie 导出的，颜色被写死成 \`rgb(15,17,20)\`，连属性都改不动。
 *
 * 遮罩 + data URI 把两件事一起解决：内置文本没有跨源问题，遮罩只看 alpha，
 * 颜色由 \`background-color: currentColor\` 给。代价是内容被复制了一份——所以
 * 有 \`--check\` 盯着它别和源文件走散。
 * ========================================================================= */

${parts.join("\n\n")}
`;
}

const next = render();

if (process.argv.includes("--check")) {
  const current = fs.existsSync(OUT) ? fs.readFileSync(OUT, "utf8") : "";
  if (current !== next) {
    console.error(
      "docs/previews/brand-icons.css 与 frontend/public/brand/*.svg 不一致。\n" +
        "跑 `node docs/previews/make-icons.mjs` 重新生成。",
    );
    process.exit(1);
  }
  console.log("brand-icons.css 与源文件一致");
} else {
  fs.writeFileSync(OUT, next);
  console.log(`已写入 ${path.relative(REPO_ROOT, OUT)}`);
}
