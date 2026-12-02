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
}

export function initialRunStep(): RunStepState {
  return {
    label: '连接中',
    detail: '正在连接…',
    streaming: false,
    tone: 'thinking',
    insideTool: false,
    grown: 0,
  };
}

/** `stage` 帧的稳定标识 → 步骤名。不在表里的标识保留当前步骤名，只换说明。 */
const STAGE_LABELS: Record<string, string> = {
  external_search: '联网搜索',
  skeleton: '定框架',
  branch_retrieval: '找证据',
  structure: '写结构',
  section_slice: '分章写结构',
  detail: '写说明',
};

/** 循环层发给模型的阶段帧：`detail` 是给模型的指令，不给用户看。 */
const MODEL_FACING_STAGES = new Set(['准备', 'audit_pending']);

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
export function applyRunStep(state: RunStepState, event: AgentEvent): RunStepState {
  switch (event.type) {
    case 'thinking':
      // 工具里的思考帧不换步骤名：模型是在定框架时想的，步骤名留着比换成"思考中"有用。
      return state.insideTool
        ? { ...state, streaming: true }
        : { ...state, label: '思考中', detail: '', streaming: true, tone: 'thinking' };
    case 'tool_start':
      return {
        label: agentToolName(event.name),
        detail: toolArgLine(event.args_summary),
        streaming: false,
        tone: 'tool',
        insideTool: true,
        grown: 0,
      };
    case 'stage': {
      if (MODEL_FACING_STAGES.has(event.stage)) {
        return state.insideTool
          ? state
          : { ...state, label: '思考中', detail: '', streaming: false, tone: 'thinking' };
      }
      const label = STAGE_LABELS[event.stage] ?? (state.insideTool ? state.label : '思考中');
      return { ...state, label, detail: event.detail || event.stage, streaming: false, tone: 'tool' };
    }
    case 'node_grow': {
      // 生长帧比阶段说明具体：结构那一次要写几分钟，数字在动就说明它在写。
      const grown = state.grown + 1;
      return { ...state, grown, detail: `已写出 ${grown} 个节点`, streaming: false };
    }
    case 'tool_end':
      // 工具一结束，循环就回去问模型下一步，这一行跟着回到"思考中"。
      return { label: '思考中', detail: '', streaming: false, tone: 'thinking', insideTool: false, grown: 0 };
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
 */
export function runStepLine(
  step: RunStepState,
  streamTail: string,
  waitedMs: number,
): RunStepLine {
  const waiting = waitedMs >= SILENT_HINT_SECONDS;
  const body = step.streaming && !waiting && streamTail ? streamTail : step.detail;
  const waited = waiting ? `已等 ${waitedMs} 秒` : '';
  return {
    label: step.label,
    text: body && waited ? `${body} · ${waited}` : (body || waited),
    tone: step.tone,
  };
}
