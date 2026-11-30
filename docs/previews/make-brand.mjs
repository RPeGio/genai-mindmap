/**
 * 从矢量出品牌位图。两组：
 *
 *   ./logo.svg         → logo-<n>.png      大尺寸（180 / 512），用于 og、PWA、iOS 主屏
 *   ./logo-small.svg   → favicon-<n>.png   小尺寸（16 / 32 / 48），用于标签页
 *
 * 为什么分两组源：logo.svg 是原图描出来的，里面有纸、三条字、一个链条。缩到 16px
 * 时这些加起来只占 6×5 个像素，糊成一块灰——实测就是一团看不清的绿。小尺寸版
 * （logo-small.svg）按同一构成重画，每根笔画 ≥2.5px（32 网格），16px 下还站得住。
 *
 * 为什么用真浏览器而不是 PIL 缩放：位图缩到 16 等于拿 78 个像素凑 1 个，笔画会烂；
 * 让 Chrome 在目标尺寸上直接栅格化矢量，16px 也是一条一条算出来的。
 *
 * 为什么套一层 HTML 而不是直接 goto(svg)：SVG 根节点写着 width=1024，直接打开时
 * 浏览器按 1024 布局，16px 视口只截到左上角——第一版就这么生成了一张全白图。
 *
 * 用法：node docs/previews/make-brand.mjs
 */
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { EnvError, REPO, findChrome, loadPlaywright } from '../acceptance-scripts/journey-lib.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));

// 站点根 = 仓库根，这样 `/frontend/public/brand/…` 与预览站命中同一份文件，
// 不需要再维护第二套路径映射。
const ROOT = REPO;

/**
 * 三套源与各自的输出尺寸。
 *
 * `name` 单独给是为了 16 这一档：它用的不是 `logo-small.svg` 的等比缩小，而是
 * `logo-tiny.svg`（另画的一版，少一颗节点、少一条字），但**文件名必须还是
 * `favicon-16.png`** —— `index.html` 与 ICO 打包都按 `<尺寸>.png` 找它，
 * 文件名叫成 `favicon-16-16.png` 就变成两个都不认得。
 */
const SETS = [
  { svg: 'logo.svg', prefix: 'logo', sizes: [180, 512] },
  { svg: 'logo-small.svg', prefix: 'favicon', sizes: [32, 48] },
  { svg: 'logo-tiny.svg', prefix: 'favicon', sizes: [16], name: () => 'favicon-16' },
];

const MIME = { '.svg': 'image/svg+xml', '.png': 'image/png', '.html': 'text/html; charset=utf-8' };

/**
 * 包一层的空页面。**必须走 URL，不能用 `page.setContent`**：`setContent` 的基准
 * 地址是 `about:blank`，`<img src="/frontend/…">` 会被解析成 `file:///…`，图片
 * 永远不 complete——第一版卡在这里等满 30 秒超时。
 */
const square = (svgUrl) => `<!doctype html><meta charset="utf-8">
<style>html,body{margin:0;background:transparent;overflow:hidden}img{display:block;width:100%;height:100%}</style>
<img id="mark" src="${svgUrl}" alt="">`;

function serve() {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1');
    const rel = decodeURIComponent(url.pathname).replace(/^\/+/, '');
    if (rel === '__square.html') {
      const svgUrl = url.searchParams.get('src') ?? '/frontend/public/brand/logo.svg';
      res.writeHead(200, { 'content-type': MIME['.html'] }).end(square(svgUrl));
      return;
    }
    const file = path.resolve(ROOT, rel);
    // 目录穿越：请求必须落在仓库根之内
    if (!file.startsWith(ROOT + path.sep)) {
      res.writeHead(403).end('forbidden');
      return;
    }
    fs.readFile(file, (err, buf) => {
      if (err) {
        res.writeHead(404).end('not found');
        return;
      }
      res.writeHead(200, { 'content-type': MIME[path.extname(file)] ?? 'application/octet-stream' });
      res.end(buf);
    });
  });
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      resolve({
        url: `http://127.0.0.1:${server.address().port}/`,
        close: () => new Promise(done => server.close(done)),
      });
    });
  });
}

async function main() {
  const brand = path.join(ROOT, 'frontend', 'public', 'brand');
  const missing = SETS.filter(s => !fs.existsSync(path.join(brand, s.svg)));
  if (missing.length) {
    throw new EnvError(
      `缺 ${missing.map(m => m.svg).join(' / ')}：logo.svg 由 python docs/previews/trace_logo.py 生成，`
      + 'logo-small.svg 是手写的',
    );
  }

  const server = await serve();
  const { chromium } = loadPlaywright();
  const browser = await chromium.launch({ executablePath: findChrome() });

  try {
    for (const set of SETS) {
      for (const size of set.sizes) {
        const ctx = await browser.newContext({
          viewport: { width: size, height: size },
          // 位图要的是"这个尺寸上的一像素就是一像素"，不能用 2× 采样再缩，
          // 那会把 16px 的笔画糊成灰。
          deviceScaleFactor: 1,
        });
        const page = await ctx.newPage();
        const src = `/frontend/public/brand/${set.svg}`;
        await page.goto(`${server.url}__square.html?src=${encodeURIComponent(src)}`, { waitUntil: 'load' });
        // 图片解码完再截，否则会拍到空白帧
        await page.waitForFunction(() => {
          const img = document.getElementById('mark');
          return img && img.complete && img.naturalWidth > 0;
        });
        const out = path.join(brand, `${set.name?.(size) ?? `${set.prefix}-${size}`}.png`);
        await page.screenshot({ path: out, omitBackground: true });
        process.stdout.write(`  ${set.svg} @ ${size}px → ${path.relative(REPO, out)}\n`);
        await ctx.close();
      }
    }
  } finally {
    await browser.close();
    await server.close();
  }
}

main().catch(err => {
  if (err instanceof EnvError) {
    process.stderr.write(`\n环境不满足：${err.message}\n`);
    process.exit(2);
  }
  process.stderr.write(`\n${err?.stack ?? err}\n`);
  process.exit(1);
});
