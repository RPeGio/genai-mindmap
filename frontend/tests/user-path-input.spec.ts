import { flushPromises } from '@vue/test-utils';
import type { VueWrapper } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ActionPoint } from './helpers/user-path';
import { textSource } from '../src/sources/input';
import { useMindMapStore } from '../src/stores/mindmap';
import { useSourcesStore } from '../src/stores/sources';
import {
  SAVED_MAP,
  catalogGaps,
  cleanupPages,
  entryOf,
  mountPage,
  pendingStream,
  point,
  resetTouched,
  stubApi,
  tap,
} from './helpers/user-path';

/** 画布换成占位：这一批动作全在对话框与抽屉里，画布里的那些归另一份。 */
vi.mock('../src/canvas/MindMapCanvas.vue', () => ({
  default: { name: 'MindMapCanvasStub', template: '<div data-test="canvas" />' },
}));

/**
 * 第一批动作清单：**材料 / 生成 / 导图**。
 *
 * 这张表是从用户手册的角度抄下来的，不是从组件树抄的。差别在于：组件树里每个
 * `@click` 都在，而用户手册写的是"你能做什么"。四个实测出来的缺陷（删导图 405、
 * 移除/删除并排、拖动预算、手动节点无标记）当时都处在同一种状态里——**代码在、
 * 用例绿、用户走不到**。这张表就是为了让"走不到"有红灯形态。
 *
 * 每条用例只断言两件事：入口在（而且此刻可见）、点了之后发生了什么。文案与错误分支
 * 归既有 spec，这里不重复。
 */
const ACTIONS: ActionPoint[] = [
  // 材料：面板已经删除，于是每个动作各有一个入口。
  { name: '添加材料', where: '底部对话框（回形针）', locator: { selector: '[data-test="attach"]' } },
  { name: '选择文件', where: '底部对话框（回形针弹出的文件框）', locator: { selector: '[data-test="attach-input"]' } },
  { name: '录音', where: '底部对话框（麦克风）', locator: { selector: '[data-test="voice-toggle"]' } },
  // 粘贴是**手势**：界面上没有一个可点的入口，长正文由输入框的 paste 事件接住。
  { name: '粘贴正文', where: '底部对话框（输入框）', locator: { selector: '#intent' }, coveredBy: '../chat-dock.spec.ts' },
  { name: '移除材料', where: '底部对话框（材料缩略图上的 ✕）', locator: { labelPrefix: '移除 ' } },

  // 生成
  { name: '输入主题', where: '底部对话框', locator: { selector: '#intent' } },
  // 「拆解方式与图型」收成胶囊 + 浮层之后，多了一个"先点开"的动作。它必须单独
  // 列在这里：不列的话，下面两条 `#thinking-model` / `#diagram-type` 在收起状态下
  // 被判成"入口被改没了"，而真正被改的是**它们前面多了一步**。
  { name: '展开拆解方式与图型', where: '底部对话框（按钮行）', locator: { selector: '[data-test="composer-options"]' } },
  { name: '选拆解方式', where: '底部对话框（拆解方式与图型）', locator: { selector: '#thinking-model' } },
  { name: '选图型', where: '底部对话框（拆解方式与图型）', locator: { selector: '#diagram-type' } },
  { name: '发送', where: '底部对话框', locator: { labelPrefix: '生成导图' } },
  { name: '取消', where: '底部对话框（生成中那一次提交按钮）', locator: { selector: '[data-test="run-status-cancel"]' } },
  { name: '深度思考', where: '底部对话框', locator: { selector: '[data-test="deep-thinking"]' } },
  { name: '智能搜索', where: '底部对话框', locator: { selector: '[data-test="external-search"]' } },

  // 导图与知识库
  { name: '打开历史与更多操作', where: '顶栏', locator: { selector: '[data-test="history-toggle"]' } },
  { name: '保存', where: '顶栏（也在历史抽屉里）', locator: { text: '保存' } },
  { name: '新建', where: '历史抽屉', locator: { text: '新建' } },
  { name: '打开', where: '历史抽屉（历史导图列表）', locator: { selector: '[title^="打开「"]' } },
  { name: '打开列表弹窗', where: '历史抽屉', locator: { selector: '[data-test="history-open-list"]' } },
  { name: '删除导图', where: '历史抽屉', locator: { selector: '[data-test="drawer-map-delete"]' } },
  { name: '删除导图（列表弹窗）', where: '已保存的导图弹窗', locator: { selector: '[data-test="map-delete"]' } },
  // 「清空来源」与「彻底删除（从知识库永久删）」随着材料面板一起下线，删除能力收口到
  // 知识库抽屉：那里本来就有一份材料一个「删除材料」。这条就是那个出口。
  { name: '彻底删除材料', where: '知识库抽屉（材料列表）', locator: { selector: '[data-test="library-source-delete"]' } },
];

const act = (name: string) => point(ACTIONS, name);

/**
 * 一次清空就够：`touched` 记的是"这份文件里有没有用例碰过这条动作"，而最后那条
 * meta 用例要与整份文件的执行结果比。放进 `beforeEach` 会把前面所有用例的登记一起
 * 抹掉——那样 meta 永远在第一句就红。
 */
resetTouched();

afterEach(() => {
  cleanupPages();
});

/**
 * 展开材料面板。
 *
 * 材料面板已经**删除**（用户 2026-12-02 明确要求：上传走回形针、录音走麦克风、
 * 移除走 chip 上的 ✕，不要再有一个把这三件事各做一遍的下拉）。所以这里不再有
 * "先展开"这一步——每个动作的入口各自常驻。
 */

async function openDrawer(wrapper: VueWrapper): Promise<void> {
  await tap(wrapper, act('打开历史与更多操作'));
}

/** 一份"已经进过知识库"的材料：`source.id` 与行 key 不同就是入库过。 */
function libraryItem() {
  return {
    key: 'row-1',
    id: 'row-1',
    label: '讲义.pdf',
    kind: 'document' as const,
    state: 'ready' as const,
    source: { ...textSource('讲义的正文'), id: 'lib-1' },
    error: '',
    seconds: 0,
  };
}

/** 等一轮 microtask + 一次 setTimeout(0)：请求链上的 promise 才真的走完。 */
const settle = () => new Promise(resolve => setTimeout(resolve, 0));

describe('用户路径 · 材料', () => {
  it('添加材料：回形针只做一件事——弹出文件框，不再顺带展开任何面板', async () => {
    const { wrapper } = await mountPage();
    const input = entryOf(wrapper, act('选择文件'));

    // 回形针的下游必须**常驻 DOM**：它一旦跟着某个 `v-if` 分支走，那个分支不成立时
    // 点回形针就什么都不会发生（材料面板删掉之后踩过这个坑）。
    expect(input.attributes('type')).toBe('file');
    // jsdom 不实现文件框的弹窗，所以直接盯 `click()` 有没有被调用。
    const fileElement = input.element as HTMLInputElement;
    let opened = 0;
    const click = fileElement.click.bind(fileElement);
    fileElement.click = () => { opened += 1; };

    await tap(wrapper, act('添加材料'));

    expect(opened, '点回形针没有把文件框弹出来').toBe(1);
    fileElement.click = click;
  });

  it('选择文件：文件框接受文档与图片', async () => {
    const { wrapper } = await mountPage();

    const accept = entryOf(wrapper, act('选择文件')).attributes('accept') ?? '';
    // 两类都要在 accept 里：它们走同一条上传端点，缺一类用户在选择框里就选不到。
    // 这份白名单是**扩展名**而不是 MIME，所以按后缀断言。
    expect(accept).toMatch(/\.pdf|\.docx?/i);
    expect(accept).toMatch(/\.png|\.jpe?g/i);
  });

  it('录音：麦克风就在按钮行里，点了切进「按住说话」', async () => {
    const { wrapper } = await mountPage();

    const mic = entryOf(wrapper, act('录音'));
    expect(mic.element.tagName).toBe('BUTTON');

    await tap(wrapper, act('录音'));

    // 语音态把输入框换成「按住说话」——录音不再是"面板里多出来的一项"。
    expect(wrapper.text()).toContain('按住说话');
  });

  it('移除材料：chip 上的 ✕ 只把这一行从本轮拿掉，不发删除请求', async () => {
    const { wrapper, api } = await mountPage();
    const sources = useSourcesStore();
    sources.items.push(libraryItem());
    await flushPromises();
    const before = api.calls.length;

    await tap(wrapper, act('移除材料'));

    expect(sources.items).toHaveLength(0);
    // 材料还在知识库里——「移除」发删除请求就等于把两个动作干成了一件事。
    expect(api.calls.filter(call => call.method === 'DELETE')).toHaveLength(0);
    expect(api.calls.length).toBe(before);
  });

  it('彻底删除材料：收口在知识库抽屉里，点一下发出 DELETE', async () => {
    const { wrapper, api } = await mountPage();
    await openDrawer(wrapper);

    // 材料面板删掉之后，删除已入库材料只剩这一个出口：知识库抽屉里一份材料一颗
    // 「删除材料」。它必须在，否则"传错了材料"就没有回头路了。
    const library = wrapper.findAll('button').find(item => item.text().trim() === '知识库');
    expect(library, '历史抽屉里没有「知识库」入口').toBeTruthy();
    await library!.trigger('click');
    await flushPromises();

    await tap(wrapper, act('彻底删除材料'));
    await settle();

    expect(api.calls.some(call => call.method === 'DELETE'
      && call.url.includes('/knowledge/library/lib-1'))).toBe(true);
  });
});

describe('用户路径 · 生成', () => {
  it('材料面板已经删掉：没有「材料（可选）」那块下拉', async () => {
    const { wrapper } = await mountPage();
    // 上传 / 录音 / 移除各自有常驻入口（回形针、麦克风、chip 的 ✕），
    // 于是那个把三件事各做一遍的下拉没有存在理由。
    expect(wrapper.find('[data-test="material-panel"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="manage-materials"]').exists()).toBe(false);
  });

  it('输入主题 → 发送：发出 POST /agent/runs/stream，请求体带主题', async () => {
    const { wrapper, api } = await mountPage();
    await entryOf(wrapper, act('输入主题')).setValue('机器学习入门');

    await tap(wrapper, act('发送'));

    const sent = api.calls.find(call => call.url.includes('/agent/runs/stream'));
    expect(sent, '写了主题点发送，却没有发出生成请求').toBeTruthy();
    expect(sent?.method).toBe('POST');
    expect(String(sent?.body)).toContain('机器学习入门');
  });

  it('选拆解方式 / 选图型：两个下拉都在，选了之后请求体带上', async () => {
    const { wrapper, api } = await mountPage();

    // 这两个下拉现在收在「拆解方式与图型」那颗胶囊弹出的浮层里：先点开，它们才
    // 从 `display: none` 里出来。这也是用户真要改它们时走的那一步。
    await tap(wrapper, act('展开拆解方式与图型'));

    const thinking = entryOf(wrapper, act('选拆解方式'));
    const diagram = entryOf(wrapper, act('选图型'));
    expect(thinking.element.tagName).toBe('SELECT');
    expect(diagram.element.tagName).toBe('SELECT');

    // 下拉里必须有真选项，否则"能选"只是有个空壳。
    expect(thinking.findAll('option').length).toBeGreaterThan(1);
    expect(diagram.findAll('option').length).toBeGreaterThan(1);

    await thinking.setValue(thinking.findAll('option')[1].attributes('value') ?? '');
    await diagram.setValue(diagram.findAll('option')[1].attributes('value') ?? '');
    await entryOf(wrapper, act('输入主题')).setValue('机器学习入门');
    await tap(wrapper, act('发送'));

    const body = String(api.calls.find(call => call.url.includes('/agent/runs/stream'))?.body);
    expect(body).toContain('thinking_model');
    expect(body).toContain('diagram_type');
  });

  it('取消：生成中那一行状态里有取消，点了之后这一轮被中止', async () => {
    const api = stubApi(call => (call.url.includes('/agent/runs/stream') ? pendingStream() : undefined));
    const { wrapper } = await mountPage({ api });
    const store = useMindMapStore();
    await entryOf(wrapper, act('输入主题')).setValue('机器学习入门');
    await tap(wrapper, act('发送'));
    expect(store.agentRunning).toBe(true);

    await tap(wrapper, act('取消'));

    expect(store.agentRunning).toBe(false);
  });

  it('深度思考 / 智能搜索：两个开关都在，深度思考点了会带上推理模型', async () => {
    const { wrapper, api } = await mountPage();
    expect(entryOf(wrapper, act('深度思考')).element.tagName).toBe('BUTTON');
    expect(entryOf(wrapper, act('智能搜索')).element.tagName).toBe('INPUT');

    await tap(wrapper, act('深度思考'));
    expect(wrapper.get('[data-test="deep-thinking"]').attributes('aria-pressed')).toBe('true');

    await entryOf(wrapper, act('输入主题')).setValue('机器学习入门');
    await tap(wrapper, act('发送'));
    expect(String(api.calls.find(call => call.url.includes('/agent/runs/stream'))?.body)).toContain('deep');
  });
});

describe('用户路径 · 导图', () => {
  it('保存：画布上有图时点保存，发出 POST /mindmaps', async () => {
    const { wrapper, api } = await mountPage();
    const store = useMindMapStore();
    store.preview(SAVED_MAP.content, 'right');
    await openDrawer(wrapper);

    await tap(wrapper, act('保存'));

    const sent = api.calls.find(call => call.url.endsWith('/api/mindmaps') && call.method === 'POST');
    expect(sent, '画布上有图、点了保存，却没有发出创建请求').toBeTruthy();
  });

  it('打开：抽屉里的历史列表点一条，发出 GET /mindmaps/{id}', async () => {
    const { wrapper, api } = await mountPage();
    await openDrawer(wrapper);

    await tap(wrapper, act('打开'));

    expect(api.calls.some(call => call.method === 'GET'
      && call.url.includes(`/mindmaps/${SAVED_MAP.id}`))).toBe(true);
  });

  it('新建：画布清空', async () => {
    const { wrapper } = await mountPage();
    const store = useMindMapStore();
    store.preview(SAVED_MAP.content, 'right');
    await openDrawer(wrapper);

    await tap(wrapper, act('新建'));

    expect(store.content).toBeNull();
  });

  it('删除导图：抽屉里点删除 → 二次确认 → 发出 DELETE /mindmaps/{id}', async () => {
    const { wrapper, api } = await mountPage();
    await openDrawer(wrapper);

    await tap(wrapper, act('删除导图'));
    // 第一下只是进入确认态：不可恢复的动作**不能**在这一下就发请求。
    expect(api.calls.filter(call => call.method === 'DELETE')).toHaveLength(0);
    expect(wrapper.find('[data-test="drawer-map-delete-hint"]').exists()).toBe(true);

    const confirm = wrapper.find('[data-test="drawer-map-delete-confirm"]');
    expect(confirm.exists(), '删导图的确认按钮不存在：第一次点进去没有出口').toBe(true);
    await confirm.trigger('click');
    await settle();

    expect(api.calls.some(call => call.method === 'DELETE'
      && call.url.endsWith(`/mindmaps/${SAVED_MAP.id}`))).toBe(true);
  });

  it('删除导图（列表弹窗）：打开… → 弹窗里删除 → 确认 → 发出 DELETE', async () => {
    const { wrapper, api } = await mountPage();
    await openDrawer(wrapper);

    await tap(wrapper, act('打开列表弹窗'));
    await tap(wrapper, act('删除导图（列表弹窗）'));
    expect(api.calls.filter(call => call.method === 'DELETE')).toHaveLength(0);

    const confirm = wrapper.find('[data-test="map-delete-confirm"]');
    expect(confirm.exists()).toBe(true);
    await confirm.trigger('click');
    await settle();

    expect(api.calls.some(call => call.method === 'DELETE'
      && call.url.endsWith(`/mindmaps/${SAVED_MAP.id}`))).toBe(true);
  });
});

describe('清单本身', () => {
  it('每条动作都被某条用例走到过（防止清单与用例各走各的）', () => {
    expect(catalogGaps(ACTIONS)).toEqual([]);
  });
});
