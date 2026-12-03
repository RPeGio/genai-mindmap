import type {
  AliasClearance,
  AliasDeletion,
  AliasListing,
  AliasApplyRequest,
  AliasApplyResult,
  AliasPreview,
  AgentEvent,
  AgentRunRequest,
  AuthUser,
  ChangePasswordRequest,
  CheckResponse,
  CreateTextSourceResponse,
  Credentials,
  Diagnostic,
  EditEventPayload,
  EditEventRow,
  EditHealth,
  EditSummary,
  ImportResult,
  LanguageGuess,
  LibraryDeletion,
  LibraryList,
  LibrarySource,
  MapChange,
  MapRecord,
  MapMembers,
  MemberGrant,
  MergeConflictFeed,
  MindMapContent,
  DiagramContent,
  ModelSettings,
  Pref,
  PrefSuggestion,
  RunDetail,
  RunSummary,
  SaveModelSettingsRequest,
  SaveModelSettingsResponse,
  SaveReceipt,
  SavedPref,
  Source,
  SuggestResponse,
  TargetLang,
  TestModelSettingsRequest,
  TestModelSettingsResponse,
  TranslateFrame,
  TranslationView,
  WhoAmI,
} from './types';
import type { EditEvent } from '../mindmap/edit-log';
import type { components } from './schema';

/** 后端错误体现在只返回 detail；契约 v2 会带 code/request_id，这里先兼容两种。 */
interface ErrorBody {
  code?: string;
  message?: string;
  detail?: unknown;
  request_id?: string;
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly requestId?: string,
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

const BASE = import.meta.env.VITE_API_BASE ?? '/api';

function errorMessage(status: number, body: ErrorBody): string {
  if (typeof body.message === 'string' && body.message) return body.message;
  if (typeof body.detail === 'string' && body.detail) return body.detail;
  return `请求失败（HTTP ${status}）`;
}

/**
 * 后端错误体 → ApiError。JSON 解析失败时退化成空对象，保底给出 HTTP 状态码。
 * JSON 请求与 multipart 上传共用这一处，免得两边文案各自漂移。
 */
async function toApiError(response: Response): Promise<ApiError> {
  const body = (await response.json().catch(() => ({}))) as ErrorBody;
  return new ApiError(
    response.status,
    body.code ?? `http_${response.status}`,
    errorMessage(response.status, body),
    body.request_id,
  );
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${BASE}${path}`, {
      ...init,
      // 会话是 HttpOnly cookie，必须让浏览器带上它。`same-origin` 是缺省值，够用
      // 于"前端与后端同一个源"（生产就这样，开发时 Vite 代理 `/api` 也是）；但
      // `VITE_API_BASE` 指向另一个端口时它就不带了——而那个场景下同源策略放行的
      // 正是我们自己（见 `app/main.py` 的 CORS `allow_credentials=True`）。
      // 写 `include` 两个场景都对，且它让"这个请求要凭证"这件事在代码里可见。
      credentials: 'include',
      headers: { 'Content-Type': 'application/json', ...init?.headers },
    });
  } catch {
    throw new ApiError(0, 'network_error', '无法连接后端，请确认服务已启动。');
  }

  if (!response.ok) throw await toApiError(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

// ---- 基础服务 ----

/**
 * 后端自己报的版本。线上由 `deploy/install.sh` 写进 `MINDMAP_VERSION`，
 * 本机跑源码时是 `dev`——页面标题旁显示它，用来确认域名上跑的是哪一次部署。
 *
 * **这个类型不再手写**：它由 `schema.d.ts` 从 `backend/openapi.json` 生成
 * （`npm run gen:api`）。手写镜像的失效方式是静默的——后端改了字段名，两份东西
 * 谁也不红，前端拿到 `undefined` 后在界面上显示空白。`asr_local` 那三个取值
 * 之所以要能分开（`off` / `ready` / `missing_dependency`），理由见
 * `app/contracts/health.py`。
 */
export type Health = components['schemas']['Health'];

export function getHealth(): Promise<Health> {
  return request<Health>('/health');
}

// ---- 保存与打开 ----

/** 已保存的导图列表（不含筛选，按更新时间倒序由后端决定）。 */
export function listMindMaps(): Promise<MapRecord[]> {
  return request<MapRecord[]>('/mindmaps');
}

export function getMindMap(id: string): Promise<MapRecord> {
  return request<MapRecord>(`/mindmaps/${encodeURIComponent(id)}`);
}

/**
 * **删掉一张导图。不可恢复**（连带它的改动账本）。
 *
 * 204 没有 body，`request` 对 204 返回 `undefined`，所以返回类型是 `void`——给一个
 * `{deleted: true}` 只会让调用方多一种"成功但字段为假"的可能，而删掉的东西没有
 * 可回报的形状。
 *
 * 界面**必须先二次确认**（`HistoryDrawer` 与 `App` 的列表都是两段式）：这个仓库里
 * 唯一其它"彻底删除"是知识库的材料，那次在 409 上还能被引用计数拦一下；删导图没有
 * 任何东西会拦它。
 */
export function deleteMindMap(id: string): Promise<void> {
  return request<void>(`/mindmaps/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

/** 编辑日志的事件 → 请求体里的形状（前端的 camelCase 只活在内存里）。 */
function toEventPayload(event: EditEvent): EditEventPayload {
  return {
    actor: event.actor,
    kind: event.kind,
    at: event.at,
    ...(event.nodeId !== undefined ? { node_id: event.nodeId } : {}),
    ...(event.field !== undefined ? { field: event.field } : {}),
    ...(event.before !== undefined ? { before: event.before } : {}),
    ...(event.after !== undefined ? { after: event.after } : {}),
    ...(event.depth !== undefined ? { depth: event.depth } : {}),
    ...(event.subtreeSize !== undefined ? { subtree_size: event.subtreeSize } : {}),
    ...(event.nodeCount !== undefined ? { node_count: event.nodeCount } : {}),
    ...(event.runId !== undefined ? { run_id: event.runId } : {}),
  };
}

/**
 * 保存请求体。
 *
 * 空事件数组**不发字段**：与 `sources` / `prefs_applied` 同一条约定——"这次一条
 * 都没记"与"这个字段不存在"对读的人来说是同一件事，而少发一个字段让一次没有改动的
 * 保存与上一版逐字节相同。
 *
 * `truncated` 是"这一次没带上多少条"（超出 `EDIT_EVENT_LIMIT` 的部分留在前端队列里
 * 等下次），只在真的发生时才发：后端据此记一条 warning，不落表。
 */
function saveBody(
  content: DiagramContent,
  events: readonly EditEvent[],
  truncated: number,
): { content: DiagramContent; events?: EditEventPayload[]; truncated?: number } {
  const body: { content: DiagramContent; events?: EditEventPayload[]; truncated?: number } = {
    content,
  };
  if (events.length) body.events = events.map(toEventPayload);
  if (truncated > 0) body.truncated = truncated;
  return body;
}

/** 第一次保存：创建一条新记录，版本由服务端给（1）。 */
export function createMindMap(
  content: DiagramContent,
  events: readonly EditEvent[] = [],
  truncated = 0,
): Promise<MapRecord> {
  return request<MapRecord>('/mindmaps', {
    method: 'POST',
    body: JSON.stringify(saveBody(content, events, truncated)),
  });
}

/**
 * 保存已有导图。`version` 是"我打开时看到的版本"。
 *
 * **`version` 过期不再等于失败**（协作五环第 ③ 环）：服务端拿你基于的那一版当 `base`
 * 做三方合并，两处改动都留下，回执上的 `merge` 说明这次合了什么、丢了什么。只有
 * "找不到你基于的那一版"（版本太老、快照已被清理）才回 409，那时界面上仍然是
 * 覆盖 / 放弃 / 另存三选——**人肉合并是兜底，不是常态**。
 *
 * `events` 与内容同一次请求提交，理由见 `stores/mindmap.ts::save()`：
 * 第一次保存前没有 `map_id`，独立端点根本发不出去。
 */
export function updateMindMap(
  id: string,
  content: DiagramContent,
  version: number,
  events: readonly EditEvent[] = [],
  truncated = 0,
): Promise<SaveReceipt> {
  return request<SaveReceipt>(`/mindmaps/${encodeURIComponent(id)}`, {
    method: 'PUT',
    body: JSON.stringify({ ...saveBody(content, events, truncated), version }),
  });
}

// ---- 成员（协作五环的第 ② 环："两个人能各改一次"）----

/**
 * 这张图上谁能读 / 写 / 管。
 *
 * 创建者是 `is_owner=true` 那一项（隐式 `manage`，不是成员表里的一行，所以他收不
 * 回来、`created_at` 是 `null`）。**注意 `read` 一档当期不产生行为差异**：读本来
 * 就是共享的，别拿"有没有 read 授权"去决定"能不能看见这张图"。
 */
export function listMindMapMembers(id: string): Promise<MapMembers> {
  return request<MapMembers>(`/mindmaps/${encodeURIComponent(id)}/members`);
}

/**
 * 把 `username` 加成成员，或改他的角色（upsert）。只有创建者与 `manage` 成员能调。
 *
 * 响应是**改完之后的整份成员表**，不是 `{granted: true}`：界面只有一块成员区，回来
 * 就重画。给一个布尔值会让它紧接着再发一次 GET，而那次 GET 可能读到别人的改动，
 * 于是界面显示的名单与你刚做的操作对不上。
 *
 * 三种拒绝要分别接：`member_unknown_user`（404，用户名打错了）、`member_is_owner`
 * （400，创建者本来就是 manage）、`map_forbidden`（403，你不是 manage）。
 */
export function grantMindMapMember(id: string, body: MemberGrant): Promise<MapMembers> {
  return request<MapMembers>(`/mindmaps/${encodeURIComponent(id)}/members`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

/**
 * 收回一个人的授权，返回改完之后的成员表。
 *
 * 传的是 **owner 串**（`MapMember.owner_id`，形如 `user:<uuid>`），不是用户名：收回是
 * 移除一个已经摆在名单里的身份，不需要再解析一次用户名——而那个解析在"这个人已经被
 * 删号"时给不出答案。
 */
export function revokeMindMapMember(id: string, ownerId: string): Promise<MapMembers> {
  return request<MapMembers>(
    `/mindmaps/${encodeURIComponent(id)}/members/${encodeURIComponent(ownerId)}`,
    { method: 'DELETE' },
  );
}

// ---- 编辑日志（"用户最常改什么"）----

/**
 * 这张图的改动统计。
 *
 * 这是这一版真正的交付物：`label_shrunk` 回答"标题是不是被普遍改短"，
 * `removed_depth` 回答"删掉的集中在第几层"——两个都直接指向生成侧该改什么。
 */
export function getEditSummary(id: string): Promise<EditSummary> {
  return request<EditSummary>(`/mindmaps/${encodeURIComponent(id)}/edits/summary`);
}

/**
 * 最近的改动明细，新的在前。
 *
 * 统计给的是分布，明细回答"那 42 条具体是什么"——没有它，一个反常的平均值
 * 只能靠连数据库才查得下去。
 */
export function listEditEvents(id: string, limit = 50): Promise<EditEventRow[]> {
  return request<EditEventRow[]>(
    `/mindmaps/${encodeURIComponent(id)}/edits?limit=${encodeURIComponent(limit)}`,
  );
}

/**
 * 跨图的链路健康检查：昨日编辑过的图数 / 昨日保存的图数。
 *
 * 单张图的 `summary` 只能回答"这张图记了什么"，回答不了"这张表还在工作吗"——
 * 一条事件都收不到时，每张图的 `total` 都是 0，而 0 看起来和"没人改过"一模一样。
 * **"保存了却一条事件都没有"在正常情况下不该发生**（每次生成落画布都记一条
 * `generate`），所以这个比值是断链的可见证据。
 */
export function getEditHealth(): Promise<EditHealth> {
  return request<EditHealth>('/mindmaps/edits/health');
}

/**
 * **跟我有关**的那些合并冲突（`docs/SCOPE.md` §3.1.9）。
 *
 * ## 它补的那件事
 *
 * 一次自动合并的回执（`MergeReport`）挂在**触发那次合并的保存**上。三人改同一字段时，
 * 第一个保存者拿到的是 `200 + merge: null`（普通覆盖，他以为成功了），他的值随后被
 * 第二、第三个人覆盖，而那两条 kept/lost 记录寄给了覆盖他的人——**被覆盖的人永远
 * 收不到自己的那一份**。从那个人的视角：他改成功了，然后它变了，而没人告诉他为什么。
 *
 * 这条请求把"谁该知道"与"谁触发了合并"分开：服务端按 `lost_by` / `kept_by` 过滤，
 * 于是每个人都只拿到**关于自己的**那部分，且 `role` 说清是"被覆盖"还是"覆盖了别人"。
 *
 * ## `since` = "我已经知道到哪一版"
 *
 * 传 `version` 而不是时间戳：版本号在这张图上是单调的，而时间戳在同一秒的两次保存上
 * 会撞。它不是服务端的已读标记——刷新页面之后从 0 重来，重说一遍是可接受的（它不假，
 * 也不挡任何操作），而做一张每人每图的已读表只为省掉一次重复提示，不值得。
 */
export function listMapConflicts(id: string, since = 0): Promise<MergeConflictFeed> {
  return request<MergeConflictFeed>(
    `/mindmaps/${encodeURIComponent(id)}/conflicts?since=${encodeURIComponent(since)}`,
  );
}


// ---- SSE：生成流与协作通道共用同一份帧读取 ----

/**
 * 读一条 SSE 响应，按帧回调。
 *
 * **不用 `EventSource`**：它只能发 GET、**读不出 401 的响应体**（门禁会 401，那时它
 * 只会静默重试，界面表现为"页面不更新"却没有一句提示），也无法复用这里的帧解析。
 * 协作通道（第 ⑤ 环）与生成流因此走同一条路：`fetch` + `ReadableStream` 自己切帧。
 *
 * 帧形状只有一种（`data: {JSON}\n\n`，以 `data: [DONE]` 收尾，SSE 注释行如
 * `: ping` 直接忽略）。**一份解析**是刻意的：两条流各写一份就会各自漂移，而漂移的
 * 表现是"同样的网络条件下只有一条流偶发丢帧"。
 */
async function readSse<T>(response: Response, onEvent: (event: T) => void): Promise<void> {
  if (!response.ok || !response.body) throw await toApiError(response);

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  const flush = (frame: string) => {
    const line = frame.split('\n').find(part => part.startsWith('data: '));
    if (!line) return;
    const data = line.slice(6).trim();
    // 终止帧沿用 OpenAI 的 [DONE] 约定，不是 JSON，遇到即表示流正常结束。
    if (data === '[DONE]') return;
    try {
      onEvent(JSON.parse(data) as T);
    } catch {
      // 单帧解析失败不该打断整条流，跳过即可。
    }
  };

  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut = buffer.indexOf('\n\n');
      while (cut >= 0) {
        flush(buffer.slice(0, cut));
        buffer = buffer.slice(cut + 2);
        cut = buffer.indexOf('\n\n');
      }
    }
    if (buffer.trim()) flush(buffer);
  } catch (error) {
    // 主动取消不是错误；其余中断要让调用方知道流没走完，否则界面会停在
    // 「正在生成」上，看起来像卡死。
    if ((error as Error).name === 'AbortError') return;
    throw new ApiError(0, 'stream_interrupted', '连接中断，请重试。');
  }
}

/**
 * 通用 SSE 读取：POST 一个 JSON，按帧回调。
 *
 * 用 POST 是因为生成请求的输入文本可能很长（GET 的 URL 放不下）。
 */
async function postSse<T>(
  url: string,
  body: unknown,
  onEvent: (event: T) => void,
  signal?: AbortSignal,
): Promise<void> {
  let response: Response;
  try {
    response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
      // 与 `request()` 同一个理由：会话 cookie 不带上，生成请求就是"未登录"的。
      credentials: 'include',
    });
  } catch (error) {
    if ((error as Error).name === 'AbortError') return;
    throw new ApiError(0, 'network_error', '无法连接后端，请确认服务已启动。');
  }

  await readSse<T>(response, onEvent);
}

export function runAgentStream(
  body: AgentRunRequest,
  onEvent: (event: AgentEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return postSse<AgentEvent>(`${BASE}/agent/runs/stream`, body, onEvent, signal);
}

// ---- 常驻通道（协作五环的第 ⑤ 环）----

/**
 * 订阅一张图的变更，收到帧就回调。**这条连接不会自己结束**（除非图被删掉）。
 *
 * 调用方负责在换图 / 卸载时 `abort()`：`signal` 是唯一的收尾入口，所以这里不返回
 * 任何"关闭"函数——两套收尾机制最终会有一套没人调。
 *
 * 首帧是 `hello`（带当前版本），它承担断线恢复：调用方拿它与自己手上那份比，落后就
 * 拉一次。重连本身也由调用方做（`stores/mindmap.ts` 的 `startLive`），因为退避策略
 * 需要知道"为什么断了"，而这里只能看到一次 `fetch` 失败。
 */
export async function streamMindMapChanges(
  id: string,
  onChange: (change: MapChange) => void,
  signal: AbortSignal,
): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${BASE}/mindmaps/${encodeURIComponent(id)}/events`, {
      method: 'GET',
      // 显式声明：SSE 的 `Accept` 让"我要一条流"在服务端日志与代理里都可辨。
      headers: { Accept: 'text/event-stream' },
      credentials: 'include',
      signal,
    });
  } catch (error) {
    if ((error as Error).name === 'AbortError') return;
    throw new ApiError(0, 'network_error', '无法连接后端，请确认服务已启动。');
  }

  await readSse<MapChange>(response, onChange);
}

// ---- 运行台账（run 的身份与草稿）----

/**
 * 上次跑完、但结果还没被保存的运行。
 *
 * 默认取后端给的"有结果且没保存过"那一批，其中**包含"被取消但已经产出结果"的
 * 运行**：那正是"关掉页面那 40 秒别白花"要捡回来的东西。只查 `done` 的话，
 * 结果会被写进库、然后再也没人读过——表就成了一行字。
 */
export function listRuns(status?: RunSummary['status']): Promise<RunSummary[]> {
  const query = new URLSearchParams({ unapplied: 'true' });
  if (status) query.set('status', status);
  return request<RunSummary[]>(`/agent/runs?${query.toString()}`);
}

/** 单条详情，带结果正文。只有点「载入」时才值得走这一趟。 */
export function getRun(runId: string): Promise<RunDetail> {
  return request<RunDetail>(`/agent/runs/${encodeURIComponent(runId)}`);
}

/**
 * 这次生成的结果**被保存进库了**。
 *
 * 它不是"用户点了应用"（那个动作已经不存在了，生成结果直接落画布）：删掉候选层
 * 之后，`applied_at` 回答的是"这份结果后来有没有存下来"，也正是"下次进页面还要
 * 不要提醒"的判据。幂等，只在本来为空时打第一个时间戳，所以前端可以放心重试。
 */
export function markRunSaved(runId: string): Promise<void> {
  return request<void>(`/agent/runs/${encodeURIComponent(runId)}/applied`, {
    method: 'POST',
  });
}

// ---- 结构诊断与建议（两个都只读）----

/**
 * `POST /optimization/*` 的请求体。
 *
 * `sources` 为空时**不发这个字段**：与保存请求同一条约定——"这次没带材料"与"这个
 * 字段不存在"对读的人来说是同一件事，而少发一个字段让一次不带材料的体检与上一版
 * 逐字节相同。后端两个端点共用 `CheckRequest`，`sources=None` 就是"不做引用核验"。
 */
function optimizationBody(
  content: DiagramContent,
  sources?: Source[],
): { content: DiagramContent; sources?: Source[]; link?: boolean } {
  const body: { content: DiagramContent; sources?: Source[]; link?: boolean } = { content };
  if (sources && sources.length) body.sources = sources;
  return body;
}/**
 * 只读诊断：单子节点 / 深度上限 / 同级重名，给了 `sources` 时还会按原文核验引用。
 *
 * **它不改任何东西**（后端 docstring：“只读诊断”）：不落库、不写回树、不调模型。
 * 所以"生成完成之后自动跑一次"是安全的，也可以放心重跑——重跑一百次与一次等价。
 *
 * 形状做了一次归一（`Array.isArray`）：后端换版本、或者测试替身回了个空对象时，
 * 界面拿到的是"零条诊断"，而不是一个 undefined 崩在半路。诊断是附加信息，
 * 拿不到就当没有——它不该把生成结果的成功态弄成失败态。
 */
export async function checkOptimization(
  content: DiagramContent,
  sources?: Source[],
): Promise<CheckResponse> {
  const body = await request<Partial<CheckResponse>>('/optimization/check', {
    method: 'POST',
    body: JSON.stringify(optimizationBody(content, sources)),
  });
  return { diagnostics: Array.isArray(body?.diagnostics) ? body.diagnostics : [] };
}

/**
 * 候选修改（**用户确认后才应用**；后端目前没有自动应用接口）。
 *
 * 与 `checkOptimization` 分成两个函数，不是把两者合并成一次往返：`check` 是免费的
 * 只读诊断，`suggest` 现在有两处会花钱——模型层（近义判定）与 link 层（"这个节点
 * 该挂在谁下面"）。分开之后"免费的自动体检"与"点了才发的建议"各走各的路径。
 *
 * `options.link` 明确传 `false` 时这一层一次调用都不发（后端 `link` 字段）；
 * 不传 = 由后端按部署开关决定（缺省开，见 `optimization/router.py` 的注释）。
 * 这里**不主动传 true**：默认值只有一处（服务端），前端再写一份就会在两边漂。
 */
export async function suggestOptimization(
  content: DiagramContent,
  sources?: Source[],
  options: { link?: boolean } = {},
): Promise<SuggestResponse> {
  const payload = optimizationBody(content, sources);
  if (options.link !== undefined) payload.link = options.link;
  const body = await request<Partial<SuggestResponse>>('/optimization/suggest', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
  return {
    suggestions: Array.isArray(body?.suggestions) ? body.suggestions : [],
    diagnostics: Array.isArray(body?.diagnostics) ? body.diagnostics : [],
    // `null` 与"没这个字段"都表示这次没跑 link 那一层，界面据此不加那一段话。
    link: body?.link ?? null,
  };
}

// ---- 自动修复（三条"修法唯一"的规则）----

/**
 * 一条修复动作。`kind` 是 `merge_duplicate` / `collapse_chain`（后端
 * `RepairKind`），`code` 是它对应的诊断码——一次合并可能同时被两个码解释，
 * 所以两者分开（与后端同一条口径）。
 */
export interface RepairStep {
  code: string;
  kind: string;
  node_id: string;
  /** 一句人话，界面逐条显示"改了什么"。后端保证它写清了新标题是什么。 */
  message: string;
  /**
   * 反操作（`RepairUndo`：槽位 + 字段快照 + 重定向记录）。
   *
   * **前端不读它**。撤销走 store 的快照栈（一步回到修复之前），不逐条重放
   * `RepairUndo`——理由写在 `stores/mindmap.ts::replaceContent`。所以这里故意
   * 声明成 `unknown` 而不是把后端那个结构抄一遍：抄一份没人读的类型，只会在后端
   * 改字段时给出假的"我懂它"。
   */
  undo?: unknown;
}

/** 看到了但没修的那一条（超出契约上限、或诊断在处理途中过期）。 */
export interface RepairSkip {
  code: string;
  node_id?: string | null;
  reason: string;
}

export interface RepairResult {
  /** 修好的树。**整体替换**，不是补丁：修复会删节点、改标题、搬子树。 */
  content: MindMapContent;
  applied: RepairStep[];
  skipped: RepairSkip[];
  /** 修完之后重跑的 `check()`：界面据此说"还剩几条"。 */
  diagnostics: Diagnostic[];
  steps: number;
  /** 一句人话（无修复时是空串），例如"合并了 3 处同级重名"。 */
  summary: string;
}

/**
 * 把树修到不动点（`POST /optimization/repair`）。
 *
 * ## 它不进 openapi 快照，但接口是通的
 *
 * 后端那条路由挂着 `include_in_schema=False`（理由见 `optimization/router.py`：
 * 这一轮 `openapi.json` 与 `schema.d.ts` 由另一条线在改，不能重导）。那一个参数
 * **只影响文档与生成的类型**，不影响路由本身——所以这里手写上面那几个类型，
 * 请求照常打到 `POST /api/optimization/repair`。等快照能重导的那一轮，把这段换成
 * 生成的类型，`include_in_schema` 一起删掉（两步都要做）。
 *
 * ## 为什么不带 `codes`
 *
 * 后端缺省就是三条全修。规则之间是有交互的（合并会改同名集合、压链会改 label，
 * 所以它两段交替到不动点），分三次点会得到"每点一次都还没修完"。要细分的时候
 * 让后端定义清楚"只修合并"是什么意思，而不是让前端凭 `codes` 参数猜。
 *
 * ## 失败形状
 *
 * 诊断类响应（check/suggest）拿不到时降级成"零条"；这个**不能降级**：返回体里没有
 * `content` 就等于"没有可落地的树"，静默返回一棵原样的树会让用户以为修过了。
 */
export async function repairOptimization(content: DiagramContent): Promise<RepairResult> {
  const body = await request<Partial<RepairResult>>('/optimization/repair', {
    method: 'POST',
    body: JSON.stringify({ content }),
  });
  if (!body?.content) {
    throw new ApiError(200, 'empty_repair', '后端没有返回修复结果，这次修复没有落地。');
  }
  const applied = Array.isArray(body.applied) ? body.applied : [];
  return {
    content: body.content as MindMapContent,
    applied,
    skipped: Array.isArray(body.skipped) ? body.skipped : [],
    diagnostics: Array.isArray(body.diagnostics) ? body.diagnostics : [],
    // 后端给了就信它，没给就按 `applied` 数：这条数字界面要显示，不能是 NaN。
    steps: typeof body.steps === 'number' ? body.steps : applied.length,
    summary: typeof body.summary === 'string' ? body.summary : '',
  };
}

// ---- 文档上传 ----

/**
 * 上传的超时（毫秒）。**不是性能预算，是"别让界面永远等下去"的那条线。**
 *
 * 取 180 秒的理由：后端解析 Word/PPT 要先用 Docling（进程内单例，冷启动实测
 * 102.6 秒），而 `_parse_lock` 是串行的——第二个并发上传还要排在后面。所以超时
 * 必须宽到不误杀第一次的冷启动，又要窄到用户不会对着"正在解析…"看十分钟。
 *
 * `.md` / `.adoc` 现在走文本直通（0.6 ms），不受这条线影响；它保护的是真会慢的
 * 那几档（docx/pdf/扫描件）。
 *
 * **音频不走这条线**，见 `audioTimeoutMs`：录音时长没有上限，固定的 180 秒会把
 * 十分钟的会议录音截断在半路。
 */
export const UPLOAD_TIMEOUT_MS = 180_000;

/**
 * 音频超时的固定部分。**这是后端预算的镜像，不是自己定的一档**：
 *
 * 后端 `asr_local.py` 的一次上传最坏要花 `READY_TIMEOUT(60s)`（冷加载子进程）
 * `+ LANES_MAX(2) × BASE_TIMEOUT(60s)`（`_request` 的等待上限，每个车道各一份）
 * 再加按秒的部分。前端比它窄 = "后端还在算、前端已经 abort"，用户看到的是
 * "转写成功但上传失败"，而服务端那次 CPU 已经白花了。
 */
export const AUDIO_TIMEOUT_BASE_MS = 60_000 + 2 * 60_000;

/**
 * 音频超时里按秒计的部分。**按本地 ASR 在最坏情况下的 RTF 取**。
 *
 * 2C2G 真机实测（`docs/ASR-2C2G-FEASIBILITY.md`）：空载 RTF 0.116，一个核被别的
 * 进程占满时 0.308。取 0.5 留 1.6 倍余量——超时宁宽勿窄，因为窄了的表现是"转写
 * 成功但用户看到失败"，那种失败还会让已经花掉的几分钟 CPU 白费。
 *
 * `× 2` 是车道数：双声道走"两路同时在说话"那条支时，后端是**顺序**跑两趟
 * （`asr_local.py` 的 `for lane in lanes`），两趟各拿一份按秒预算，不是均摊。
 */
export const AUDIO_TIMEOUT_PER_SECOND_MS = 500 * 2;

/**
 * 录音时长未知时的兜底（毫秒）。10 分钟 = 前端 `HARD_LIMIT_SECONDS` 的上限。
 * 拿不到 duration 时按上限算，宁可多等也不能截断。
 */
export const AUDIO_TIMEOUT_UNKNOWN_MS = AUDIO_TIMEOUT_BASE_MS + 600 * AUDIO_TIMEOUT_PER_SECOND_MS;

/**
 * 按录音时长算音频上传的超时。
 *
 * `durationSeconds` 为 `undefined` / 非法值时退回上限——**不要退回 180 秒**：
 * 那个数对音频没有意义，它会让"录音越长越容易失败"，而失败长得像"解析出错"。
 */
export function audioTimeoutMs(durationSeconds?: number): number {
  if (durationSeconds === undefined || !Number.isFinite(durationSeconds) || durationSeconds <= 0) {
    return AUDIO_TIMEOUT_UNKNOWN_MS;
  }
  return Math.ceil(AUDIO_TIMEOUT_BASE_MS + durationSeconds * AUDIO_TIMEOUT_PER_SECOND_MS);
}

/** 把两个信号合成一个：任一 abort 就 abort。`AbortSignal.any` 出了 ES2024，不指望。 */
function anySignal(signals: Array<AbortSignal | undefined>): AbortSignal {
  const fused = new AbortController();
  for (const signal of signals) {
    if (!signal) continue;
    if (signal.aborted) {
      fused.abort();
      break;
    }
    signal.addEventListener('abort', () => fused.abort(), { once: true });
  }
  return fused.signal;
}

/**
 * 上传文档，由后端解析成文本来源。
 *
 * 不走 request()：它固定带 `Content-Type: application/json`，而 multipart 的
 * boundary 必须由浏览器自己生成。手动设头的结果是后端拆不出 file 字段，
 * 所以这里只给 method 和 body，让 fetch 自己填类型。
 *
 * **带超时**：这条 fetch 曾经是裸的。后端的 Docling 第一次解析要 102 秒，而前端
 * 除了「正在解析…N 秒」之外什么都不说、永远不放弃——用户看到的是一颗永远不会亮的
 * 「生成导图」和一句没有下文的等待（`docs/ACCEPTANCE-WALKTHROUGH-2026-11-28.md`
 * §四.2，3 次实测 2 次卡在这里）。超时之后抛一个**可分辨**的错误码，调用方据此
 * 落到「重试解析」，而不是停在 `parsing` 上不动。
 */
export async function uploadDocument(
  file: File,
  signal?: AbortSignal,
  timeoutMs: number = UPLOAD_TIMEOUT_MS,
): Promise<CreateTextSourceResponse> {
  const form = new FormData();
  form.append('file', file);

  const timeout = new AbortController();
  const timer = setTimeout(() => timeout.abort(), timeoutMs);
  const fused = anySignal([signal, timeout.signal]);

  let response: Response;
  try {
    response = await fetch(`${BASE}/ingestion/files`, {
      method: 'POST', body: form, signal: fused, credentials: 'include',
    });
  } catch {
    if (timeout.signal.aborted) {
      throw new ApiError(
        0,
        'upload_timeout',
        `上传超过 ${Math.round(timeoutMs / 1000)} 秒还没有结果，这次解析没有完成。`
        + '第一次解析 Word / PDF / PPT 要先加载解析器，可能要等一两分钟；'
        + '也有可能这个文件太大。可以点「重试解析」，或者换一份更小的文件。',
      );
    }
    throw new ApiError(0, 'network_error', '无法连接后端，请确认服务已启动。');
  } finally {
    clearTimeout(timer);
  }

  if (!response.ok) throw await toApiError(response);

  const body = (await response.json().catch(() => null)) as CreateTextSourceResponse | null;
  if (!body?.source?.id) {
    // 契约里解析失败一定走 422；拿到空壳说明后端出了问题，别把 undefined 传给下一步。
    throw new ApiError(response.status, 'empty_source', '后端没有返回解析结果，请重试。');
  }
  // **整个应答而不是只 `source`**：带图 PDF 会多出 `attachments`（它内嵌的那些图，
  // 各自是一份独立的图片材料）。只把 `source` 传出去，那几张图就永远进不了生成请求
  // 的 `sources`——后端会认为节点上的配图引用指向本次输入之外的东西。
  return body;
}

/**
 * 按 URL 读一篇网页 → 一份材料（`POST /api/knowledge/fetch`）。
 *
 * 与 `uploadDocument` 共用同一套错误处理：后端已经把三种失败分成了三种状态码
 * （409 没打开 / 503 没配 key / 502 抓不到），`ApiError.message` 里就是给人看的那句话，
 * 调用方**直接显示**，不要再拼一层"抓取失败"——那会把"去把开关打开"盖成一句废话。
 */
export async function fetchUrlSource(url: string, signal?: AbortSignal): Promise<Source> {
  const body = await request<CreateTextSourceResponse>('/knowledge/fetch', {
    method: 'POST',
    body: JSON.stringify({ url }),
    signal,
  });
  if (!body?.source?.id) {
    throw new ApiError(0, 'empty_source', '后端没有返回抓取结果，请重试。');
  }
  return body.source;
}

// ---- 用户偏好 ----

/**
 * 全部偏好，带每条的"上次生效"。
 *
 * 启动时调一次，结果填进 `usePrefs` 与 `useGenerationOptions`：偏好面板要列它，
 * 生成面板的下拉要拿它当预填值。**两处读同一份**——各拉一次会先制造"面板改完、
 * 下拉没变"的空窗。
 */
export function listPrefs(): Promise<Pref[]> {
  return request<Pref[]>('/prefs');
}

/**
 * 写一条。`changed=false` 表示这次提交没有改变任何东西（同值）。
 *
 * `source` 只有用户在建议里点"设为默认"时才传 `suggestion_accepted`：两种来源在
 * 面板上显示不同的标签，而那个区别只有写入的这一刻知道。
 */
export function setPref(
  key: string,
  value: string,
  source: 'user_explicit' | 'suggestion_accepted' = 'user_explicit',
): Promise<SavedPref> {
  return request<SavedPref>(`/prefs/${encodeURIComponent(key)}`, {
    method: 'PUT',
    body: JSON.stringify({ value, source }),
  });
}

/** 删一条。**硬删**：没有软删，也就不存在"删了但还能翻出来"这种界面谎言。 */
export function deletePref(key: string): Promise<void> {
  return request<void>(`/prefs/${encodeURIComponent(key)}`, { method: 'DELETE' });
}

/**
 * 候选建议，**只读不落库**。
 *
 * 用户点"设为默认"才会走 `setPref`；点了"不用"则什么都不发生——一次拒绝不需要
 * 留下任何记录。
 */
export function listPrefSuggestions(): Promise<PrefSuggestion[]> {
  return request<PrefSuggestion[]>('/prefs/suggestions');
}

// ---- 模型设置 ----

/**
 * 当前生效的模型配置与每一项的来源。
 *
 * **响应里没有明文密钥**，只有 `api_key_masked`（`…abcd`）。面板打开时调一次，
 * 之后每次保存都拿响应就地更新，不重拉——重拉会多一次"刚存的值还没刷新到界面"
 * 的窗口。
 */
export function getModelSettings(): Promise<ModelSettings> {
  return request<ModelSettings>('/settings/model');
}

/**
 * 保存。**改完立即生效，不用重启后端**：所有模型出口每次调用都重新解析配置。
 *
 * 空串的语义按字段不同（见 `SaveModelSettingsRequest`）：`api_key` 空串 = 不改，
 * `base_url` / `model` 空串 = 回落环境变量。
 */
export function saveModelSettings(
  body: SaveModelSettingsRequest,
): Promise<SaveModelSettingsResponse> {
  return request<SaveModelSettingsResponse>('/settings/model', {
    method: 'PUT',
    body: JSON.stringify(body),
  });
}

/**
 * 发一次最小 chat 请求（`max_tokens=1`）验证地址 / 密钥 / 模型名。
 *
 * `ok=false` 时**不是异常**：它是"这次连不上"的结论，HTTP 状态仍是 200，调用方
 * 把 `message` 直接显示在面板里。只有三项都没配才会抛 `ApiError`（400）。
 */
export function testModelSettings(
  body: TestModelSettingsRequest = {},
): Promise<TestModelSettingsResponse> {
  return request<TestModelSettingsResponse>('/settings/model/test', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

// ---- 账号与会话 ----
//
// 这一组**没有 token 参数，也没有 token 返回值**：会话是 HttpOnly cookie，浏览器
// 自己带、自己存。代价是每个请求都得带凭证（`request()` 里已经 `credentials:
// 'same-origin'`），收益是 XSS 偷不到它——JS 连读都读不到。
//
// 这一批只把调用面搭起来，界面还没有登录入口（见 `app/auth/__init__.py`：门禁按
// 接口逐个打开，先有身份层再上门）。

/**
 * 当前是谁。**永远 200**，未登录时 `kind` 是 `'guest'` 或 `'anonymous'`。
 *
 * 它会顺手发游客 cookie（全站唯一发它的地方），所以**界面启动时该调一次**——
 * 不调的话这台浏览器就没有编号，免费额度那一批会把它当成"没来过"。
 */
export function whoAmI(): Promise<WhoAmI> {
  return request<WhoAmI>('/auth/me');
}

/** 注册。成功即登录（201 + 会话 cookie），不需要再走一次登录。 */
export function register(body: Credentials): Promise<AuthUser> {
  return request<AuthUser>('/auth/register', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

/** 登录。账号或密码不对统一 401 `auth_bad_credentials`（不区分是哪一项错）。 */
export function login(body: Credentials): Promise<AuthUser> {
  return request<AuthUser>('/auth/login', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

/** 登出。幂等：本来就没登录也是 204。 */
export function logout(): Promise<void> {
  return request<void>('/auth/logout', { method: 'POST' });
}

/** 改密码。需要已登录 + 旧密码；改完**所有设备都要重新登录**（会话全撤销）。 */
export function changePassword(body: ChangePasswordRequest): Promise<void> {
  return request<void>('/auth/password', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

// ---- 知识库 ----

/**
 * 库里的材料列表。**不受 `MINDMAP_LIBRARY_SEARCH` 影响**：那个开关管的是
 * "生成时要不要从库里捞材料"，这里只是把库里有什么显示出来。
 */
export function listLibrary(limit = 50): Promise<LibraryList> {
  return request<LibraryList>(`/knowledge/library?limit=${limit}`);
}

/**
 * 单份材料的正文。
 *
 * 不传 `limit` 时后端回前 4000 字（预览口径，知识库面板用的就是它）。
 * 传 `limit` 可以要更多，上限由后端 schema 挡（超出是 422，不是静默夹断）——
 * "点引用跳原文"必须能拿到引用位置之前的正文，而 `SourceRef.start/end` 是
 * 全文码点偏移，只给前 4000 字的话引用落在第 20000 字处就什么都看不见。
 */
export function readLibrarySource(id: string, limit?: number): Promise<LibrarySource> {
  const query = limit == null ? '' : `?limit=${Math.floor(limit)}`;
  return request<LibrarySource>(`/knowledge/library/${encodeURIComponent(id)}${query}`);
}

/**
 * 删掉库里的一份材料。**被导图引用时会先被拦一次**（409 `source_cited`，`detail.cited_by`
 * 是被几张图引用）：那几张图不会坏，但引用这些材料的节点打开时是"来源原文不可用"，
 * 且正文没了就再也没法回填。确认之后带 `force=true` 再调一次才真删。
 *
 * 409 不是错误分支里最难写的那种——它带着可执行的下一步（"带 force 再来一次"），
 * 所以界面要能读到 `detail.cited_by` 并把代价写清楚，而不是显示一句"删除失败"。
 */
export function deleteLibrarySource(id: string, force = false): Promise<LibraryDeletion> {
  const query = force ? '?force=true' : '';
  return request<LibraryDeletion>(
    `/knowledge/library/${encodeURIComponent(id)}${query}`,
    { method: 'DELETE' },
  );
}

/**
 * 库里现存的实体别名（`alias → canonical`）。`configured=false` 是"图存储没开"，
 * 与"没有别名"必须分开显示：前者要去配 Neo4j，后者要去跑实体消解。
 */
export function listAliases(limit = 500): Promise<AliasListing> {
  return request<AliasListing>(`/knowledge/aliases?limit=${Math.floor(limit)}`);
}

/**
 * 删掉一条别名。`canonical` 只用于"同一别名指向两个主名"的情形（同名不同类型的
 * 节点），给上它只删这一对。
 *
 * 别名不参与证据：删掉之后这两个名字重新是两个实体，挂在它们身上的证据边一条不动。
 * 所以"删错别名"是可逆的语义修正，不需要备份——但**不要用重跑实体消解来改**，
 * 那会按同一批阈值把它重新猜回来。
 */
export function deleteAlias(alias: string, canonical?: string): Promise<AliasDeletion> {
  const query = canonical ? `?canonical=${encodeURIComponent(canonical)}` : '';
  return request<AliasDeletion>(
    `/knowledge/aliases/${encodeURIComponent(alias)}${query}`,
    { method: 'DELETE' },
  );
}

/** 清空全部别名（"这一批合并全错了"的退路，别拿它当常规修正手段）。 */
export function clearAliases(): Promise<AliasClearance> {
  return request<AliasClearance>('/knowledge/aliases', { method: 'DELETE' });
}

export function startAliasPreview(): Promise<AliasPreview> {
  return request<AliasPreview>('/knowledge/aliases/candidates', { method: 'POST' });
}

export function readAliasPreview(jobId: string): Promise<AliasPreview> {
  return request<AliasPreview>(`/knowledge/aliases/candidates/${encodeURIComponent(jobId)}`);
}

export function cancelAliasPreview(jobId: string): Promise<AliasPreview> {
  return request<AliasPreview>(`/knowledge/aliases/candidates/${encodeURIComponent(jobId)}`, {
    method: 'DELETE',
  });
}

export function applyAliasPreview(body: AliasApplyRequest): Promise<AliasApplyResult> {
  return request<AliasApplyResult>('/knowledge/aliases/apply', {
    method: 'POST', body: JSON.stringify(body),
  });
}

// ---- 导出 ----

/**
 * 四种导出都是纯文本响应，不能走 request()——它固定按 JSON 解析。
 *
 * `json` 是**唯一无损**的一种：另外三种都只有一个文字槽位（正文优先），
 * `note` / `detail` 的区分、颜色、图标、图型、附加边往返一次就退化了。
 * 它也是导入的保底——"导出改一改再导入"只有这条路能保证一条都不丢。
 */
export type ExportFormat = 'puml' | 'markdown' | 'opml' | 'json';

const EXPORT_META: Record<ExportFormat, { label: string; extension: string }> = {
  puml: { label: 'PlantUML', extension: 'puml' },
  markdown: { label: 'Markdown', extension: 'md' },
  opml: { label: 'OPML', extension: 'opml' },
  json: { label: 'JSON', extension: 'json' },
};

export function exportLabel(format: ExportFormat): string {
  return EXPORT_META[format].label;
}

/** 文件名用导图标题，但要去掉路径分隔符等非法字符——标题是模型生成的自由文本。 */
export function exportFilename(format: ExportFormat, title: string): string {
  const safe = title.replace(/[\\/:*?"<>|\r\n]/g, '_').trim() || '导图';
  return `${safe}.${EXPORT_META[format].extension}`;
}

export async function exportMindMap(
  format: ExportFormat,
  content: DiagramContent,
): Promise<string> {
  let response: Response;
  try {
    response = await fetch(`${BASE}/export/${format}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      // 后端四种导出统一取 `note or label`（JSON 除外，它全字段照抄），这里直接发
      // 原样内容：前端不再自己做"把正文折进标题"的拼接，避免同一份内容两端拼出两种结果。
      body: JSON.stringify({ content }),
      credentials: 'include',
    });
  } catch {
    throw new ApiError(0, 'network_error', '无法连接后端，请确认服务已启动。');
  }

  if (!response.ok) throw await toApiError(response);
  return response.text();
}

// ---- 导入 ----

/**
 * 上传一个已有的思维导图文件，由后端识别格式并解析成一份 `DiagramContent`。
 *
 * 与 `uploadDocument` 同一个形状（multipart 不能走 `request()`：它固定带
 * `Content-Type: application/json`，而 multipart 的 boundary 必须由浏览器生成）。
 *
 * **后端只解析不落库**：拿到 `content` 之后由 store 装进画布，形态是"有未保存
 * 修改的新导图"，用户点保存才写库。这样导入失败不会污染已有数据。
 */
export async function importMindMap(
  file: File,
  signal?: AbortSignal,
): Promise<ImportResult> {
  const form = new FormData();
  // 字段名必须是 `file`：后端签名是 `file: UploadFile = File(...)`。
  form.append('file', file);

  let response: Response;
  try {
    response = await fetch(`${BASE}/mindmaps/import`, {
      method: 'POST', body: form, signal, credentials: 'include',
    });
  } catch {
    throw new ApiError(0, 'network_error', '无法连接后端，请确认服务已启动。');
  }

  if (!response.ok) throw await toApiError(response);

  const body = (await response.json().catch(() => null)) as ImportResult | null;
  if (!body?.content) {
    // 契约里失败一定走 400；拿到空壳说明后端出了问题，别把 undefined 塞进画布。
    // 这里判的是"有没有 content"，不是"有没有 content.root"：导入的产物可能是
    // 鱼骨图或流程图，那两个顶层结构上没有 `root`。
    throw new ApiError(response.status, 'empty_import', '后端没有返回解析结果，请重试。');
  }
  return body;
}

// ---- 多语言翻译（`backend/app/translate/router.py`）----
//
// 三个端点分两档权限：两条读（图存在即可，单图读是共享的）与一条写（要 `write`，
// 拒绝是 403 `map_forbidden` 而不是 404——图你看得见，装它不存在只会让人以为自己的
// 图丢了）。403 那句话已经写了下一步（"让创建者把你加成可写"），调用方直接显示，
// 不要再拼一层"翻译失败"把可执行的下一步盖成一句废话。

/**
 * 逐节点的语言检测。**不花钱、不落库**：纯码点统计，一千个节点是毫秒级。
 *
 * 存在的理由是"翻译之前先看一眼"：纯汉字的短标题在中文与日文之间分不开，而用户在点
 * 翻译之前，应该能先看到"这条被当成了什么语言"（判据见 `backend/app/translate/detect.py`）。
 */
export function getMapLanguages(mapId: string): Promise<LanguageGuess[]> {
  return request<LanguageGuess[]>(`/mindmaps/${encodeURIComponent(mapId)}/languages`);
}

/**
 * 这张图在某条语向下的译文全貌。
 *
 * `stale` 与 `missing` 是**读时算的**（`stale` 由 `source_hash` 与当前源文案比一次），
 * 所以界面每次都取这一份、用完就丢：一旦前端自己推导或缓存，"改动源文案之后这条译文
 * 该不该标过期"就有了第二个判据，两份判据迟早给出两个答案——而用户看到的是自己的
 * 译文莫名其妙地不更新。
 */
export function getMapTranslations(
  mapId: string,
  lang: TargetLang,
): Promise<TranslationView> {
  return request<TranslationView>(
    `/mindmaps/${encodeURIComponent(mapId)}/translations?lang=${encodeURIComponent(lang)}`,
  );
}

/**
 * 译一次，**边译边回调**：每落库一批就来一帧 `batch`，画布可以一条条变。
 *
 * ## 为什么界面上只有这一条写路径
 *
 * 后端有两条同源出口：`POST …/translations`（一个请求 = 一份完整回执，跑批/脚本用）
 * 与 `POST …/translations/stream`（逐批推帧）。**界面前端只接后者**：一次性那条要
 * 等 36–60 秒，而这 40 秒里用户不知道发生了什么。同步那条因此没有 client 函数——
 * 一个"存在但谁也不调"的导出函数，正是 `scripts/find_unwired.mjs` 要报的形状；
 * 留一条语义更弱的旁路只会让人以为它还有别的用。
 *
 * ## 为什么是 SSE（`postSse`）而不是轮询
 *
 * 要的粒度是**每一条**。轮询最便宜（零后端改动），但它给的粒度是轮询间隔：一张 121
 * 节点的图，按字数切出来的批是 10–17 条，轮询只会看到"0 → 17 → 30 → 40"三次跳变，
 * 每跳一次还要重读整张译文表。而这条流的帧解析器仓库里已经有了（生成流与协作通道
 * 共用 `readSse`），多一条流不新增任何解析代码。
 *
 * ## 为什么不选 WebSocket
 *
 * 协作那条通道只推版本号，为翻译单开一条 WebSocket 要造第二套鉴权、重连与帧格式——
 * 换来的表达力在这里一条都用不上（不需要双向、不需要二进制）。
 *
 * `signal` 是唯一的收尾入口：换图 / 重新点翻译 / 卸载时调用方 `abort()` 它。
 */
export function translateMapStream(
  mapId: string,
  body: { lang: TargetLang; node_ids?: readonly string[]; force?: boolean },
  onFrame: (frame: TranslateFrame) => void,
  signal?: AbortSignal,
): Promise<void> {
  const payload: { lang: TargetLang; node_ids?: string[]; force: boolean } = {
    lang: body.lang,
    force: body.force === true,
  };
  if (body.node_ids && body.node_ids.length > 0) payload.node_ids = [...body.node_ids];
  return postSse<TranslateFrame>(
    `${BASE}/mindmaps/${encodeURIComponent(mapId)}/translations/stream`,
    payload,
    onFrame,
    signal,
  );
}
