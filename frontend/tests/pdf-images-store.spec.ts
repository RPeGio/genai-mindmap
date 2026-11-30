/**
 * 带图 PDF 的**前端那一半**：把解析出来的嵌图落成独立的材料行。
 *
 * 后端把一份带图 PDF 拆成「文档 + N 张图」（每张图是一份 `kind=image` 的 `Source`），
 * 而配图链只认 `kind=image` 的来源。所以这个 store 必须把 `attachments` **也放进
 * `readySources`**——少放一张，模型给某个节点配了它，契约就会把整棵树判成
 * "引用不在本次输入里"（`invalid_tree`），而界面上只会显示"生成失败"。
 *
 * 这里钉三条：
 *   1. 附件真的进了待发送的材料清单，且 `kind` 是 `image`；
 *   2. 超上限的那些不加进来（不能让 `sourceInputError` 把生成按钮锁死），但要明说；
 *   3. 主材料解析失败时不冒出一堆图片行（失败路径不该产出半份材料）。
 */
import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const uploadDocument = vi.fn();
vi.mock('../src/api/client', () => ({
  uploadDocument: (...args: unknown[]) => uploadDocument(...args),
  ApiError: class ApiError extends Error {},
  deleteLibrarySource: vi.fn(),
  fetchUrlSource: vi.fn(),
}));

const { useSourcesStore } = await import('../src/stores/sources');
const { MAX_SOURCES } = await import('../src/sources/input');

function imageSource(id: string, filename: string) {
  return {
    id,
    kind: 'image' as const,
    filename,
    text: '一张流程图：提交、审批、打款三步。',
    media_ref: `${'a'.repeat(60)}${id.slice(-2)}.png`,
    status: 'parsed' as const,
  };
}

function documentSource(id: string) {
  return {
    id,
    kind: 'document' as const,
    filename: '报销流程说明.pdf',
    text: '报销流程说明正文。',
    status: 'parsed' as const,
  };
}

/** 往 store 里塞一个"待解析"的行，`files` 里那份 File 只是占位。 */
function queueFile(store: ReturnType<typeof useSourcesStore>, name: string) {
  const file = new File(['x'], name, { type: 'application/pdf' });
  return store.addFiles([file]);
}

beforeEach(() => {
  setActivePinia(createPinia());
  uploadDocument.mockReset();
});

describe('带图 PDF 的嵌图', () => {
  it('附件会作为独立材料进入待发送清单', async () => {
    uploadDocument.mockResolvedValue({
      source: documentSource('doc-1'),
      attachments: [imageSource('img-1', '报销流程说明·第1页图1')],
    });
    const store = useSourcesStore();
    await queueFile(store, '报销流程说明.pdf');

    const kinds = store.readySources.map(source => source.kind);
    expect(kinds).toEqual(['document', 'image']);
    expect(store.readySources[1].id).toBe('img-1');
    // 行身份与材料 id 一致：`remap` 之后才会分开，这里还没入库。
    expect(store.items).toHaveLength(2);
    expect(store.items[1].label).toBe('报销流程说明·第1页图1');
    // 附件行是 ready，不是 queued/parsing——否则 `parsing` 永远为真、生成按钮一直灰。
    expect(store.parsing).toBe(false);
    expect(store.problem).toBe('');
  });

  it('超上限的附件不加进来，但要明说', async () => {
    const attachments = Array.from({ length: MAX_SOURCES }, (_, index) =>
      imageSource(`img-${index}`, `文档·第1页图${index + 1}`));
    uploadDocument.mockResolvedValue({
      source: documentSource('doc-1'),
      attachments,
    });
    const store = useSourcesStore();
    await queueFile(store, '大图册.pdf');

    // 1 份主材料 + 49 张图 = 上限
    expect(store.items).toHaveLength(MAX_SOURCES);
    // 丢掉的那几张必须说出来：静默丢图的表现是"配图少了"，用户只会去怪模型。
    expect(store.error).toContain('没加进来源');
    // 而且不能把生成按钮锁死——材料数没超上限。
    expect(store.problem).toBe('');
  });

  it('主材料解析失败时不产出图片行', async () => {
    uploadDocument.mockResolvedValue({
      source: { ...documentSource('doc-1'), status: 'failed', text: '' },
      attachments: [imageSource('img-1', '文档·第1页图1')],
    });
    const store = useSourcesStore();
    await queueFile(store, '坏文件.pdf');

    expect(store.items).toHaveLength(1);
    expect(store.items[0].state).toBe('failed');
  });
});
