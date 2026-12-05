import type { AgentEvent } from '../api/types';
import { SILENT_HINT_SECONDS } from './run-status';
import { agentToolName } from './tool-labels';

/**
 * 步骤行（输入框上沿顶出来的那条标签）的取值：把事件流折成"此刻在做哪一步"。
 *
 * 它原来只认 `thinking` 帧，模型不出 reasoning 时整轮运行都不出现。现在工具帧、
 * 阶段帧、节点生长帧都进来，整轮运行期间它一直在。
 *
 * 纯函数、不碰 store：每条规则都能单独钉用例，组件只负责把结果摆上去。
 */

/** 两种色调：等模型（淡）与在工具里（强调）。 */
export type RunStepTone = 'thinking' | 'tool';

/**
 * 等模型那一步的步骤名。**深度思考关闭时它必须换说法**：档位 off 的模型把话
 * 写在正文里，后端把这段正文也当"思考帧"推上来（`provider._read_stream`——
 * 那是"它在动"的唯一证据），于是一行明明是正文的字挂着"思考中"，用户会以为
 * 模型在偷偷思考。调用方把开关状态传进来，这两个词二选一。
 */
export const THINKING_LABEL = '思考中';
export const MODEL_OUTPUT_LABEL = '模型输出';

export interface RunStepState {
  /** 步骤名："思考中" / "联网搜索" / "生成导图"…… */
  label: string;
  /** 这一步自己的说明：阶段帧的那句话，或工具调用的参数。 */
  detail: string;
  /**
   * 最近一帧是不是模型的实时文字（`thinking` 帧）。是的话这一行显示思考尾巴，
   * 静默超过 `SILENT_HINT_SECONDS` 后退回 `detail`。
   */
  streaming: boolean;
  tone: RunStepTone;
  /** `tool_start` 之后、`tool_end` 之前。工具里的 `thinking` 帧不换步骤名。 */
  insideTool: boolean;
  /** 这次工具调用里已经长出几个节点（`node_grow`）。0 = 还没长。 */
  grown: number;
  /**
   * 最近一帧带 `count`：那件事已经收尾，`count` 就是它的条数结果。
   *
   * 开始帧不带这个键、结束帧带（`0` 也算带），所以这里读的是**有没有**而不是值。
   * 它只影响一件事：收尾之后不再追加"已等 N 秒"——一件事已经做完了，界面却还在
   * 说"等"，那是把两帧搞混了。
   */
  settled: boolean;
}

export function initialRunStep(): RunStepState {
  return {
    label: '连接中',
    detail: '正在连接…',
    streaming: false,
    tone: 'thinking',
    insideTool: false,
    grown: 0,
    settled: false,
  };
}

/** `stage` 帧的稳定标识 → 步骤名。不在表里的标识保留当前步骤名，只换说明。 */
const STAGE_LABELS: Record<string, string> = {
  external_search: '联网搜索',
  graph_ingest: '图谱构建',
  skeleton: '定框架',
  branch_retrieval: '找证据',
  structure: '写结构',
  section_slice: '分章写结构',
  detail: '写说明',
};

/**
 * `model_facing` 的帧（`stage` 带 `model_facing: true`）：`detail` 是发给模型的
 * 指令或排障信息，不给用户看。
 *
 * 判据在**帧上**，不在这里再列一张阶段名单：名单是第二份真相，后端每加一个阶段
 * 就多一处要记得同步——`no_progress` 与 `demo` 当初就是这么漏掉的，用户于是读到
 * 了「到 16 次会停止这次运行」和「演示模式，不调用模型」。
 */

/** 工具参数里最能说明"这次在做什么"的几个键，按优先级排。 */
const ARG_KEYS = ['query', 'topic', 'label', 'title'];

const ARG_LINE_CHARS = 40;

/** 只认字符串：数字参数（层数、分支数）说明不了"这次在做什么"。 */
function argText(value: unknown): string {
  const text = Array.isArray(value)
    ? value.filter((item): item is string => typeof item === 'string').join(' / ')
    : typeof value === 'string' ? value : '';
  const trimmed = text.trim();
  return trimmed.length > ARG_LINE_CHARS ? `${trimmed.slice(0, ARG_LINE_CHARS)}…` : trimmed;
}

/** 工具调用的参数压成一句：检索词、主题，或第一个像话的字符串值。 */
export function toolArgLine(args: Record<string, unknown> | undefined): string {
  if (!args) return '';
  const keys = [
    ...ARG_KEYS.filter(key => key in args),
    ...Object.keys(args).filter(key => !ARG_KEYS.includes(key)),
  ];
  for (const key of keys) {
    const line = argText(args[key]);
    if (line) return line;
  }
  return '';
}

/** 一帧事件之后步骤行的状态。不相关的事件原样返回。 */
export function applyRunStep(
  state: RunStepState,
  event: AgentEvent,
  opts: { effortOff?: boolean } = {},
): RunStepState {
  const waitingLabel = opts.effortOff ? MODEL_OUTPUT_LABEL : THINKING_LABEL;
  switch (event.type) {
    case 'thinking':
      // 工具里的思考帧不换步骤名：模型是在定框架时想的，步骤名留着比换成"思考中"有用。
      return state.insideTool
        ? { ...state, streaming: true, settled: false }
        : { ...state, label: waitingLabel, detail: '', streaming: true, tone: 'thinking', settled: false };
    case 'tool_start':
      return {
        label: agentToolName(event.name),
        detail: toolArgLine(event.args_summary),
        streaming: false,
        tone: 'tool',
        insideTool: true,
        grown: 0,
        settled: false,
      };
    case 'stage': {
      if (event.model_facing) {
        return state.insideTool
          ? state
          : { ...state, label: waitingLabel, detail: '', streaming: false, tone: 'thinking' };
      }
      const label = STAGE_LABELS[event.stage] ?? (state.insideTool ? state.label : waitingLabel);
      return {
        ...state,
        label,
        detail: event.detail || event.stage,
        streaming: false,
        tone: 'tool',
        settled: event.count != null,
      };
    }
    case 'node_grow': {
      // 生长帧比阶段说明具体：结构那一次要写几分钟，数字在动就说明它在写。
      // 文案只说"已写出 N 个"——`grown` 是这一路本地数的，不是整棵树的总数。
      const grown = state.grown + 1;
      return { ...state, grown, detail: `已写出 ${grown} 个`, streaming: false };
    }
    case 'tool_end':
      // 工具一结束，循环就回去问模型下一步，这一行跟着回到等待档（档位 off 时
      // 那一步的"话"是正文，见模块头的说明）。
      return {
        label: waitingLabel, detail: '', streaming: false, tone: 'thinking',
        insideTool: false, grown: 0, settled: false,
      };
    default:
      return state;
  }
}

/** 步骤行上摆出来的三样东西。 */
export interface RunStepLine {
  label: string;
  text: string;
  tone: RunStepTone;
}

/**
 * 步骤行此刻显示什么。
 *
 * 思考尾巴只在模型还在吐字时显示：静默之后它是半截旧话，退回这一步的说明。
 * 等待中的行在文字后面追加"已等 N 秒"；没有别的文字时只显示这一句。
 *
 * 「完成」的行不追加：结束帧带 `count`（`settled`），那件事已经交出结果了，再挂
 * 一句"已等 20 秒"会把"做完了"读成"卡住了"。开始帧与结束帧共用同一个阶段名，
 * 前端只能靠这个键分开——`count` 的 `0` 也是有效结果（"一条都没搜到"）。
 */
export function runStepLine(
  step: RunStepState,
  streamTail: string,
  waitedMs: number,
): RunStepLine {
  const waiting = waitedMs >= SILENT_HINT_SECONDS && !step.settled;
  const body = step.streaming && !waiting && streamTail ? streamTail : step.detail;
  const waited = waiting ? `已等 ${waitedMs} 秒` : '';
  return {
    label: step.label,
    text: body && waited ? `${body} · ${waited}` : (body || waited),
    tone: step.tone,
  };
}
