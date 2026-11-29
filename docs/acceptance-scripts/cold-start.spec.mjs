/**
 * cold-start.spec —— 从 `git clone` 到浏览器里第一张图。
 *
 * ## 它问的问题与 `journey.spec` 不是同一个
 *
 * `journey.spec` 证明的是"**服务已经在跑之后**，产品能出一张能用的图"。它开头就
 * `requireServices()`——前后端不在就退出 2。也就是说它默认了那份最贵的劳动：
 * 有人已经把仓库拿下来、把依赖装好、把服务起起来了。
 *
 * 而"用户能不能把它跑起来"这条今天仍然是零覆盖。判词（`bf414eda` 那一轮）：
 *
 *   "`journey.spec` 证明不了'用户能把它跑起来'……`cold-start.spec` 比
 *    `journey.spec` 更该存在 —— 它是唯一能回答'明天交给他能不能用'的闸。"
 *
 * 所以这道闸从**一个空目录**开始，只做 `docs/QUICKSTART.md` 允许的事，最后在
 * 浏览器里拿到一张图。
 *
 * ## 立身之本：它不许知道文档之外的事
 *
 * 这是这道闸唯一难做的地方，也是最容易做废的地方：只要你"顺手补一句"（补一条
 * `pip install -e .`、补一个 `mkdir`、补一次"先把表建了"），它就再也测不出
 * 文档缺什么了——它测的是**你自己知道的路**，不是**文档给的路**。
 *
 * 两条硬规矩，代码里都能查：
 *
 *   1. 每条命令都带一句 `doc`：它在 QUICKSTART 里的**逐字原文**。开跑之前先把
 *      这些原文在文档里 `includes` 一遍；找不到就立刻退出 1，并且说清是"文档
 *      删了这一步"还是"脚本没跟上"。**双向绑定**：文档改了措辞而脚本没改，
 *      这道闸自己会红——它不许悄悄漂。
 *   2. 除了文档步骤，脚本只允许做两类事，都在报告里单独列、且都不产生"步骤"：
 *      · `maintenance`：环境探针（git/python/node/npm 在不在、端口空不空）与
 *        收尾清理（杀掉自己起的两个窗口）。它们不是用户要做的事。
 *      · `probe`：断言怎么读界面（DOM 选择器、`data-test` 属性）。**这是脚本
 *        的自由，不是步骤的补充**——判据的实现方式可以私有，"该做什么"必须公开。
 *
 * 界线一句话：**"做什么"只许来自文档，"怎么验"可以由脚本自己决定。**
 *
 * ## 为什么是 `git clone` 而不是 `ls-files` 物化树
 *
 * 物化树（`git ls-files` 逐份复制）快、也不要网络，但它测不到三件事，而这三件
 * 恰好都是"A 拿到的东西"与"我手里的东西"之间的差：
 *
 *   · `.gitignore` 写错了（某个必要文件被忽略）—— 物化树按 `ls-files` 走，
 *     被忽略的文件本来就不在里面，于是错的和对的看起来一样；
 *   · 某个必要文件**没入库**（只在某人工作区里）—— `ls-files` 也看不见；
 *   · 仓库的历史/体积本身（clone 的耗时里含它）。
 *
 * `git clone` 是"用户真正做的那个动作"，所以它本身就是被测对象。代价是慢一点
 * （本机实测 24 MB 的库、0.8 秒，可忽略）与"要一个可 clone 的源"（默认取本仓
 * 的路径，`--repo` 可指向远端；**本地路径 clone 不需要网络**）。
 *
 * ## 跑位：与 `journey.spec` 同一条 —— 手动触发，不进 push 门
 *
 * 它要装依赖（`pip install` 里含 torch，几分钟）、要起两个服务、要开浏览器。
 * 放进 push 门等于每次 push 烧掉十几分钟，而且它的红大半是"环境没装好"，那种
 * 红在 push 门里会很快被人加豁免——一旦加了豁免，它就再也拦不住"文档漏了
 * 一步"这个真问题。什么时候必须跑见 `docs/COLD-START.md` §「什么时候跑」。
 *
 * ## 用法
 *
 *   node docs/acceptance-scripts/cold-start.spec.mjs               # 全流程
 *   node docs/acceptance-scripts/cold-start.spec.mjs --keep        # 留目录 + 留浏览器窗口
 *   node docs/acceptance-scripts/cold-start.spec.mjs --repo=<路径或 URL>
 *
 * 退出码：0 全绿 / 1 某一步红了（文档漏步骤，或产品坏了）/ 2 环境不满足。
 * 三种分开的理由与 `journey.spec` 相同：后两种的"下一步该做什么"完全不同。
 */
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';

import { EnvError, READ_CANVAS, REPO, findChrome, loadPlaywright, sleep } from './journey-lib.mjs';

// ---------------------------------------------------------------- 判据来源

const QUICKSTART = path.join(REPO, 'docs', 'QUICKSTART.md');
const DOC = fs.readFileSync(QUICKSTART, 'utf8');

/**
 * 文档里那句命令必须逐字存在。
 *
 * 这是"不许补步骤"的**机器判据**，不是注释里的自我约束：只要文档把这一步删了、
 * 或改了写法，这一条就会红，红的时候说的是"文档与脚本脱钩"，而不是"环境坏了"。
 */
function assertDoc(quote, note) {
  if (DOC.includes(quote)) return;
  throw new EnvError(
    `QUICKSTART 里找不到这一句：\n    ${quote}\n`
    + `（脚本把它当作"${note}"的出处。两种可能，都必须先对齐：\n`
    + '  ① 文档删掉了这一步 —— 那脚本就该删掉它，并且要在 COLD-START.md 里记下"为什么少了一步"；\n'
    + '  ② 文档改了措辞 —— 那脚本要跟着改，不许留着一个只有脚本知道的旧写法。）',
  );
}

/**
 * 文档步骤表。每一条的 `doc` 都是 QUICKSTART 的逐字片段。
 *
 * ★ 这里**不许**出现文档没写的命令。想加的时候先问一句："QUICKSTART 里写了
 *   吗？"——没写就说明文档漏了，那正是这道闸要报的东西；不许在这里补。
 */
const DOC_STEPS = [
  { id: '1. 拿到代码', quote: 'git clone', why: '第 1 步' },
  { id: '2. 装后端依赖', quote: 'python -m venv .venv', why: '第 2 步' },
  { id: '2b. 装后端依赖', quote: 'pip install -r requirements.txt', why: '第 2 步' },
  { id: '3. 装前端依赖', quote: 'npm ci', why: '第 3 步' },
  { id: '4. 一条命令起服务', quote: 'backend\\scripts\\start-dev.bat', why: '第 4 步' },
  { id: '5. 打开页面', quote: '打开 **http://127.0.0.1:5173**', why: '第 5 步' },
  { id: '5b. 贴材料', quote: '点「添加文本到来源」', why: '第 5 步（贴材料那条路）' },
  { id: '5c. 写主题', quote: '然后还要写一句主题', why: '第 5 步（纯粘贴的文本没有标题）' },
  { id: '5d. 保存', quote: '点一次 ☰ →「保存」', why: '第 5 步判据第 3 条' },
  { id: '5e. 从历史打开', quote: '从 ☰ 的历史列表里**打开**它', why: '第 5 步判据第 3 条' },
];

// ---------------------------------------------------------------- 参数

function parseArgs(argv) {
  const opts = {
    repo: REPO,
    keep: false,
    backendPort: 8000,
    webPort: 5173,
    landTimeoutSec: 240,
    dir: null,
    out: null,
    topic: null,
  };
  for (const arg of argv) {
    if (arg === '--keep') opts.keep = true;
    else if (arg.startsWith('--repo=')) opts.repo = arg.slice(7);
    else if (arg.startsWith('--dir=')) opts.dir = arg.slice(6);
    else if (arg.startsWith('--out=')) opts.out = arg.slice(6);
    else if (arg.startsWith('--topic=')) opts.topic = arg.slice(8);
    else if (arg.startsWith('--backend-port=')) opts.backendPort = Number(arg.slice(15));
    else if (arg.startsWith('--web-port=')) opts.webPort = Number(arg.slice(11));
    else if (arg.startsWith('--land=')) opts.landTimeoutSec = Number(arg.slice(7));
    else if (arg === '--help' || arg === '-h') {
      console.log('node docs/acceptance-scripts/cold-start.spec.mjs [--repo=<路径|URL>] [--keep] [--dir=…] [--out=…] [--topic=…] [--backend-port=8000] [--web-port=5173] [--land=240]');
      process.exit(0);
    } else {
      throw new EnvError(`不认识的参数：${arg}（--help 看用法）`);
    }
  }
  return opts;
}

// ---------------------------------------------------------------- 结果与计时

const results = [];

function record(id, ok, detail, ms) {
  results.push({ id, ok, detail, ms: ms ?? null });
  const mark = ok ? '✓' : '✗';
  const took = ms == null ? '' : ` ${(ms / 1000).toFixed(1)}s`;
  console.log(`  ${mark} ${id}${took}${ok ? '' : `\n      ${detail}`}`);
  return ok;
}

// ---------------------------------------------------------------- 子进程

/**
 * 跑一条命令，输出进日志文件，**不留管道**。
 *
 * 为什么不用 `stdio: 'pipe'`：① 本仓的沙箱里 Node 的子进程管道会 EPERM；
 * ② 更要紧的是 `start-dev.bat` 用 `start` 拉了两个 `cmd /k` 窗口，窗口会继承
 *    父进程的管道写端——父进程退了管道也不关，谁在等 EOF 谁就永远等下去
 *    （本机实测：`cmd /c start-dev.bat` 在管道下 240 秒不返回，写进文件后 3 秒返回）。
 */
function runToLog(cmd, args, { cwd, logFile, onLine } = {}) {
  return new Promise((resolve) => {
    const fd = fs.openSync(logFile, 'a');
    const t0 = Date.now();
    let child;
    try {
      child = spawn(cmd, args, { cwd, stdio: ['ignore', fd, fd], windowsHide: true });
    } catch (error) {
      fs.closeSync(fd);
      resolve({ code: -1, ms: Date.now() - t0, error });
      return;
    }
    child.on('error', (error) => {
      fs.closeSync(fd);
      resolve({ code: -1, ms: Date.now() - t0, error });
    });
    child.on('close', (code) => {
      fs.closeSync(fd);
      resolve({ code: code ?? -1, ms: Date.now() - t0 });
    });
    if (onLine) onLine(child);
  });
}

function tail(file, lines = 15) {
  try {
    const text = fs.readFileSync(file, 'utf8');
    return text.split(/\r?\n/).filter(Boolean).slice(-lines).join('\n');
  } catch {
    return '(没有日志)';
  }
}

/** 端口有没有人在听。**只连不看**：netstat 的输出要读管道，沙箱里那是 EPERM。 */
function isListening(port) {
  return new Promise((resolve) => {
    const socket = net.connect({ host: '127.0.0.1', port });
    const done = (value) => { socket.destroy(); resolve(value); };
    socket.setTimeout(700);
    socket.on('connect', () => done(true));
    socket.on('timeout', () => done(false));
    socket.on('error', () => done(false));
  });
}

async function waitHttp(url, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(url, { signal: AbortSignal.timeout(3000) });
      if (res.ok) return true;
    } catch {
      /* 还没起 */
    }
    await sleep(500);
  }
  return false;
}

// ---------------------------------------------------------------- 环境探针（maintenance）

function which(cmd) {
  // `where` 的输出要读管道，所以只看退出码。
  const r = spawnSync(process.env.ComSpec ?? 'cmd.exe', ['/d', '/c', `where ${cmd}`], { stdio: 'ignore' });
  return r.status === 0;
}

function preflight(opts) {
  if (process.platform !== 'win32') {
    throw new EnvError(
      '这道闸只在 Windows 上跑：QUICKSTART 第 4 步是一条 `.bat`，'
      + 'cold-start 的可执行形态就是 Windows。'
      + 'macOS / Linux 的那条路是 `docker compose`（QUICKSTART 第 6 节，且它自己声明未在本机验证）——\n'
      + '那条路要另写一道闸，不能假装这一道覆盖了它。',
    );
  }
  // 查这四样，**不查 `psql`**：QUICKSTART 的前置是"装 PostgreSQL"，而第 4 步明确写着
  // 脚本会"PATH 优先，退回到 `C:\Program Files\PostgreSQL\*\bin`"——也就是说
  // "psql 不在 PATH 上"是文档**允许**的状态（Windows 安装包默认就这样）。第一版
  // 在这里查了 `psql`，于是这台机器上直接退出 2，而那台机器明明能起服务：
  // **判据比文档更严，等于自己造了一条文档没有的门槛**。PG 通不通由第 4 步判，
  // 它会给三条常见原因。
  const missing = ['git', 'python', 'node', 'npm'].filter(c => !which(c));
  if (missing.length) {
    throw new EnvError(
      `环境里缺这些命令：${missing.join('、')}\n`
      + 'QUICKSTART 的"前置：你要装三个东西"要求 Python / Node.js / PostgreSQL，'
      + '再加上 git 本身（第 1 步就是 `git clone`）。装完再跑。',
    );
  }
  // clone 取的一定是已提交的 HEAD，不是工作区。提醒一句，否则"我刚改的怎么没生效"
  // 会浪费半小时。（`git status` 的输出要读管道，沙箱里那是 EPERM，所以这里不读它。）
  console.log('  提示：clone 取的是已提交的 HEAD，不是工作区；刚改的东西要先提交才测得到。');
}

async function ensurePortsFree(opts) {
  const busy = [];
  for (const [name, port] of [['后端', opts.backendPort], ['前端', opts.webPort]]) {
    if (await isListening(port)) busy.push(`${name} ${port}`);
  }
  if (busy.length) {
    throw new EnvError(
      `${busy.join('、')} 已经被占用了。这道闸要在一个干净起点上起自己的两个服务，`
      + '端口被占时它无法判断"起没起来"是它自己起的还是别人的。\n'
      + '  先关掉正在跑的那一份（关掉那两个窗口，或 netstat -ano | findstr :8000）。',
    );
  }
}

/**
 * 收尾：杀掉本脚本起的两个服务。两条路都走，因为各有各的盲点：
 *
 *   · **按端口持有者杀**（`Get-NetTCPConnection`）——准，主路；
 *   · **按窗口标题杀**（`taskkill /FI WINDOWTITLE`）——清掉空掉的 `cmd /k` 壳。
 *
 * **不按进程名杀**（python / node）：那会杀掉别人的编辑器、别的检出、以及我自己。
 * 第一版只按窗口标题，实测**没杀掉**（脚本结束后 8000 与 5173 仍被占），所以端口那条
 * 是主路，标题那条只是补刀。
 */
function killOurServices(opts) {
  const byPort = [opts.backendPort, opts.webPort]
    .map(port => `Get-NetTCPConnection -LocalPort ${port} -State Listen -ErrorAction SilentlyContinue`
      + ' | Select-Object -ExpandProperty OwningProcess -Unique'
      + " | ForEach-Object { taskkill /PID $_ /T /F }")
    .join('; ');
  spawnSync('powershell.exe', ['-NoProfile', '-Command', byPort], { stdio: 'ignore', windowsHide: true });
  for (const title of ['genai-mindmap · backend', 'genai-mindmap · frontend']) {
    spawnSync(process.env.ComSpec ?? 'cmd.exe',
      ['/d', '/c', `taskkill /FI "WINDOWTITLE eq ${title}*" /T /F`],
      { stdio: 'ignore', windowsHide: true });
  }
}

// ---------------------------------------------------------------- 步骤

function buildPlan(opts, dirs) {
  const cloneDir = dirs.clone;
  const log = name => path.join(dirs.logs, `${name}.log`);

  return [
    {
      id: '1. 拿到代码',
      async run() {
        // 文档只给了 `git clone <仓库地址> genai-mindmap`，地址由 `--repo` 提供：
        // 默认是本仓的本地路径（**不需要网络**，也仍然走 git 的对象库与 .gitignore）。
        const r = await runToLog('git', ['clone', '--quiet', opts.repo, 'genai-mindmap'],
          { cwd: dirs.work, logFile: log('1-clone') });
        if (r.code !== 0) return { ok: false, detail: `git clone 退出 ${r.code}\n${tail(log('1-clone'))}`, ms: r.ms };

        // 文档给的判据：`git log -1 --oneline` 有一行输出
        const head = spawnSync('git', ['-C', cloneDir, 'log', '-1', '--oneline'], { encoding: 'utf8' });
        const headLine = (head.stdout ?? '').trim();
        if (!headLine) return { ok: false, detail: 'git log -1 --oneline 没有输出：clone 出来的不是一份能用的检出', ms: r.ms };

        // clone 比物化树多测的那三件事，逐条读出来（读数，不判红——判据是"能不能跑起来"）
        const leaked = ['backend/.env', 'backend/.venv', 'frontend/node_modules']
          .filter(p => fs.existsSync(path.join(cloneDir, p)));
        const notes = [`HEAD ${headLine}`];
        notes.push(leaked.length ? `带进来了：${leaked.join('、')}（.gitignore 有问题？）` : '没有把 .env/.venv/node_modules 带进来');
        return { ok: true, detail: notes.join('；'), ms: r.ms };
      },
    },
    {
      id: '2. 装后端依赖',
      async run() {
        const backend = path.join(cloneDir, 'backend');
        const venv = await runToLog('python', ['-m', 'venv', '.venv'],
          { cwd: backend, logFile: log('2a-venv') });
        if (venv.code !== 0) return { ok: false, detail: `python -m venv 退出 ${venv.code}\n${tail(log('2a-venv'))}`, ms: venv.ms };

        const pipExe = path.join(backend, '.venv', 'Scripts', 'pip.exe');
        const pip = await runToLog(pipExe, ['install', '-r', 'requirements.txt'],
          { cwd: backend, logFile: log('2b-pip') });
        if (pip.code !== 0) return { ok: false, detail: `pip install 退出 ${pip.code}\n${tail(log('2b-pip'))}`, ms: venv.ms + pip.ms };

        // 文档给的判据：`.venv\Scripts\python -c "import fastapi, uvicorn, psycopg, psycopg_pool; print('ok')"`
        const pyExe = path.join(backend, '.venv', 'Scripts', 'python.exe');
        const check = await runToLog(pyExe,
          ['-c', 'import fastapi, uvicorn, psycopg, psycopg_pool; print("ok")'],
          { cwd: backend, logFile: log('2c-import') });
        const said = tail(log('2c-import'), 3).includes('ok');
        if (check.code !== 0 || !said) {
          return { ok: false, detail: `文档的验证命令没打印 ok\n${tail(log('2c-import'))}`, ms: venv.ms + pip.ms + check.ms };
        }
        return { ok: true, detail: '', ms: venv.ms + pip.ms + check.ms };
      },
    },
    {
      id: '3. 装前端依赖',
      async run() {
        const frontend = path.join(cloneDir, 'frontend');
        const npm = await runToLog(process.env.ComSpec ?? 'cmd.exe', ['/d', '/c', 'npm ci'],
          { cwd: frontend, logFile: log('3-npm') });
        if (npm.code !== 0) return { ok: false, detail: `npm ci 退出 ${npm.code}\n${tail(log('3-npm'))}`, ms: npm.ms };

        // 文档给的两条判据：node_modules 有输出，且 node_modules\.bin\vite.cmd 存在
        const hasModules = fs.existsSync(path.join(frontend, 'node_modules'));
        const hasVite = fs.existsSync(path.join(frontend, 'node_modules', '.bin', 'vite.cmd'));
        if (!hasModules || !hasVite) {
          return { ok: false, detail: `node_modules=${hasModules} vite.cmd=${hasVite}（文档第 3 步的判据）`, ms: npm.ms };
        }
        return { ok: true, detail: '', ms: npm.ms };
      },
    },
    {
      id: '4. 一条命令起服务',
      async run() {
        const bat = path.join(cloneDir, 'backend', 'scripts', 'start-dev.bat');
        // 文档这一行是在"仓库根目录"执行的，所以 cwd 用 clone 根。
        const r = await runToLog(process.env.ComSpec ?? 'cmd.exe', ['/d', '/c', bat],
          { cwd: cloneDir, logFile: log('4-startdev') });
        const text = fs.readFileSync(log('4-startdev'), 'utf8');

        if (r.code !== 0) {
          return { ok: false, detail: `start-dev.bat 退出 ${r.code}（它退出码 0 才算过了）\n${tail(log('4-startdev'), 20)}`, ms: r.ms };
        }
        if (!/后端已就绪/.test(text)) {
          return { ok: false, detail: '脚本退出 0 但没打印「后端已就绪」：它自己等过 /api/health，这句是它的判据', ms: r.ms };
        }
        // 脚本自己等过健康，但"它说就绪"与"真的能应答"是两件事，探一下（probe，不是新步骤）
        const api = await waitHttp(`http://127.0.0.1:${opts.backendPort}/api/health`, 15_000);
        const web = await waitHttp(`http://127.0.0.1:${opts.webPort}/`, 30_000);
        if (!api || !web) {
          return { ok: false, detail: `脚本说就绪，但后端 /api/health=${api}、前端首页=${web}`, ms: r.ms };
        }
        return { ok: true, detail: '', ms: r.ms };
      },
    },
  ];
}

// ---------------------------------------------------------------- 第 5 步：浏览器

/** 材料是脚本自己带的一段（不是产品数据，也不读仓库里的样本）：每次跑都该是同一段。 */
const MATERIAL = [
  '光合作用是绿色植物利用太阳光，把二氧化碳和水合成有机物并释放氧气的过程。',
  '它分两个阶段：光反应在类囊体膜上进行，把光能转成 ATP 和 NADPH；暗反应（卡尔文循环）在基质中进行，',
  '用 ATP 与 NADPH 固定二氧化碳，生成三碳糖。影响光合速率的外界因素主要有光照强度、二氧化碳浓度与温度，',
  '其中光照强度上升到光饱和点之后，速率不再增加。',
].join('');

/** 第 5 步的操作与三条判据，逐字对应 QUICKSTART 第 5 步。 */
async function browserStep(opts, dirs) {
  const { chromium } = loadPlaywright();
  const executablePath = findChrome();
  console.log(`  浏览器 ${executablePath}`);

  const t0 = Date.now();
  const browser = await chromium.launch({
    executablePath,
    // headless=false：这条闸要回答的是"用户能不能看到"，与 journey.spec 同一个理由。
    // `--keep` 时不关浏览器，人可以直接看最后那一屏。
    headless: false,
    args: ['--start-maximized', '--window-size=1440,900'],
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  page.on('dialog', dialog => dialog.accept());
  const consoleErrors = [];
  page.on('pageerror', e => consoleErrors.push(String(e).slice(0, 300)));

  const shot = async (name) => {
    const file = path.join(dirs.shots, `${name}.png`);
    await page.screenshot({ path: file });
    return file;
  };

  try {
    // 文档第 5 步：打开 http://127.0.0.1:5173
    const webUrl = `http://127.0.0.1:${opts.webPort}/`;
    await page.goto(webUrl, { waitUntil: 'domcontentloaded', timeout: 60_000 });
    await sleep(1500);
    await shot('01-idle');

    // ---- 文档第 5 步「贴材料」那条路，一步不多一步不少：
    //   点「添加材料」→ 贴进「粘贴材料正文」→ 点「添加文本到来源」→ **再写一句主题**
    // 最后那一步是文档补进来的：纯粘贴的文本没有标题，不写主题时生成按钮是灰的。
    const addMaterial = page.getByRole('button', { name: '添加材料' }).first();
    if (!(await addMaterial.count())) {
      return { ok: false, detail: '页面上找不到「添加材料」按钮（按可访问名找）', ms: Date.now() - t0 };
    }
    await addMaterial.click();
    await sleep(500);

    const paste = page.getByRole('textbox', { name: '粘贴材料正文' });
    if (!(await paste.count())) {
      return { ok: false, detail: '展开材料面板后找不到「粘贴材料正文」输入框', ms: Date.now() - t0 };
    }
    await paste.first().fill(MATERIAL);
    await sleep(300);
    await shot('02-pasted');

    const addText = page.getByRole('button', { name: '添加文本到来源' });
    if (!(await addText.count()) || await addText.first().isDisabled()) {
      return { ok: false, detail: '「添加文本到来源」不存在或不可点（贴了正文之后它该亮起来）', ms: Date.now() - t0 };
    }
    await addText.first().click();
    await sleep(1200);
    await shot('03-material-added');

    const input = page.getByRole('textbox', { name: '主题或修改指令' });
    if (!(await input.count())) {
      return { ok: false, detail: '页面上找不到主题输入框（可访问名「主题或修改指令」）', ms: Date.now() - t0 };
    }
    await input.first().fill(opts.topic);
    await sleep(300);
    await shot('04-topic-filled');

    const submit = page.getByRole('button', { name: '生成导图' });
    if (!(await submit.count())) {
      return { ok: false, detail: '页面上找不到「生成导图」按钮（按可访问名找）', ms: Date.now() - t0 };
    }
    if (await submit.first().isDisabled()) {
      const hint = await page.evaluate(() => document.body.innerText.match(/粘贴的材料没有标题[^\n]*/)?.[0] ?? '');
      return {
        ok: false,
        detail: '有材料、有主题，但「生成导图」仍是 disabled'
          + (hint ? `（界面提示：${hint}）` : '') + '——文档第 5 步说这时点得动',
        ms: Date.now() - t0,
      };
    }
    await submit.first().click();
    await sleep(800);
    await shot('05-running');

    // 等"画布上出现至少一个根节点与它的分支"——这是文档给的判据，脚本把它翻成
    // "`.vue-flow__node` 至少两个且能读出根节点"。等不到就报界面最后一段文字，
    // 因为 demo 模式下的失败是**一句可读的报错**，那一句比任何栈都有用。
    const deadline = Date.now() + opts.landTimeoutSec * 1000;
    let view = null;
    let lastText = '';
    while (Date.now() < deadline) {
      view = await page.evaluate(READ_CANVAS);
      if (!view?.error && view.rendered >= 2) break;
      lastText = await page.evaluate(() => document.body.innerText.slice(0, 800));
      if (/生成失败|没配置模型密钥|配置模型地址/.test(lastText)) break;
      await sleep(1000);
    }
    await sleep(1200);
    await shot('06-landed');

    const landedMs = Date.now() - t0;
    if (!view || view.error) {
      return { ok: false, detail: `读不到画布：${view?.error ?? '（null）'}`, ms: landedMs };
    }
    if (view.rendered < 2) {
      const why = /生成失败|没配置模型密钥|配置模型地址/.test(lastText)
        ? `界面报错：${(lastText.match(/生成失败[^\n]*|没配置模型密钥[^\n]*|配置模型地址[^\n]*/) ?? [])[0]}`
        : `画布上只有 ${view.rendered} 个节点。demo 模式下这张图应当是占位图（结构与交互全真）`;
      return {
        ok: false,
        detail: `${why}\n  文档第 5 步的判据是"至少一个根节点与它的分支"。`
          + '如果这里只有根节点，那是**文档与产品的分歧**（文档承诺了分支），不是脚本的问题。',
        ms: landedMs,
      };
    }

    // 文档第 5 步判据第 2 条：☰ 里那句节点数与画布一致，且列表里能点到它们
    const drawer = await readDrawer(page);
    if (!drawer.opened) {
      return { ok: false, detail: '打不开 ☰ 抽屉（按钮可访问名「历史导图与更多操作」），节点树无从核起', ms: landedMs };
    }
    if (!(drawer.count >= 2)) {
      return { ok: false, detail: `☰ 抽屉里那句节点数是 ${JSON.stringify(drawer.count)}，与画布上的 ${view.rendered} 个对不上`, ms: landedMs };
    }
    await shot('07-drawer');

    // 文档第 5 步判据第 3 条的前半：**点一次 ☰ →「保存」**（生成之后不会自动保存）
    const save = page.getByRole('button', { name: '保存', exact: true });
    if (!(await save.count())) {
      return { ok: false, detail: '☰ 里找不到「保存」按钮——文档第 5 步判据第 3 条要的就是点它', ms: landedMs };
    }
    await save.first().click();
    await sleep(1500);
    const savedHint = await page.evaluate(() => (document.querySelector('[data-test="history-drawer"]')?.innerText ?? '').slice(0, 200));
    await shot('08-saved');

    // 后半：刷新，再从 ☰ 的历史列表里**打开**它
    await page.reload({ waitUntil: 'domcontentloaded' });
    await sleep(2000);
    const afterReload = await page.evaluate(READ_CANVAS);
    if (afterReload && !afterReload.error && afterReload.rendered >= 2) {
      // 刷新后自己回来了（产品若改成自动恢复，这条也成立，不必红）
      await shot('09-reloaded');
      return {
        ok: true,
        detail: `画布 ${view.rendered} 个节点（根 ${JSON.stringify(view.root?.label ?? null)}）`
          + `；☰ 自述 ${drawer.count} 个；保存后刷新自己回来了 ${afterReload.rendered} 个`
          + (consoleErrors.length ? `；页面异常 ${consoleErrors.length} 条` : ''),
        ms: landedMs,
        extra: { view, drawer, savedHint, afterReload, consoleErrors },
      };
    }

    const reopened = await openFromHistory(page, opts.topic);
    await sleep(2000);
    const after = await page.evaluate(READ_CANVAS);
    await shot('09-reopened');
    if (!reopened || !after || after.error || after.rendered < 2) {
      return {
        ok: false,
        detail: `保存后刷新是 ${afterReload?.rendered ?? '读不到'} 个节点；从历史里${reopened ? '打开成功' : '没找到那张图'}，`
          + `画布上是 ${after?.rendered ?? '读不到'} 个节点——文档第 5 步判据第 3 条说"再从 ☰ 的历史列表里打开它，图还在"`,
        ms: landedMs,
      };
    }

    return {
      ok: true,
      detail: `画布 ${view.rendered} 个节点（根 ${JSON.stringify(view.root?.label ?? null)}）`
        + `；☰ 自述 ${drawer.count} 个；保存后刷新归 0 → 从历史打开后 ${after.rendered} 个`
        + (consoleErrors.length ? `；页面异常 ${consoleErrors.length} 条` : ''),
      ms: landedMs,
      extra: { view, drawer, savedHint, afterReload, after, consoleErrors },
    };
  } finally {
    if (!opts.keep) await browser.close();
  }
}

/** 在 ☰ 的历史列表里按标题打开刚保存的那张图。 */
async function openFromHistory(page, topic) {
  const drawerText = await page.evaluate(() => document.querySelector('[data-test="history-drawer"]')?.innerText ?? '');
  if (!drawerText.includes(topic)) {
    // 抽屉可能跟着刷新关掉了
    const toggle = page.getByRole('button', { name: '历史导图与更多操作' });
    if (await toggle.count()) {
      await toggle.first().click();
      await sleep(800);
    }
  }
  // 历史列表是按钮，可访问名形如「光合作用 版本 1 · 2026-11-29」
  const entry = page.getByRole('button', { name: new RegExp(`^${topic}`) });
  if (!(await entry.count())) return false;
  await entry.first().click();
  await sleep(800);
  return true;
}

/** 读 ☰ 抽屉里那句「N 个节点」。浮层是 `v-show` 常驻挂载的，所以判据必须是"此刻可见"。 */
async function readDrawer(page, openIfNeeded) {
  if (openIfNeeded !== false) {
    const toggle = page.getByRole('button', { name: '历史导图与更多操作' });
    if (!(await toggle.count())) return { opened: false, count: null, text: '' };
    await toggle.first().click();
    await sleep(700);
  }
  const text = await page.evaluate(() => {
    const el = document.querySelector('[data-test="history-drawer"]');
    // `v-show` 收起的抽屉 DOM 还在、`innerText` 仍非空，所以先判"此刻可见"：
    // `getClientRects()` 为空 = display:none 或未布局。
    if (el && el.getClientRects().length > 0) return el.innerText;
    // 退化：找不到那个属性（界面换过结构）就看整页文字，仍要求"抽屉真的开了"
    return (document.body.innerText.match(/\d+\s*个节点/) ? document.body.innerText : '');
  });
  const match = text.match(/(\d+)\s*个节点/);
  return { opened: text.trim().length > 0, count: match ? Number(match[1]) : null, text: text.slice(0, 300) };
}

// ---------------------------------------------------------------- 入口

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
  // 主题带时刻：保存下来的图会留在库里，同名会让"从历史里打开它"点错那一条。
  // 它也是文档第 5 步要求的那句主题（纯粘贴的文本没有标题）。
  opts.topic = opts.topic ?? `冷启动-${stamp.slice(11, 19).replace(/-/g, '')}`;
  const dirs = {
    work: opts.dir ?? path.join(os.tmpdir(), `cold-start-${stamp}`),
    logs: null,
    shots: null,
    clone: null,
  };
  dirs.logs = path.join(dirs.work, 'logs');
  dirs.shots = path.join(dirs.work, 'shots');
  dirs.clone = path.join(dirs.work, 'genai-mindmap');

  console.log('cold-start.spec —— 从 git clone 到第一张图');
  console.log(`  源 ${opts.repo}`);
  console.log(`  工作目录 ${dirs.work}`);

  // 判据来源必须先对齐：文档与脚本脱钩时，后面每一条读数都没有意义。
  for (const step of DOC_STEPS) assertDoc(step.quote, step.id);
  console.log(`  文档 ${path.relative(REPO, QUICKSTART)} 里逐字核过 ${DOC_STEPS.length} 条命令`);

  preflight(opts);
  await ensurePortsFree(opts);

  if (!opts.keep && fs.existsSync(dirs.work)) fs.rmSync(dirs.work, { recursive: true, force: true });
  fs.mkdirSync(dirs.logs, { recursive: true });
  fs.mkdirSync(dirs.shots, { recursive: true });

  const plan = buildPlan(opts, dirs);
  const t0 = Date.now();
  try {
    for (const step of plan) {
      const r = await step.run();
      record(step.id, r.ok, r.detail, r.ms);
      if (!r.ok) break;     // 前一步没成，后面每一步的读数都不再有意义
    }
    if (results.every(r => r.ok)) {
      const r = await browserStep(opts, dirs);
      record('5. 在浏览器里拿到一张图', r.ok, r.detail, r.ms);
    }
  } finally {
    if (!opts.keep) killOurServices(opts);
  }

  const total = Date.now() - t0;
  const bad = results.filter(r => !r.ok);
  const summary = {
    when: new Date().toISOString(),
    repo: opts.repo,
    work: dirs.work,
    results,
    totalMs: total,
    conclusion: bad.length ? 'red' : 'green',
  };
  const outDir = opts.out ?? dirs.work;
  fs.mkdirSync(outDir, { recursive: true });
  fs.writeFileSync(path.join(outDir, 'summary.json'), JSON.stringify(summary, null, 2), 'utf8');

  console.log('');
  console.log(`—— 汇总：${results.length - bad.length}/${results.length} 步通过，总耗时 ${(total / 1000).toFixed(1)}s ——`);
  for (const item of bad) console.log(`  红：${item.id} — ${item.detail}`);
  console.log(`  读数写进 ${path.join(outDir, 'summary.json')}`);
  if (opts.keep) console.log(`  工作目录留着：${dirs.work}（浏览器也没关）`);
  process.exit(bad.length ? 1 : 0);
}

main().catch((error) => {
  if (error instanceof EnvError) {
    console.error(`\n环境不满足（退出码 2）：\n${error.message}\n`);
    process.exit(2);
  }
  console.error('\n脚本自己炸了：');
  console.error(error);
  process.exit(1);
});
