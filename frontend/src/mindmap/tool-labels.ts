/**
 * agent 工具名 → 用户读得懂的说法。
 *
 * 映射只此一份：面板（要带耗时）、状态行（不带）与步骤行（取短名）都从这里取。
 * 三处各写一份的话，同一件事迟早出现几种措辞，用户在几个位置读到不同的词。
 */
const AGENT_TOOL_LABELS: Record<string, { running: string; done: string; name: string }> = {
  // `name` 是这个动作的短名（"生成导图"），只在没有进度可言的那一行用——
  // 工具失败时那行写的是「生成导图 未成功」，不能把 `mindmap_generate` 摆给用户。
  mindmap_generate: { running: '正在定框架', done: '已定好框架', name: '生成导图' },
  mindmap_generate_deep: { running: '正在分部生成', done: '已分部生成', name: '生成导图' },
  node_expand: { running: '正在展开分支', done: '已展开分支', name: '展开节点' },
  rag_query: { running: '正在查资料', done: '已查好资料', name: '查资料' },
  mindmap_edit: { running: '正在改结构', done: '已改好结构', name: '修改导图' },
  mindmap_fill_details: { running: '正在补写说明', done: '已补写说明', name: '补写说明' },
  audit_tree: { running: '正在检查结构', done: '已检查结构', name: '检查结构' },
  // 四个细粒度工具。`edit` 意图下模型可能连调几次（一次改一处），所以文案要能
  // 让人看出"它在逐个改"，而不是以为同一件事被重复执行了。
  add_node: { running: '正在加节点', done: '已加节点', name: '加节点' },
  update_node: { running: '正在改节点', done: '已改节点', name: '改节点' },
  remove_node: { running: '正在删节点', done: '已删节点', name: '删节点' },
  move_node: { running: '正在移动节点', done: '已移动节点', name: '移动节点' },
  // 两条边工具。文案要让人看出"它在连线"，而不是"它在改结构"——连线不改层级，
  // 用户盯着画布时看到的是"多了一个箭头"，不是"某个节点换了位置"。
  add_edge: { running: '正在连关系', done: '已连关系', name: '加连线' },
  remove_edge: { running: '正在删关系', done: '已删关系', name: '删连线' },
};

/**
 * 工具进度的人话文案。
 *
 * 未知工具名原样返回，不硬翻：模型新接一个工具时，界面出现英文也比出现一个
 * 编出来的中文词强——至少排查时能直接对上后端日志。
 */
export function agentToolLabel(name: string, phase: 'running' | 'done'): string {
  const pair = AGENT_TOOL_LABELS[name];
  if (!pair) return name;
  return phase === 'running' ? pair.running : pair.done;
}

/**
 * 工具的动作短名（"生成导图"），给「…未成功」这类没有进度可言的行用。
 *
 * 与 `agentToolLabel` 同一张表：失败时也不该让 `mindmap_generate` 这种函数名
 * 出现在用户面前。未知工具名仍原样返回，理由同上——不硬编一个中文词。
 */
export function agentToolName(name: string): string {
  return AGENT_TOOL_LABELS[name]?.name ?? name;
}
