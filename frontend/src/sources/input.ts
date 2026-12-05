import type { Source, SourceKind } from '../api/types';

// 与 ingestion/router.py 以及 agent 侧的来源上限保持一致。
export const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
export const MAX_AUDIO_BYTES = 20 * 1024 * 1024;
export const MAX_SOURCES = 50;
/**
 * 合并后的字数上限，与后端 `CONTEXT_TOKEN_LIMIT`（200000 token）对齐。
 *
 * 后端按「汉字 1.5 字/token、ASCII 4 字符/token」估算，200000 token 对应纯中文
 * 约 30 万字、纯英文约 80 万字符。这里取纯中文那个最费 token 的数字：中英混排
 * 时前端会比后端更早拦一点，方向是保守的，不会出现"前端放行、后端 422"。
 *
 * 原先这里卡的是 20000 字。那个数是照一句话主题拍的，没有实测依据——一篇十五页
 * 的论文（Attention Is All You Need 转成正文约 38000 字符）连一半都放不进去，
 * 而它换算下来才九千多 token，离上限差二十倍。后端的字数闸早就删了，前端这道
 * 一直留着，于是一篇正常论文在界面上就生成不了。
 */
export const MAX_INPUT_CHARS = 300000;
/**
 * 材料总字数低于这个数时，后端**不把它当语料**：改为"主题提示 + 联网检索（或纯
 * 模型知识）"。理由在后端 `tools.SHORT_MATERIAL_CHARS` 那段（300 = 一条引用的
 * 字段上限：整份材料塞得进一条引用时，引用不再"指向某处"）。
 *
 * 前端镜像这个数的唯一用途是**判断那个"联网检索"开关还灵不灵**：材料够长时这次
 * 一定不走外部检索，勾了也没用，界面得如实置灰而不是让用户以为它坏了。它只影响
 * 一句提示，判定权威始终在后端——两边分叉时表现为"提示不准"，不会表现为"生成错了"。
 */
export const SHORT_MATERIAL_CHARS = 300;
export const FILE_ACCEPT = '.pdf,.docx,.doc,.pptx,.ppt,.xlsx,.xls,.html,.htm,.md,.asciidoc,.adoc,.wav,.png,.jpg,.jpeg,.webp,.gif,.bmp';

export const SOURCE_LABELS: Record<SourceKind, string> = {
  text: '文本', markdown: 'Markdown', document: '文档', image: '图片', audio: '语音',
  // 外部检索抓回来的两类。文案要明确说"外"，否则用户会以为这是自己上传的材料
  // ——两者的可信度与责任归属都不一样。
  web: '网页', paper: '论文',
};

let sourceSequence = 0;

/** HTTP 局域网访问时 randomUUID 可能不可用，文本和文件输入仍应能使用。 */
export function newSourceId(): string {
  return globalThis.crypto?.randomUUID?.()
    ?? `source_${Date.now().toString(36)}_${++sourceSequence}_${Math.random().toString(36).slice(2)}`;
}

export function fileKind(file: File): SourceKind {
  const extension = file.name.split('.').pop()?.toLowerCase();
  if (extension === 'wav') return 'audio';
  if (['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp'].includes(extension ?? '')) return 'image';
  return 'document';
}

/**
 * 从 WAV 头读录音时长（秒）。读不出来返回 `undefined`。
 *
 * **只解析头，不读全文**：读前 `WAV_HEAD_BYTES` 字节就够走到 `data` 块，一秒内
 * 能出结果，对 20 MB 的录音也不产生一次完整读取。
 *
 * 为什么是 4096 而不是 64：`fmt ` 后面常夹一条 `LIST`（`ISFT`/`INFO` 元数据），
 * ffmpeg / Audacity 导出的 WAV 都有。实测算一副 88 字节头的标准文件，`data` 块的
 * 头落在第 64 字节之后——64 字节的窗口读到 `LIST` 就用完了，函数退回 `undefined`，
 * 而它本来要回答的正是"这条录音多长"。2048 也能覆盖绝大多数，取 4096 是为了
 * 盖上带一串 `LIST`/`JUNK` 的文件；再长的（几 MB 的 `INFO` 块）本来就该退回上限。
 *
 * 为什么不靠 `file.size` 估：比特率由 `fmt ` 块里的字节率决定，20 MB 既可能是
 * 16k/16bit 的 10 分钟，也可能是 44.1k 立体声的 2 分钟——差 5 倍，而超时要
 * 按最长的那个给。
 *
 * 为什么不返回 0 而是 `undefined`：0 会让 `audioTimeoutMs` 退回上限（正确行为
 * 只能靠调用方那一支兜），但语义上"读不出来"和"零秒"是两件事，混起来以后
 * 没人分得清。
 */
const WAV_HEAD_BYTES = 4096;

export async function wavDurationSeconds(file: File): Promise<number | undefined> {
  try {
    const head = new Uint8Array(await file.slice(0, WAV_HEAD_BYTES).arrayBuffer());
    const view = new DataView(head.buffer);
    const ascii = (start: number, length: number) =>
      String.fromCharCode(...head.subarray(start, start + length));
    if (ascii(0, 4) !== 'RIFF' || ascii(8, 4) !== 'WAVE') return undefined;
    // 逐块走：`fmt ` 不一定在偏移 12 之后紧接着 data，夹一条 LIST/JUNK 很常见。
    let offset = 12;
    let byteRate = 0;
    while (offset + 8 <= head.length) {
      const id = ascii(offset, 4);
      const size = view.getUint32(offset + 4, true);
      if (id === 'fmt ') {
        byteRate = view.getUint32(offset + 16, true);
        if (!byteRate) return undefined;
      } else if (id === 'data') {
        if (!byteRate) return undefined;
        // data 块的 size 字段是文件里的真实长度；头被截断时退回用文件大小估。
        const bytes = size > 0 ? size : file.size - (offset + 8);
        return bytes / byteRate;
      }
      offset += 8 + size + (size % 2);   // RIFF 块按偶数字节对齐
    }
    return undefined;
  } catch {
    return undefined;
  }
}

/** Python len 按 Unicode 码点计数；包含来源之间的两个换行，不能只累加正文。 */
export function mergedCharCount(sources: Source[]): number {
  return Array.from(sources.map(source => source.text?.trim() ?? '').join('\n\n')).length;
}

export function sourceInputError(sources: Source[]): string {
  if (!sources.length) return '请先添加至少一个来源。';
  if (sources.length > MAX_SOURCES) return `最多添加 ${MAX_SOURCES} 个来源，请移除部分来源。`;
  if (new Set(sources.map(source => source.id)).size !== sources.length) return '来源 ID 重复，请移除重复来源后重试。';
  if (sources.some(source => source.status !== 'parsed' || !source.text?.trim())) {
    return '有来源尚未解析成功或内容为空，请重试或移除后生成。';
  }
  const count = mergedCharCount(sources);
  return count > MAX_INPUT_CHARS
    ? `合并后内容为 ${count} 字，超过当前 ${MAX_INPUT_CHARS} 字限制；请缩短或分批处理。`
    : '';
}

export function textSource(text: string): Source {
  return {
    id: newSourceId(), kind: 'text', filename: null, text: text.trim(),
    span: null, status: 'parsed', error: null, parsed_pages: null,
    truncated: false, failed_pages: [],
  };
}

// ---- 材料标题能不能当主题 ---------------------------------------------------
//
// 「只上传材料、不写主题」是很自然的用法：用户上传一份 PDF，期待的就是"把它整理成
// 导图"。后端的 `mindmap_generate_deep` 只需要一个 `topic` 字符串，所以标题可以由
// 前端补上——但**只能是材料标题里真的带信息的那种**。
//
// `未命名.txt` / `扫描件.pdf` / `IMG_001.png` 的长度都过得了"非空"这道关，可它们
// 描述的是**文件**而不是**内容**。拿它当中心主题，模型只能围绕"未命名"猜，产出一张
// 以垃圾词为根的图——这比直接要求用户补一句主题更糟：他想不通自己错在哪。
// 所以判据是"这个标题有没有携带信息"，不满足就退回「请写一个主题」。

/** 与 `FILE_ACCEPT` 同一份扩展名。只认这一份白名单，不按"最后一个点"切。 */
const TITLE_EXTENSIONS = [
  '.pdf', '.docx', '.doc', '.pptx', '.ppt', '.xlsx', '.xls',
  '.html', '.htm', '.md', '.asciidoc', '.adoc', '.txt',
  '.wav', '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp',
];

/**
 * 通用词：描述的是文件本身，不是内容。归一化（去空白、小写）之后**全等**才算命中。
 *
 * 不做子串判断：`机器学习文档` 命中 `文档` 就把一个真标题判死，而它明明能用。
 */
const GENERIC_TITLE_WORDS = new Set([
  '未命名', '无标题', '新建', '新建文档', '新建文本文档', '文档', '文件', '附件',
  '扫描件', '扫描', '图片', '照片', '截图', '屏幕截图', '截屏', '录屏', '录音', '音频', '语音',
  '草稿', '副本', '测试', '临时', '主题', '材料', '资料', '内容', '示例',
  'untitled', 'unnamed', 'document', 'doc', 'file', 'attachment', 'scan', 'image', 'img',
  'photo', 'screenshot', 'screen shot', 'audio', 'voice', 'draft', 'copy', 'test', 'tmp',
  'temp', 'new', 'sample', 'demo',
]);

/** 设备/文件编号式名字：`IMG_001`、`DSC1234`、`微信截图_20241117`。 */
const DEVICE_NAME = /^(img|dsc|dscn|dscf|pxl|mvimg|screenshot|scan|wx|mmexport|screenshot)[-_ ]?\d+$/;

/**
 * **派生材料**的标题：`<母文档>·第4页图1`。
 *
 * 这是后端 `app/ingestion/pdf_images.py::_label` 给"从 PDF 里抠出来的内嵌图"起的名字，
 * 它是**文档的一部分**，不是文档本身。拿它当主题的后果实测过：用户传一篇论文（正文
 * 35814 字），`source_ids` 里三份材料是「全文 / 第4页图1 / 第1页图1」，而 `materialTitle`
 * 取"第一份可用的 filename"取到了图那一份 —— goal 于是变成
 * 「用材料标题「1706.03762v1·第4页图1」当主题，把材料整理成导图」，
 * 生成结果只围绕那一张插图，用户的原话是"怎么没有结合文档生成"。
 *
 * 所以派生切片一律不当主题：宁可退到母文档的文件名，也不能把"文档的一角"当"整个文档"。
 */
const DERIVED_MATERIAL_TITLE = /·第\d+页图\d+$/;

/** 主题至少两个字、至多三十个字：一个字的标题当不了中心主题，超长的多半是文件名。 */
export const TOPIC_MIN_CHARS = 2;
export const TOPIC_MAX_CHARS = 30;

export interface MaterialTitle {
  /** 能当主题的标题（已去扩展名）；空串 = 这批材料里没有能用的。 */
  topic: string;
  /** 标题取自哪份材料；`topic` 非空时才有。 */
  from: string;
  /** 没有可用标题时的一句话原因，`topic` 非空时是空串。 */
  reason: string;
}

/** 文件名去掉扩展名。`方案 v1.2` 这种名字不能被切成 `方案 v1`。 */
export function fileTitle(filename: string): string {
  const name = filename.trim();
  const lower = name.toLowerCase();
  const hit = TITLE_EXTENSIONS.find(extension => lower.endsWith(extension));
  return (hit ? name.slice(0, name.length - hit.length) : name).trim();
}

/** 剪掉「(2)」「- 副本」这类后缀，再压掉多余空白。 */
function normalizeTitle(stem: string): string {
  return stem
    .replace(/\s*[（(]\d+[)）]\s*$/, '')
    .replace(/[-_ ]*(副本|拷贝|copy)\s*$/i, '')
    .replace(/\s+/g, ' ')
    .trim();
}

/**
 * 这份材料的名字是不是"用户根本没起名"（`未命名.txt`、`新建文本文档.txt`、`tmp.md`）。
 *
 * 与"名字不适合当主题"（`1706.03762v1.pdf` 这种编号、`xx·第4页图1` 这种派生切片）
 * 要分开：前者说明用户没打算命名，让他补一句主题是应该的；后者材料是完整的、
 * 只是名字不像主题，那种情况让模型读完材料自己提炼更省事（见 `ChatDock.submitGoal`）。
 */
export function isGenericTitle(filename: string): boolean {
  const title = normalizeTitle(fileTitle(filename)).toLowerCase();
  return GENERIC_TITLE_WORDS.has(title);
}

/** 这个标题为什么当不了主题；空串 = 能用。 */
function titleProblem(title: string): string {
  const chars = Array.from(title).length;
  if (!chars) return '材料标题是空的';
  if (chars < TOPIC_MIN_CHARS) return `材料标题「${title}」太短`;
  if (chars > TOPIC_MAX_CHARS) return '材料标题太长，不像一个主题';
  const key = title.toLowerCase();
  if (GENERIC_TITLE_WORDS.has(key)) return `材料标题「${title}」是通用词`;
  if (DEVICE_NAME.test(key.replace(/\s+/g, ''))) return `材料标题「${title}」像个文件编号`;
  // 派生切片（PDF 里抠出来的第 N 页第 M 张图）是文档的一角，不能代表整份材料。
  if (DERIVED_MATERIAL_TITLE.test(title)) return `材料标题「${title}」是文档里的一张插图，不是主题`;
  // 去掉数字/空白/标点之后还剩什么：`20241117`、`第 1 章` 剩下的都不够两个字。
  const letters = Array.from(title.replace(/[\d\s\p{P}\p{S}]/gu, ''));
  if (letters.length < TOPIC_MIN_CHARS) return `材料标题「${title}」里只有数字或符号`;
  return '';
}

/**
 * 从材料里挑一个能当主题的标题。
 *
 * 按顺序取**第一份可用**的：文件名才是标题的载体（粘贴的文本来源没有 `filename`，
 * 它天然给不出主题）。第一份不可用时会继续往后看——用户传了 `未命名.txt` 与
 * `机器学习导论.pdf`，用后者当主题显然比逼他再写一句主题更省事。
 */
export function materialTitle(sources: Source[]): MaterialTitle {
  const titled = sources.filter(source => (source.filename ?? '').trim());
  if (!titled.length) {
    return {
      topic: '',
      from: '',
      reason: sources.length ? '粘贴的材料没有标题' : '',
    };
  }
  let firstProblem = '';
  for (const source of titled) {
    const title = normalizeTitle(fileTitle(source.filename ?? ''));
    const problem = titleProblem(title);
    if (!problem) return { topic: title, from: source.filename ?? '', reason: '' };
    // 只留第一份的原因：那是用户最先看到、也最容易认出来的那个名字。
    if (!firstProblem) firstProblem = problem;
  }
  return { topic: '', from: '', reason: firstProblem };
}

/** 每份来源单独提示缺页与截断，不能被随后加入的文件覆盖。 */
export function sourceWarning(source: Source): string {
  const parts: string[] = [];
  const failed = source.failed_pages ?? [];
  if (failed.length) {
    const shown = failed.slice(0, 5).map(page => `第 ${page} 页`).join('、');
    parts.push(`${shown}${failed.length > 5 ? ` 等 ${failed.length} 页` : ''} 识别失败，这些页未包含在来源正文中`);
  }
  if (source.truncated) {
    const total = source.span?.page;
    const parsed = source.parsed_pages;
    if (typeof total === 'number' && typeof parsed === 'number') {
      parts.push(failed.length
        ? `本文档共 ${total} 页，成功解析 ${parsed} 页，超出页数上限的尾部未处理`
        : `本文档共 ${total} 页，仅处理前 ${parsed} 页`);
    } else {
      parts.push('文档较长，本次只处理了一部分内容');
    }
  }
  return parts.join('；');
}
