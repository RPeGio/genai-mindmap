import { describe, expect, it } from 'vitest';
import type { AgentEvent } from '../src/api/types';
import { applyRunStep, initialRunStep, runStepLine, toolArgLine } from '../src/mindmap/run-step';
import { SILENT_HINT_SECONDS } from '../src/mindmap/run-status';

/** 一帧事件（带类型标注，省得每个字面量都写成 `as const`）。 */
function ev(event: AgentEvent): AgentEvent {
  return event;
}

function feed(events: AgentEvent[]) {
  return events.reduce(applyRunStep, initialRunStep());
}

const THINKING_TEXT = '先看第一个分支';
const THINKING = ev({ type: 'thinking', seq: 1, text: THINKING_TEXT });
const GENERATE = ev({
  type: 'tool_start', seq: 2, call_id: 'c1', name: 'mindmap_generate',
  args_summary: { topic: '机器学习' },
});

describe('步骤行：把事件折成"此刻在做哪一步"', () => {
  it('运行刚开始是"连接中"', () => {
    expect(runStepLine(initialRunStep(), '', 0)).toEqual({
      label: '连接中', text: '正在连接…', tone: 'thinking',
    });
  });

  it('工具之外的思考帧：步骤名是"思考中"，显示思考尾巴', () => {
    const step = applyRunStep(initialRunStep(), THINKING);

    expect(step.label).toBe('思考中');
    expect(step.streaming).toBe(true);
    expect(runStepLine(step, THINKING_TEXT, 0).text).toBe('先看第一个分支');
  });

  it('工具之内的思考帧不换步骤名：模型是在这一步里想的', () => {
    const step = feed([GENERATE, ev({ type: 'thinking', seq: 3, text: '先看材料的目录' })]);

    expect(step.label).toBe('生成导图');
    expect(step.insideTool).toBe(true);
    expect(runStepLine(step, '先看材料的目录', 0)).toEqual({
      label: '生成导图', text: '先看材料的目录', tone: 'tool',
    });
  });

  it('工具开始：步骤名取人话短名，说明取最能说明这次调用的参数', () => {
    const step = applyRunStep(initialRunStep(), GENERATE);

    expect(step).toMatchObject({ label: '生成导图', detail: '机器学习', insideTool: true, tone: 'tool' });
  });

  it('不认识的工具名原样显示，不硬翻', () => {
    const step = applyRunStep(initialRunStep(), ev({
      type: 'tool_start', seq: 1, call_id: 'c1', name: 'some_new_tool', args_summary: {},
    }));

    expect(step.label).toBe('some_new_tool');
    expect(step.detail).toBe('');
  });

  it('认识的阶段标识换成阶段名，说明用帧里那句话', () => {
    const step = feed([GENERATE, ev({ type: 'stage', seq: 3, stage: 'skeleton', detail: '正在定一级分支…' })]);

    expect(step.label).toBe('定框架');
    expect(step.detail).toBe('正在定一级分支…');
  });

  it('不认识的阶段标识保留步骤名，只换说明；缺说明时用标识本身', () => {
    const step = feed([
      GENERATE,
      ev({ type: 'stage', seq: 3, stage: 'brand_new_stage' }),
    ]);

    expect(step.label).toBe('生成导图');
    expect(step.detail).toBe('brand_new_stage');
  });

  it('说给模型听的阶段帧不显示原文', () => {
    for (const stage of ['准备', 'audit_pending']) {
      const step = feed([ev({ type: 'stage', seq: 1, stage, detail: 'create 意图，9 个工具可用' })]);

      expect(step.label).toBe('思考中');
      expect(step.detail).toBe('');
    }
  });

  it('节点生长帧让数字往上走，每次工具调用重新计数', () => {
    const grow = (seq: number) => ev({
      type: 'node_grow', seq, path: null, label: '机器学习', expandable: true,
    });
    const grown = feed([GENERATE, grow(3), grow(4)]);
    const again = feed([GENERATE, grow(3), grow(4), ev({
      type: 'tool_end', seq: 5, call_id: 'c1', name: 'mindmap_generate', ok: true,
    }), ev({ type: 'tool_start', seq: 6, call_id: 'c2', name: 'node_expand', args_summary: {} })]);

    expect(grown.detail).toBe('已写出 2 个节点');
    expect(again.grown).toBe(0);
  });

  it('工具结束：回到"思考中"，这一行不再算在工具里', () => {
    const step = feed([GENERATE, ev({
      type: 'tool_end', seq: 3, call_id: 'c1', name: 'mindmap_generate', ok: false,
    })]);

    expect(runStepLine(step, '', 0)).toEqual({ label: '思考中', text: '', tone: 'thinking' });
    expect(step.insideTool).toBe(false);
  });

  it('与这一行无关的帧原样返回，不产生新对象', () => {
    const step = feed([GENERATE]);
    const same = applyRunStep(step, ev({ type: 'heartbeat', seq: 3, waited_ms: 100 }));

    expect(same).toBe(step);
  });
});

describe('步骤行：此刻显示什么', () => {
  it('模型还在吐字时显示思考尾巴', () => {
    const step = applyRunStep(initialRunStep(), THINKING);

    expect(runStepLine(step, THINKING_TEXT, SILENT_HINT_SECONDS - 1).text).toBe('先看第一个分支');
  });

  it('静默超过阈值后思考尾巴是旧话：退回这一步的说明，并带上已等秒数', () => {
    const step = feed([GENERATE, ev({ type: 'stage', seq: 3, stage: 'detail', detail: '正在给 33 个节点写说明…' })]);
    const streaming = applyRunStep(step, ev({ type: 'thinking', seq: 4, text: '这一段讲的是流程' }));

    const line = runStepLine(streaming, '这一段讲的是流程', SILENT_HINT_SECONDS + 2);
    expect(line.text).toBe('正在给 33 个节点写说明… · 已等 12 秒');
  });

  it('没有别的文字时只显示已等秒数', () => {
    const step = applyRunStep(initialRunStep(), THINKING);

    expect(runStepLine(step, THINKING_TEXT, 15).text).toBe('已等 15 秒');
  });

  it('还没静默够时不显示秒数', () => {
    const step = feed([GENERATE, ev({ type: 'stage', seq: 3, stage: 'skeleton', detail: '正在定一级分支…' })]);

    expect(runStepLine(step, '', SILENT_HINT_SECONDS - 1).text).toBe('正在定一级分支…');
  });
});

describe('工具参数压成一句', () => {
  it('优先取检索词、主题这类键', () => {
    expect(toolArgLine({ branches: 5, query: '机器学习 监督学习' })).toBe('机器学习 监督学习');
    expect(toolArgLine({ max_depth: 3, topic: '报销为什么慢' })).toBe('报销为什么慢');
  });

  it('过长的参数截到 40 字', () => {
    const line = toolArgLine({ topic: '甲'.repeat(60) });

    expect(line).toBe(`${'甲'.repeat(40)}…`);
  });

  it('数组用斜线连起来；没有可显示的值时为空', () => {
    expect(toolArgLine({ path: ['机器学习', '监督学习'] })).toBe('机器学习 / 监督学习');
    expect(toolArgLine({ depth: 2, flags: [true, null] })).toBe('');
    expect(toolArgLine(undefined)).toBe('');
  });
});
