# 后端用户可见文案审计清单

> 范围：`backend/app` 全量。
> 目的：把「说明书式」文案逐条列出，供产品负责人按复选框逐条过。
>
> **勾选状态**：`[x]` = 代码里已经能按「建议」那一列找到（静态核对，`2026-12-04`）；
> `[ ]` = 还没改。核对只做文本匹配，所以「删掉某半句」这类非替换式建议一律留空，
> 留给人工判断——**不要把它们当成没做**。

## 一、判定口径

### 怎么判断「会展示给用户」

只有落进下面三条渠道的字符串才会到用户眼前：

| 渠道 | 代码位置 | 前端表现 |
| --- | --- | --- |
| **① `GenerationError` / `AppError` 的 message** | `backend/app/core/errors.py`；`agent/router.py` 把 `str(exc)` 塞进 `ErrorEvent.message` | 生成失败弹窗 / 顶部红条 |
| **② `Diagnostic.message`** | `backend/app/contracts/diagnostic.py` | 右侧「检查与建议」面板逐条列出，`frontend/src/mindmap/diagnostics.ts` 原样渲染 |
| **③ `ProbeResult.message`** | `backend/app/settings/probe.py` | 设置面板「测试连接」的结果行 |

补充渠道（同属用户可见，量小）：SSE `StageEvent.detail`、`DoneEvent.text`、`ToolEndEvent.result_summary["message"]`、`MergeReport.note` / `MergeConflict.detail`、`RepairSkip.reason`、`job["stage"]`、落库的 `run_aborted` 记录。

**不算**用户可见、本清单不收：`logger.info/warning/error`、docstring、注释、测试断言、内部异常转译用的常量名、`repr`。同一错误既有 `code` 又有 `message` 时只列 `message`。

### 坏味道六类

| 类别 | 判据 |
| --- | --- |
| `说明机制` | 讲系统怎么运作、为什么这样设计 |
| `教操作` | 教用户点哪里、填什么、装什么 |
| `leak内部` | 暴露环境变量名、契约字段名、节点 uuid、异常类名、仓库脚本路径 |
| `过长` | 中文超过约 30 字，一句里塞了三件事 |
| `免责` | 「这不代表…」「大概率是通的」这类撇清 |
| `运维口吻` | 给运维看的（改配置、重启服务、跑脚本），放在用户弹窗里 |

## 二、统计

| 项目 | 数量 |
| --- | --- |
| 总条数 | **178** |
| 涉及文件数 | **31** |

按类别（一条多义时归主类）：

| 类别 | 条数 | 占比 |
| --- | --- | --- |
| `说明机制` | 62 | 35% |
| `leak内部` | 48 | 27% |
| `过长` | 31 | 17% |
| `教操作` | 21 | 12% |
| `运维口吻` | 12 | 7% |
| `免责` | 4 | 2% |

按曝光度（建议就按这个顺序改）：

| 顺序 | 分组 | 条数 | 为什么先改它 |
| --- | --- | --- | --- |
| ① | 生成失败的报错 | 35 | 每次生成失败都必经 |
| ② | 生成过程中的诊断 | 64 | 面板逐条列，最像说明书 |
| ③ | 配置错误 | 19 | 设置面板红字，新用户第一屏就撞上 |
| ④ | 上传失败 | 26 | 一次上传挂一串警告 |
| ⑤ | 结构体检／建议 | 19 | 点「检查与建议」才见 |
| ⑥ | 其他 | 15 | 低频，但每次都长 |

---

## ① 生成失败的报错（35 条）

### `backend/app/generation/service.py`

- [x] `backend/app/generation/service.py` :1022 · [教操作] 「请在后端环境变量中配置模型地址、密钥和模型名称，或在页面右上角的「模型设置」里填写」 → **改成「模型配置不正确」**
- [x] `backend/app/generation/service.py` :688 · [过长] 「材料约 {chars} 字，估算 {tokens} token，超过模型上下文上限 {limit}。请精简后重试，或分成多次生成。」 → **改成「材料太长，超出模型上限」**　〔已是新文案〕
- [x] `backend/app/generation/service.py` :1360 · [运维口吻] 「模型服务返回 HTTP {code}，请检查服务配置」 → **改成「模型服务暂时不可用」**
- [x] `backend/app/generation/service.py` :1364 · [过长] 「模型返回内容不是符合约定的导图 JSON，请重试」 → **改成「模型返回格式不对，请重试」**
- [x] `backend/app/generation/service.py` :1591 · [运维口吻] 「{failure}，请检查服务配置」 → **去掉「请检查服务配置」**　〔已改〕
- [x] `backend/app/generation/service.py` :1593 · [说明机制] 「这个模型地址上没有可用的免费模型」 → **改成「当前没有可用的免费模型」**　〔目标已不存在〕
- [x] `backend/app/generation/service.py` :987 · [过长] 「模型输出撞上长度上限被截断，结果不完整，请重试」 → **改成「输出被截断，请重试」**
- [x] `backend/app/generation/service.py` :1709 · [说明机制] 「模型只给了 {count} 条一级分支，少于要求的 3 条；请换一种说法，或补充更多材料后重试」 → **改成「分支太少，换个说法再试」**（别报内部下限 3）
- [x] `backend/app/generation/service.py` :1851 · [leak内部] 「已移除引用：来源 {source_id} 不在本次输入中」 → **改成「有引用指向了不存在的来源」**
- [x] `backend/app/generation/service.py` :1876 · [leak内部] 「{n} 个节点的标题超过 {N} 字，已截短；画布上只显示标题，长内容应该在 detail 里」 → **改成「{n} 个标题太长，已截短」**
- [x] `backend/app/generation/service.py` :1884 · [说明机制] 「{n} 个节点配了材料里的图（引用 + alt），导出时会变成图片链接；图本身留在材料里，没有复制」 → **改成「{n} 个节点配了图」**
- [x] `backend/app/generation/service.py` :1892 · [leak内部] 「{n} 处配图已丢弃（…）；只接受本次材料中图片来源的 id 或 http(s) 地址」 → **改成「{n} 处配图无效，已忽略」**

### `backend/app/agent/provider.py`

- [x] `backend/app/agent/provider.py` :202 · [说明机制] 「这个模型地址上没有可用的免费模型」 → **改成「当前没有可用的免费模型」**　〔目标已不存在〕
- [x] `backend/app/agent/provider.py` :266 · [运维口吻] 「模型服务返回 HTTP {code}」 → **改成「模型服务暂时不可用」**
- [x] `backend/app/agent/provider.py` :385 · [过长] 「模型输出被长度上限截断，本轮不执行任何工具调用」 → **改成「输出被截断」**
- [x] `backend/app/agent/provider.py` :500 · [过长] 同上（第二处，文案完全相同） → **同上**
- [x] `backend/app/agent/provider.py` :487 · [leak内部] 「模型返回的不是合法的 Chat Completions 响应」 → **改成「模型返回格式不对」**

### `backend/app/agent/router.py`

- [x] `backend/app/agent/router.py` :405 · [教操作] 「今天的免费生成次数用完了。明天会恢复；也可以到右上角的「模型设置」里填自己的密钥，填了就不再受这个限制。」 → **删掉「右上角」那半句**　〔已是新文案〕
- [x] `backend/app/agent/router.py` :446 · [说明机制] 「这次生成（同一个 run_id）已经在跑了，重复提交不会再开一次。等它结束，或到页面上读取它的结果。」 → **改成「请等待这次生成结束」**（别报 run_id）
- [x] `backend/app/agent/router.py` :429 · [说明机制] 「这次生成已经不在等待里了。换一个新的运行重新生成一次即可。」 → **改成「这次生成已结束，请重新开始」**
- [x] `backend/app/agent/router.py` :95 · [leak内部] `{"code":"invalid_request","message":"新建导图时不应带 snapshot"}` → **改成「新建时不需要当前快照」**
- [x] `backend/app/agent/router.py` :100 · [leak内部] `{"code":"invalid_request","message":"{intent} 必须带上当前导图快照"}` → **改成「修改导图需要先打开一张图」**
- [x] `backend/app/agent/router.py` :105 · [leak内部] `{"code":"invalid_request","message":"展开节点时必须且只能选中一个节点"}` → **改成「请先选中一个节点」**
- [x] `backend/app/agent/router.py` :371 · [尚可] 「AI 代理功能当前已关闭」 → **保留**　〔保留〕（清单标尚可，状态陈述清楚）
- [x] `backend/app/agent/router.py` :604 · [尚可] 「没有这次运行的记录」 → **保留**　〔保留〕（清单标尚可，事实陈述）
- [x] `backend/app/agent/router.py` :627 · [尚可] 「没有这次运行的记录」（重复出现） → **保留**　〔保留〕（清单标尚可，与上一条同一句文案，事实陈述）

### `backend/app/agent/service.py`

- [x] `backend/app/agent/service.py` :543 · [说明机制] 「连续 {n} 次工具调用没有改动导图（本次已调用 {m} 次），模型可能在原地打转；到 {N} 次会停止这次运行。」 → **改成「模型好像卡住了，请重试」**
- [x] `backend/app/agent/service.py` :585 · [说明机制] 「连续 {n} 次工具调用没有改动导图，模型在原地打转，已停止。」 → **改成「模型卡住了，已停止」**
- [x] `backend/app/agent/service.py` :700 · [运维口吻] 「…（已执行 {n} 次工具调用，树上是 {m} 个节点）。这之前的改动都已进树里，之后的没有执行——把目标拆小一点再跑一次，或者调大 max_seconds。」 → **删掉「调大 max_seconds」**　〔已是新文案〕
- [x] `backend/app/agent/service.py` :1356 · [leak内部] `StageEvent.detail` = 「{intent} 意图，{n} 个工具可用」 → **改成「正在准备…」**
- [x] `backend/app/agent/service.py` :1482 · [leak内部] `StageEvent.detail` = 发给模型的提示词「你刚才的体检显示还有 N 条一级分支没有任何子节点。请继续用 node_expand 展开它们…」 → **这条提示词不该显示给用户**　〔已是新文案〕
- [x] `backend/app/agent/service.py` :1508 · [leak内部] `DoneEvent.text = _clip(said)` 把模型原话当结果摘要上屏 → **见下方「值得单独说」第 1 条**　〔已是新文案〕
- [x] `backend/app/agent/service.py` :1521 · [leak内部] 「模型以 {finish_reason or '未知原因'} 结束，且没有调用任何工具」 → **英文枚举 length/content_filter 会直接露出来**　〔已是新文案〕
- [x] `backend/app/agent/service.py` :1681 · [说明机制] 「工具执行已失败 {n} 次，最多允许重试 {m} 次，继续重试没有意义，已停止。」 → **改成「多次执行失败，已停止」**
- [x] `backend/app/agent/service.py` :659 · [leak内部] `_result_summary` 失败时把 `result.content`（含 `_reason_text` 的 `类型名: 原文`）当 `ToolEndEvent` 的 message → **只留一句人话**

### `backend/app/agent/runs.py`

- [x] `backend/app/agent/runs.py` :112 · [说明机制] 「上一轮生成没有跑完就断了（进程或连接中断），留下的是它当时已经生成的结构。」 → **改成「上一轮没跑完，已保留已生成的部分」**

---

## ② 生成过程中的诊断（`agent/tools.py`，64 条）

### 截断与额度

- [x] `backend/app/agent/tools.py` :1576 · [说明机制] 「模型输出撞上长度上限被截断，已从被切断的 JSON 里回收 {recovered} 个完整节点；这一批的后续内容缺失，整棵树可能比预期浅一层」 → **改成「输出被截断，尾部缺失」**
- [x] `backend/app/agent/tools.py` :6042 · [说明机制] 「模型调用额度已用完，{n} 个节点的说明没有补写；结构与引用都已完成，只是说明会偏短」 → **改成「额度用完，部分说明没写」**
- [x] `backend/app/agent/tools.py` :13718 · [说明机制] 「整树节点预算（契约上限 {n}）在第 {d} 层用尽，{m} 个节点没有继续往下展开」 → **改成「{m} 个节点没有继续展开」**
- [x] `backend/app/agent/tools.py` :13726 · [说明机制] 「因模型调用额度不足，第 {d} 层有 {m} 个节点没有展开，已留空」 → **改成「额度不够，第 {d} 层有 {m} 个节点留空」**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :13745 · [说明机制] 「第 {d} 层一个节点都没有：{n} 个父节点的展开没有返回可用的子节点」 → **改成「第 {d} 层没有展开出内容」**
- [x] `backend/app/agent/tools.py` :10746 · [尚可] 「本次运行的模型调用额度已用完，出不了骨架，无法生成导图。」 → **保留**　〔保留〕（清单标尚可，说明失败原因）

### 环境变量名 / 开关名泄漏

- [x] `backend/app/agent/tools.py` :5982 · [leak内部] 「这次按材料规模要求每段说明写 {min}–{max} 字（材料 {n} 字 / {m} 个待写节点 = 每节点 {x} 字支撑，目标压缩比 {kappa}；开关 `MINDMAP_DETAIL_SCALE`）；不设该开关时恒为 …」 → **删掉开关名与 kappa**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :5998 · [leak内部] 「这次每段说明不设句数下限，只要求 {min}–{max} 字（开关 `MINDMAP_DETAIL_SENTENCES`）；不设该开关时会要求至少 {n} 句完整的话」 → **删掉开关名**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :7232 · [leak内部] 「…而重排这次没有生效（`MINDMAP_RERANK` 关着，或 reranker 调用失败）。没有这道门时实测一半以上的命中是跑题块（「城市雨污分流改造」8 条里 6 条来自开发文档），所以宁可不补。」 → **开关名 + 实测案例全泄了**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :7240 · [说明机制] 「…（`LIBRARY_MIN_HITS` 段）一条孤证撑不起一节证据」 → **改成「可用片段太少」**
- [x] `backend/app/agent/tools.py` :9325 · [运维口吻] 「图谱这一档没生效：这台机器没有配 {PASSWORD_ENV}，图谱骨架与材料入图整条都不走——…要用图谱就配上密码并重启后端。」 → **改成「图谱功能未启用」**
- [x] `backend/app/agent/tools.py` :9335 · [运维口吻] 「图谱这一档暂时跳过：Neo4j（{uri}）还在熔断冷却里，约 {n} 秒后才会再试——…冷却会自己结束，不用重启后端；要立刻恢复就把 Neo4j 起起来（`run-neo4j.bat`）。」 → **改成「图谱增强暂时不可用」**
- [x] `backend/app/agent/tools.py` :9341 · [运维口吻] 「图谱这一档没补上：那 {n} 份没有章节的材料在图里只有 {m} 个带连接的实体…把这几份重新入图（`scripts/ingest_graph_corpus.py`）能补上。」 → **删掉仓库脚本路径**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :9377 · [运维口吻] 「检索材料没有入图：Neo4j（{uri}）连不上，刚失败一次，约 {n} 秒内不会再试——这次的材料没进图，图谱骨架也就没有东西可读。」 → **改成「图谱增强暂时不可用」**
- [x] `backend/app/agent/tools.py` :9114 · [运维口吻] 「这次 {n} 份检索材料一份都没能写进图谱（{m} 块切开、实体 0、耗时 {t} 秒）…耗时约 0 说明抽取层一次调用都没发（`{ENABLED_ENV}` 或 LLM 凭据）；耗时大于 0 说明请求发了、是写不进去（`check-neo4j.ps1`，日志里有每份的异常类名）。」 → **整条是给运维看的**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :10732 · [运维口吻] 「图谱里只有 {n} 个带连接的实体（少于 {N} 个），这一次退回章节骨架那条路；把材料重新入图（`scripts/ingest_graph_corpus.py`）之后再试两段式」 → **删掉脚本路径**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :13857 · [说明机制] 「联网检索开关是关的：这张图完全基于模型知识生成，节点上没有出处，也不会有指向原文的引用（主题「{topic}」）；打开联网检索再生成，引用就能逐字校验、点回原文」 → **改成「这张图没有出处」**
- [x] `backend/app/agent/tools.py` :9368 · [说明机制] 「检索材料没有入图：这批材料自带可用的章节目录，骨架走章节那条路，入图的产物这一次不会被读到——省下的正是抽取那一笔钱。」 → **删掉「省下的正是抽取那一笔钱」**　〔已是新文案〕

### 契约字段名泄漏

- [x] `backend/app/agent/tools.py` :8443 · [leak内部] 「{n} 条跨阶段的步骤跳转已按**阶段**落线：阶段之间的边端点只能是阶段（`FlowContent.edges`），所以精确到步骤的那一端保不住，方向保留」 → **删掉字段名**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :8200 · [说明机制] 「模型没有给出主骨上那句话（problem），鱼头这次用主题占位：「{title}」。这张图因此少了一个明确的论点——六根骨列举的是原因的类别，读图的人不知道它们在回答什么问题」 → **改成「鱼头暂用标题占位」**
- [x] `backend/app/agent/tools.py` :13757 · [leak内部] 「展开到第 {d} 层，但模型没有把任何子项标为不可展开（expandable: false）：可展开标记可能被忽略，深浅仍由层数上限决定」 → **删掉 `expandable: false`**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :13566 · [leak内部] 「生成的树有 {n} 个节点，超过契约上限 {N}。」 → **改成「节点太多，已超出上限」**
- [x] `backend/app/agent/tools.py` :13575 · [leak内部] 「生成的树深 {n} 层（含中心主题），超过本次的 {m} 层预算。」 → **改成「层级太深，已超出上限」**
- [x] `backend/app/agent/tools.py` :13579 · [leak内部] 「有 {n} 个节点的标题是空的，这张图不能落库。」 → **改成「有 {n} 个节点没有标题」**
- [x] `backend/app/agent/tools.py` :13733 · [leak内部] 「第 {d} 层有 {m} 个节点展开出错，已留空：{level_reason…'未知错误'}」 → **把异常原文换成人话**　〔已是新文案〕

### 讲原理 / 讲改版史

- [x] `backend/app/agent/tools.py` :11413 · [过长/说明机制] 「模型写了 {n} 个节点、{m} 条一级分支，超过可读性参考值 {k}：内容一个都没有折、也没有裁，画布上每一处都在。嫌挤可以缩一档看图，或者删掉几支不需要的（以前这里会把几条分支并成一行「其他 N 项」，那等于把结构丢掉）」 → **删掉括号里的改版史**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :13817 · [说明机制] 「材料总字数只有 {n} 字（阈值 {N} 字）：这个长度切不出可区分的检索单元，按材料生成只会得到「引用落不到具体段落」的假依据，所以这次没有走材料路径，{m} 份材料只当作主题提示…」 → **改成「材料太短，这次只当主题提示」**（全清单里最「讲原理」的一条）
- [x] `backend/app/agent/tools.py` :11756 · [说明机制] 「生成收尾顺手修了 {n} 处结构冗余（…），节点 {a} → {b}。只动了「修法唯一」的那几条：被并掉节点的子树、引用、说明都并进了保留者，没有删掉任何内容；另有 {k} 处没修（合并后超出契约上限或诊断过期），它们在结构体检里仍然看得到。」 → **改成「顺手修了 {n} 处结构冗余」**
- [x] `backend/app/agent/tools.py` :11477 · [说明机制] 「交叉指认正好写到上限 {k} 条，一条没丢：模型可能还有该指认的同核对没写进来。这不是错误…」 → **删掉「这不是错误」式的解释**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :11459 · [说明机制] 「模型写了 {n} 条交叉指认，收下 {m} 条（上限 {k}）：…被丢掉的不影响树，只是画布上少一根虚线」 → **改成「收下 {m} 条交叉指认」**
- [x] `backend/app/agent/tools.py` :11505 · [说明机制] 「{n} 条判定出口没有落到节点上（判定节点不在最终树里 {a} 条 / 目标写了一个对不上的标题 {b} 条）：这些判定在画布上会缺一条分支。保留的边数见本条诊断之外的结构说明」 → **改成「{n} 条判定出口没接上」**
- [x] `backend/app/agent/tools.py` :11386 · [说明机制] 「模型没有完全按两级骨架落树，已按骨架的分组摆正（搬动/补出 {n} 个一级节点）：分组与分支的归属来自骨架那一次调用，内容一个字都没有改」 → **改成「已按骨架分组摆正 {n} 个节点」**
- [x] `backend/app/agent/tools.py` :10964 · [说明机制] 「模型两次都只给了 {n} 条一级分支（少于 {N} 条），这张图按实际条数交付：结构偏窄，请展开节点补充或重新生成。」 → **改成「分支偏少，可以展开或重新生成」**
- [x] `backend/app/agent/tools.py` :10984 · [说明机制] 「请求 {n} 条一级分支，模型给了 {m} 条，已按实际条数继续。」 → **删掉「请求」这个内部概念**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :11793 · [说明机制] 「收尾修复把一级分支从 {a} 条并成了 {b} 条（少于 {N} 条），这棵树只剩 {b} 支；合并的是同名分支，内容并进了保留者，要拆开可以撤销这一步」 → **改成「同名分支已合并，剩 {b} 支」**
- [x] `backend/app/agent/tools.py` :11824 · [说明机制] CROSS_BRANCH_DUPLICATE：「{n} 个节点跨分支重复（…）：「{label}」（{places}）…重复的节点没有被删——要保留哪一处由你决定。」 → **改成「{n} 处内容重复，等你决定保留哪处」**　〔保留〕（清单标尚可；label 与父路径是用户定位重复处的唯一线索（cross_branch.py 记着这条回滚））
- [x] `backend/app/agent/tools.py` :11650 · [说明机制] 「一级分支的概括没写成（{reason}）；画布上的角标只显示「还有 N 个」，没有那句概括。」 → **改成「分支概括没写成」**
- [x] `backend/app/agent/tools.py` :11661 · [说明机制] 「{n}/{m} 条一级分支没写出概括（…）；」 → **同上**
- [x] `backend/app/agent/tools.py` :10699 · [说明机制] 「{reason}，这一次退回原来那条路（一次写完）。」 → **改成「这次改用普通生成方式」**
- [x] `backend/app/agent/tools.py` :10632 · [说明机制] 「输入提取没做成（{reason}），…」 → **改成「没能读出输入的重点」**
- [x] `backend/app/agent/tools.py` :9145 · [说明机制] 「这次没有可入图的检索材料。」 → **保留**　〔保留〕（清单标保留，空集合的事实）

### 知识库 / 外部检索

- [x] `backend/app/agent/tools.py` :7213 · [说明机制] 「这次没有材料，从知识库里检索了 {n} 段相关原文（{m} 份来源 / {c} 字 / {t} 秒），已作为独立的一节证据交给模型；这些片段的出处与本次材料同等对待，引用可以照抄。」 → **改成「从知识库补了 {n} 段材料」**
- [x] `backend/app/agent/tools.py` :7242 · [说明机制] 「这次没用知识库：检索到了片段，但过相关性门的只有 {n} 段（至少要 {N} 段）。一条孤证撑不起一节证据。」 → **改成「知识库可用片段太少，这次没用」**
- [x] `backend/app/agent/tools.py` :7248 · [说明机制] 「这次没用知识库：库里没有与这个主题相关的片段（检索返回空）。」 → **改成「知识库没有相关内容」**
- [x] `backend/app/agent/tools.py` :7257 · [说明机制] 「这次没用知识库：库里没有可检索的材料。」 → **改成「知识库还是空的」**
- [x] `backend/app/agent/tools.py` :12960 · [说明机制] 「分支「{t}」按子节点「{q}」补查了一次，仍然没有命中材料里的片段，这一支保持无引用」 → **改成「分支「{t}」没找到材料」**
- [x] `backend/app/agent/tools.py` :12997 · [说明机制] 「分支「{t}」按子节点「{q}」补查了一次，命中 {n} 条，补出 {m} 个要点」 → **改成「分支「{t}」补出 {m} 个要点」**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :13168 · [说明机制] 「{n} 条分支按支检索都没有拿到证据，已退回整树一次检索（{m} 条命中，全部支共用）；分片检索的覆盖收益本次没有生效」 → **改成「这次改用整树检索」**
- [x] `backend/app/agent/tools.py` :13180 · [说明机制] 「分支「{x}」的检索出错，这一支按「无检索结果」展开（其余分支不受影响）」 → **改成「分支「{x}」没检索到，其余不受影响」**
- [x] `backend/app/agent/tools.py` :13189 · [说明机制] 「分支「{x}」的检索没有命中材料里的任何片段，这一支按自己的知识展开、不挂引用（未检索到不等于材料里没有）」 → **删掉括号里的免责**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :13711 · [说明机制] 「分支「{x}」返回了 {n} 条与已有要点重复的内容，已去重；去重后这一支有 {m} 个要点」 → **改成「分支「{x}」去重后 {m} 个要点」**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :13872 · [说明机制] 「本次引用来自外部检索的 {n} 条资料（{names}）；逐字校验保证引文出自这些来源，不保证来源本身与主题高度相关」 → **删掉后半句免责**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :13880 · [说明机制] 「本次有 {n} 条依据来自外部检索（{names}）：引用逐字可校验、能点回原文，但外部内容不像你上传的材料那样权威，当作参考资料看即可。」 → **改成「{n} 条依据来自外部检索」**
- [x] `backend/app/agent/tools.py` :13833 · [说明机制] 「{external_note}：这张图只基于主题「{topic}」生成，没有外部资料依据，节点上也不会有指向原文的引用」 → **改成「这张图没有外部依据」**
- [x] `backend/app/agent/tools.py` :12011 · [leak内部] 「外部检索出错（{external.failure}）」——`failure` 是 `类型名: 原文` → **改成「外部检索出错」**
- [x] `backend/app/agent/tools.py` :11966 · [说明机制] 「…（你在设置里关掉了联网检索）。打开联网检索再生成，引用就能逐字校验、点回原文」 → **删掉教操作句**　〔已改〕
- [x] `backend/app/agent/tools.py` :13992 · [说明机制] 「{n} 条分支拿到了材料依据（去重后 {m} 条证据拼进了提示词），但整棵树最终 0 条引用（模型一条引用都没有写）；证据给了却没被用上，不等于材料里没有相关内容」 → **改成「有材料依据，但这次没生成引用」**
- [x] `backend/app/agent/tools.py` :15046 · [说明机制] 「这次为「{label}」检索到 {n} 条原文并拼进了提示词，但新增的 {m} 个子节点最终 0 条 source_refs…」 → **改成「没找到可引用的原文」**
- [x] `backend/app/agent/tools.py` :14930 · [说明机制] 「{n} 条引用没有通过核验（来源不在本次可核验的范围里，或引文与原文对不上），已剔除；保留 {m} 条」 → **改成「{n} 条引用核验没过，已剔除」**
- [x] `backend/app/agent/tools.py` :9878 · [说明机制] 「材料分两类：{n} 份自带章节、{m} 份没有。后面这几份在图谱里取了 {k} 个概念进骨架，覆盖其中 {a}/{b} 份的原文用词。」 → **改成「用图谱补了 {k} 个概念」**
- [x] `backend/app/agent/tools.py` :9347 · [说明机制] 「图谱这一档没触发：这批材料在图里只有 {n} 个带连接的实体（少于 {N}），按材料太少处理，…这不是故障」 → **删掉「这不是故障」**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :9362 · [说明机制] 「检索材料没有入图：…省下的正是抽取那一笔钱。」 → **删掉成本解释**　〔已是新文案〕

### 鱼骨 / 流程 / 展开

- [x] `backend/app/agent/tools.py` :8280 · [leak内部] FLOW_ROLE_START_DEFAULTED 等四条把 `role` 字段值（start/end/data）直出 → **改成「起点/终点已自动补齐」**　〔已改〕
- [x] `backend/app/agent/tools.py` :8238 · [说明机制] 「…不是 5M1E 的 人/机/料/法/环/测；每根骨下面写的是属于那个维度的原因」 → **删掉 5M1E 词表**　〔已是新文案〕
- [x] `backend/app/agent/tools.py` :8251 · [说明机制] 「5M1E 的六类里少了 {x}（这次实际是 {y}）：鱼骨图的一级分支固定是 人/机/料/法/环/测，缺的那几根在画布上是空的，原因的覆盖面因此不完整」 → **改成「少了 {x} 这根骨」**
- [x] `backend/app/agent/tools.py` :8418 · [说明机制] 「…已并入最后一根骨（「{x}」）：鱼骨图最多 {N} 根骨，多出来的内容不丢，但位置按规则摆」 → **改成「多出的内容并入最后一根骨」**
- [x] `backend/app/agent/tools.py` :16536 · [说明机制] 「鱼骨图没有附加边：六根骨之间的关系全部由层级表达，没有「谁指向谁」这个槽位。这一次没有任何内容被改动。」 → **改成「鱼骨图不支持额外连线」**
- [x] `backend/app/agent/tools.py` :16193 · [过长] 「节点「{l}」已经有 {n} 个子节点，最多 {N} 个，加不下了。」 → **改成「这个节点已经放满了」**
- [x] `backend/app/agent/tools.py` :16201 · [过长] 「这张图已经有 {n} 个节点，达到上限 {N}，加不了新节点。想继续加请先删掉一些节点。」 → **改成「节点已满，先删一些再加」**
- [x] `backend/app/agent/tools.py` :14818 · [过长] 「节点「{l}」已有 {n} 个子节点，上限 {N}，放不下 {m} 个。」 → **改成「这个节点放不下这么多」**
- [x] `backend/app/agent/tools.py` :14809 · [leak内部] 「节点 {args.node_id} 不存在。」 → **改成「这个节点不存在」**
- [x] `backend/app/agent/tools.py` :14814 · [leak内部] 「只能展开当前选中的节点（{allowed}），不能改 {args.node_id}。」 → **改成「只能展开选中的那个节点」**
- [x] `backend/app/agent/tools.py` :16190 · [leak内部] 「父节点 {args.parent_id} 不存在。」 → **改成「上级节点不存在」**

---

## ③ 配置错误（19 条）

### `backend/app/settings/probe.py`（「测试连接」红字，曝光很高）

- [x] `backend/app/settings/probe.py` :198 · [leak内部] `f"（服务端原话：{snippet}）"` —— 把上游响应体原文贴给用户 → **见「值得单独说」第 4 条**　〔已是新文案〕
- [x] `backend/app/settings/probe.py` :200 · [教操作] 「密钥被拒绝（HTTP {status}），请检查密钥是否正确、是否有该模型的权限。{tail}」 → **改成「密钥不对或无权限」**
- [x] `backend/app/settings/probe.py` :202 · [教操作] 「地址或模型名不对（HTTP 404）。检查地址是否包含 /v1，以及模型名是否是这个端点认识的。」 → **改成「地址或模型名不对」**
- [x] `backend/app/settings/probe.py` :205 · [说明机制] 「被限流了（HTTP 429），地址与密钥是通的，稍后再试。」 → **改成「太频繁了，稍后再试」**
- [x] `backend/app/settings/probe.py` :206 · [免责] 「模型服务自己出错了（HTTP {status}），地址与密钥大概率是通的。」 → **改成「模型服务出错了」**
- [x] `backend/app/settings/probe.py` :256 · [leak内部] `f"连不上这个地址：{type(exc).__name__}。请检查地址与网络。"` —— 异常类名直出 → **改成「连不上这个地址」**
- [x] `backend/app/settings/probe.py` :273 · [说明机制] 「服务返回 200，但正文不是 JSON——这个地址返回的不是 OpenAI 兼容格式（少了 /v1 是常见原因）。」 → **改成「这个地址不是模型接口」**
- [x] `backend/app/settings/probe.py` :278 · [说明机制] 「服务返回 200，但没有 choices——这个地址返回的不是完整的 OpenAI 兼容格式，也可能是模型名不被这个端点认识。」 → **改成「返回内容不像模型接口」**
- [x] `backend/app/settings/probe.py` :133 · [说明机制] `f"不允许把模型地址指向云平台的元数据服务（{host}）。那里没有模型，只有临时凭证。"` → **改成「这个地址不允许」**
- [x] `backend/app/settings/probe.py` :154 · [运维口吻] `f"不允许把模型地址指向{where}（{host}）。确实要连本机或内网模型的话，在后端环境变量里设 {ALLOW_PRIVATE_ENV}=1。"` → **删掉环境变量指引**　〔已是新文案〕
- [x] `backend/app/settings/probe.py` :159 · [说明机制] 「公网地址必须用 https://。http:// 会把密钥明文发出去，中间任何一跳都能读到它。」 → **改成「公网地址必须用 https」**
- [x] `backend/app/settings/probe.py` :251 · [尚可] `f"连接超时（{TIMEOUT_SECONDS:.0f} 秒没有响应），请检查地址是否可达。"` → **保留**　〔保留〕（清单标尚可，给出可操作方向）

### `backend/app/settings/router.py`

- [x] `backend/app/settings/router.py` :331 · [说明机制] 「全站共享的模型配置只有部署方（这台机器上第一个注册的账号）能改。你自己的密钥请直接保存，会存在你自己名下。」 → **改成「只有部署方能改共享配置」**
- [x] `backend/app/settings/router.py` :419 · [说明机制] 「地址换过了，而库里那把密钥是为旧地址保存的。确认新地址可信之后，重新粘贴一次密钥再测试连接。」 → **改成「地址变了，请重新填密钥」**
- [x] `backend/app/settings/router.py` :440 · [说明机制] 「已保存的密钥只会发往它当初保存时的那台地址。这次要测的地址不是它（或无法确认它属于哪台），请把密钥一起重新粘贴一次；要测已保存的配置，把地址那一栏清空。」 → **改成「请重新粘贴一次密钥」**
- [x] `backend/app/settings/router.py` :451 · [说明机制] 「提交的是打码后的密钥（形如 …abcd），不是密钥本身；要测连接请重新粘贴完整的值，或者留空直接用已保存的那把。」 → **改成「请粘贴完整密钥」**
- [x] `backend/app/settings/router.py` :483 · [教操作] 「地址改了。之前那次「测试连接」的结论对新地址不成立，建议现在点一次「测试连接」。」 → **改成「地址变了，建议重新测试」**
- [x] `backend/app/settings/router.py` :402 · [尚可] `f"测试连接太频繁了（每分钟 {n} 次），约 {n} 秒后再试。"` → **保留**　〔保留〕（清单标尚可，带重试时间）
- [x] `backend/app/settings/router.py` :490 · [尚可] 「地址、密钥、模型名三项要先填齐才能测试连接。」 → **保留**　〔保留〕（清单标尚可）

### `backend/app/settings/store.py`

- [x] `backend/app/settings/store.py` :882 · [教操作] 「模型地址只填了 /chat/completions，前面还差主机名，例如 https://api.deepseek.com/v1。」 → **删掉示例 URL**　〔已是新文案〕
- [x] `backend/app/settings/store.py` :886 · [过长] `f"模型地址最多 {MAX_URL_CHARS} 个字符。"` → **改成「地址太长」**
- [x] `backend/app/settings/store.py` :893 · [教操作] 「模型地址要以 https:// 或 http:// 开头，例如 https://api.deepseek.com/v1。」 → **删掉示例 URL**　〔已是新文案〕
- [x] `backend/app/settings/store.py` :919 · [说明机制] 「读不到配置表，这次没有保存（继续下去会把你已存的值写成空）。请过几秒重试。」 → **改成「没能保存，请重试」**
- [x] `backend/app/settings/store.py` :1013 · [说明机制] 「不能同时提交新密钥和「清除密钥」；请只留一个。」 → **改成「只能选一项」**
- [x] `backend/app/settings/store.py` :1066 · [说明机制] 「这个思考强度不在档位列表里；把列表改成包含它，或从下拉的选项里挑一个。」 → **改成「这个档位不存在」**
- [x] `backend/app/settings/store.py` :1127 · [说明机制] 「配置表正被占用，这次没有保存。请过几秒重试。」 → **改成「没能保存，请重试」**
- [x] `backend/app/settings/store.py` :902 · [尚可] `f"{label}最多 {limit} 个字符。"` → **保留**　〔保留〕（清单标尚可，具体可操作）

### `backend/app/knowledge/router.py`

- [x] `backend/app/knowledge/router.py` :163 · [运维口吻] 「按链接抓取没有打开（需要设置 MINDMAP_EXTERNAL_DEEPSEEK_FETCH=1），可以改成直接粘贴正文。」 → **改成「按链接抓取未开启，可以粘贴正文」**
- [x] `backend/app/knowledge/router.py` :170 · [运维口吻] 「按链接抓取还没有配置 key（MINDMAP_DEEPSEEK_TOOLS_API_KEY 或 MINDMAP_LLM_API_KEY）。这一项要在部署时配好，可以先用粘贴正文。」 → **删掉变量名**　〔已是新文案〕
- [x] `backend/app/knowledge/router.py` :683 · [运维口吻] 「图谱存储没有启用（未配置 MINDMAP_NEO4J_PASSWORD），别名这一层不可用。」 → **改成「图谱功能未启用」**
- [x] `backend/app/knowledge/router.py` :713 · [运维口吻] 同上（重复一遍） → **同上**　〔已是新文案〕
- [x] `backend/app/knowledge/router.py` :228 · [说明机制] `f"这份材料还被 {n} 张导图引用：删掉之后那些节点会显示「来源原文不可用」，且无法恢复。确实要删就带 force=true 再试一次。"` → **删掉 `force=true`**（API 参数）　〔已是新文案〕
- [x] `backend/app/knowledge/router.py` :611 · [说明机制] 「写入结果未知，请先检查别名清单」 → **改成「写入结果不确定」**
- [x] `backend/app/knowledge/router.py` :613 · [说明机制] 「已提交写入，但无法读取结果；请刷新别名清单」 → **改成「已提交，请刷新查看」**
- [x] `backend/app/knowledge/router.py` :621 · [说明机制] 「无法重新核对材料出处，未执行写入」 → **改成「没能核对出处，未写入」**
- [x] `backend/app/knowledge/router.py` :513 · [说明机制] 「图谱存储没有启用」 → **保留**　〔保留〕（清单标保留）
- [x] `backend/app/knowledge/router.py` :515 · [说明机制] 「向量服务未配置」 → **保留**　〔保留〕（清单标保留）
- [x] `backend/app/knowledge/router.py` :178 · [尚可] 「这个链接读不出正文：地址打不开，或者页面里没有可用的文字。可以换成直接粘贴正文。」 → **保留**　〔保留〕（清单标尚可，给出替代操作）
- [x] `backend/app/knowledge/router.py` :554 · [说明机制] 「正在应用或已经应用，不能取消」 → **保留**　〔保留〕（清单标保留）

---

## ④ 上传失败（26 条）

### `backend/app/ingestion/`

- [x] `backend/app/ingestion/router.py` :69 · [教操作] `f"；这是旧版二进制格式，解析它需要经 LibreOffice 转换，内存与耗时都是新格式的数倍，请另存为 {suffix}x 后再上传"` → **改成「请另存为 {suffix}x 再上传」**
- [x] `backend/app/ingestion/router.py` :72 · [教操作] 「；语音目前只接受 WAV，请在浏览器里录制或先转成 16kHz 单声道 WAV」 → **改成「语音只接受 WAV」**
- [x] `backend/app/ingestion/router.py` :74 · [说明机制] 「；SVG 是矢量描述，模型拿到的是 XML 而不是画面，请导出成 PNG 后再上传」 → **改成「请导出成 PNG 再上传」**
- [x] `backend/app/ingestion/router.py` :77 · [过长] `f"暂不支持的文件类型：{suffix or '未知'}{hint}；目前支持 {', '.join(sorted(...))}"` → **改成「不支持这种文件类型」**
- [x] `backend/app/ingestion/service.py` :192 · [运维口吻] 「PDF 解析需要 pymupdf，当前环境没有安装；请执行 pip install pymupdf 后重启服务」 → **改成「这份 PDF 暂时解析不了」**
- [x] `backend/app/ingestion/service.py` :203 · [说明机制] `f"{reason}；这份 PDF 也没有文本层可以退回（可能是扫描件），请确认模型服务可用后重试"` → **改成「这份 PDF 没有可读文字」**
- [x] `backend/app/ingestion/asr.py` :71 · [运维口吻] 「语音转写未配置：缺少环境变量 DASHSCOPE_API_KEY；在阿里云百炼控制台创建后填入，详见 docs/DEPLOY.md 的「语音输入」」 → **整条删掉文档路径**　〔已是新文案〕
- [x] `backend/app/ingestion/asr.py` :166 · [leak内部] `f"语音识别请求失败：{type(exc).__name__}"` → **改成「语音识别失败」**
- [x] `backend/app/ingestion/asr.py` :180 · [leak内部] `f"语音识别失败 HTTP {response.status_code}：{detail}"` —— 贴上游 detail → **改成「语音识别失败」**
- [x] `backend/app/ingestion/asr.py` :87 · [说明机制] 「音频是 {channels} 声道，只支持单声道或双声道」 → **保留**（具体可操作）　〔保留〕（清单标保留，具体可操作）
- [x] `backend/app/ingestion/asr.py` :92 · [说明机制] `f"音频位宽 {width * 8} bit，语音识别只接受 16 bit"` → **保留**　〔保留〕（清单标保留，具体可操作）
- [x] `backend/app/ingestion/asr.py` :94 · [说明机制] `f"音频采样率 {rate} Hz，只接受 …"` → **保留**　〔保留〕（清单标保留，具体可操作）
- [x] `backend/app/ingestion/legacy_office.py` :62 · [运维口吻] 「解析 .doc / .ppt 需要 LibreOffice 做格式转换。安装方式：\n  Linux: sudo apt install -y libreoffice-writer libreoffice-impress\n  Windows: winget install TheDocumentFoundation.LibreOffice\n  或用 MINDMAP_SOFFICE_CMD 指定 soffice 的完整路径」 → **压成一句「请先安装 LibreOffice」**　〔已是新文案〕
- [x] `backend/app/ingestion/legacy_office.py` :160 · [运维口吻] 「解析 .xls 需要 xlrd，请执行 pip install xlrd」 → **改成「暂不支持 .xls」**
- [x] `backend/app/ingestion/vision_pdf.py` :122 · [运维口吻] `f"当前是 {mode} 模式，不做视觉提取（需要 MINDMAP_LLM_MODE=model）"` → **改成「当前模式不做视觉提取」**
- [x] `backend/app/ingestion/vision_pdf.py` :125 · [教操作] 「未配置模型地址、密钥或模型名，无法做视觉提取（可在页面「模型设置」里填写）」 → **改成「模型没配置，无法识图」**
- [x] `backend/app/ingestion/vision_pdf.py` :174 · [leak内部] `f"{label}请求失败：{type(exc).__name__}"` → **改成「识图失败」**

### `backend/app/importing/normalize.py`（导入警告，前端逐条列出）

- [x] `backend/app/importing/normalize.py` :643 · [过长] `f"文件超过 {N} 个节点，只读取了前 {N} 个；剩下的部分没有被解析，导入结果可能缺少靠后的分支"` → **改成「文件太大，只读了前 {N} 个节点」**
- [x] `backend/app/importing/normalize.py` :661 · [说明机制] `f"文件共有 {n} 个节点，超过上限 {N}；已按层序保留前 {k} 个，{kept_note}"` → **删掉「按层序」**　〔已是新文案〕
- [x] `backend/app/importing/normalize.py` :667 · [过长] `f"文件最深 {d} 层，超过上限 {N} 层；第 {N+1} 层及以下的节点已丢弃（共 {n} 个节点里有一部分在这个范围内）"` → **改成「层级太深，{N} 层以下已丢弃」**
- [x] `backend/app/importing/normalize.py` :678 · [过长] `f"有子节点超过上限 {N} 个的节点：{names}{more}；每个节点只保留前 {N} 个子节点"` → **改成「部分节点子项过多，只保留前 {N} 个」**
- [x] `backend/app/importing/normalize.py` :690 · [说明机制] `f"{n} 个节点在文件里没有文字，已填为「（无标题）」。节点标题不能为空，空标题会让整份导图存不回去"` → **删掉后半句**　〔已是新文案〕
- [x] `backend/app/importing/normalize.py` :702 · [leak内部] `f"文件里有 {n} 个重复的节点 id；指向同一个 id 的附加关系只连到第一个节点上"` → **改成「文件里有 {n} 处重复节点」**
- [x] `backend/app/importing/normalize.py` :724 · [说明机制] `f"导入的引用已清空（{'、'.join(parts)}）：外部文件的字符偏移与来源 ID 指向的是别处的原文，带进来会让引用核验整份失败"` → **改成「导入的引用已清空」**
- [x] `backend/app/importing/normalize.py` :740 · [说明机制] `f"{n} 条{what}没有导入（{reasons}）；其余 {m} 条已保留"` → **保留结构，压短语**　〔已是新文案〕
- [x] `backend/app/importing/normalize.py` :746 · [说明机制] `f"{n} 条跨节点关系没有导入（端点找不到或类型不认识）；其余 {m} 条已保留"` → **改成「{n} 条关系没导入，{m} 条保留」**　〔已改〕
- [x] `backend/app/importing/normalize.py` :787 · [说明机制] 「文件声明的是手动布局，但没有任何有效坐标；已按自动布局导入」 → **改成「没有坐标，已按自动布局导入」**
- [x] `backend/app/importing/normalize.py` :792 · [说明机制] `f"文件里的布局值「{raw.layout}」不认识，已按思维导图布局导入"` → **改成「布局值不认识，已按默认布局导入」**
- [x] `backend/app/importing/normalize.py` :798 · [说明机制] 「文件里带着节点坐标，但布局不是手动布局；坐标已丢弃（自动布局下它们会被当成用户意图，画出来是一团乱麻）」 → **删掉括号里的解释**　〔已是新文案〕
- [x] `backend/app/importing/normalize.py` :825 · [说明机制] 「原来的手动布局坐标都在被裁掉的节点上，已按自动布局导入」 → **改成「坐标都在被裁掉的节点上，已按自动布局导入」**
- [x] `backend/app/importing/normalize.py` :844 · [过长] `f"这份鱼骨图有 {n} 根骨，超过上限 {N} 根；只导入了前 {N} 根，后面的骨与它们的内容没有导入"` → **改成「骨太多，只导入前 {N} 根」**
- [x] `backend/app/importing/normalize.py` :862 · [说明机制] 「…（骨的类别必须唯一，否则两根骨在画布上抢同一个位置）」 → **删掉括号**　〔已是新文案〕
- [x] `backend/app/importing/normalize.py` :896 · [leak内部] 「鱼骨图的主骨上没有那句话（problem），已用导图标题代替」 → **删掉 `problem`**　〔已是新文案〕
- [x] `backend/app/importing/normalize.py` :1027 · [说明机制] `f"{n} 条阶段内部的附加边没有导入（端点不在本阶段里、是自环或重复）；阶段之间的边不受影响"` → **改成「{n} 条阶段内连线没导入」**

### `backend/app/importing/` 其他

- [x] `backend/app/importing/service.py` :83 · [说明机制] 「文件嵌套太深，解析时栈溢出；请检查它是否被工具反复嵌套过」 → **改成「文件嵌套太深，读不了」**
- [x] `backend/app/importing/service.py` :94 · [leak内部] `f"导入结果没能通过契约校验：{n} 处不合法"` → **改成「导入结果有 {n} 处不合法」**
- [x] `backend/app/importing/text.py` :43 · [过长] 「文件编码认不出来：试过 UTF-8 / UTF-16（带 BOM）/ GB18030」 → **改成「文件编码认不出来」**
- [x] `backend/app/importing/freemind.py` :103 · [leak内部] 「FreeMind 文件里没有 <node>（没有任何节点）」 → **改成「文件里没有节点」**
- [x] `backend/app/importing/opml.py` :67 · [leak内部] 「OPML 里没有 <body>：这份文件里没有任何大纲」 → **改成「文件里没有大纲」**
- [x] `backend/app/importing/opml.py` :82 · [leak内部] 「OPML 的 <body> 里没有任何 <outline>」 → **同上**　〔已是新文案〕
- [x] `backend/app/importing/puml.py` :93 · [leak内部] 「不是 PlantUML mindmap：找不到 @startmindmap」 → **改成「不是有效的 PlantUML 导图」**
- [x] `backend/app/importing/xmind.py` :236 · [leak内部] 「content.json 里没有 rootTopic（找不到中心主题）」 → **改成「找不到中心主题」**
- [x] `backend/app/importing/xmind.py` :321 · [leak内部] 「XMind content.xml 里没有 <sheet>（没有画布）」 → **改成「文件里没有画布」**
- [x] `backend/app/importing/xmind.py` :423 · [leak内部] `f"读不出 XMind 的内容表：{exc}"` → **改成「读不出文件内容」**
- [x] `backend/app/importing/json_import.py` :249 · [说明机制] 「JSON 顶层不是对象，读不出导图结构」 → **改成「读不出导图结构」**
- [x] `backend/app/importing/json_import.py` :280 · [说明机制] 「这份 JSON 的 stages 是空的：流程图至少需要一个阶段」 → **删掉 `stages`**　〔已是新文案〕

---

## ⑤ 结构体检／建议（19 条）

### `backend/app/optimization/service.py`

- [x] `backend/app/optimization/service.py` :362 · [过长] `f"一级分支「{l}」只有一个子节点「{c}」，而其他分支最深的还有 {n} 层：这一支可能只是个标题"` → **改成「「{l}」这一支只有一个子节点，可能没写完」**
- [x] `backend/app/optimization/service.py` :395 · [leak内部 / **真 bug**] `f"同级节点「{key}」与 {seen[key]} 文字相同，请确认是否重复"` —— `{seen[key]}` 是节点 **uuid** → **见「值得单独说」第 2 条**　〔已改〕
- [x] `backend/app/optimization/service.py` :422 · [过长] `f"同级节点「…」与「…」{why}，请确认是否指的是同一件事"` → **改成「「…」与「…」{why}，是同一件事吗」**　〔已是新文案〕
- [x] `backend/app/optimization/service.py` :450 · [过长] `f"「{c}」这一支还没展开：它是「{n}」下的叶子，而同级最深的一支往下还有 {d} 层"` → **改成「「{c}」这一支还没展开」**
- [x] `backend/app/optimization/service.py` :624 · [leak内部] `f"…要么并成一处，要么加一条 references 并在 why 里说清它们的关系"` —— 契约字段名 → **改成「要么并成一处，要么加一条关系并写明关系」**
- [x] `backend/app/optimization/service.py` :664 · [leak内部] `f"{n} 个节点的标题超过 {N} 字，画布上会被截成半句（{preview}…）；完整标题在悬停提示里，长内容应该在 detail 里"` → **删掉 `detail`**　〔已是新文案〕
- [x] `backend/app/optimization/service.py` :728 · [过长] `f"{_ACTION_OF_CODE[diag.code]}：{diag.message}"` —— 动作句 + 诊断整句拼接，长度翻倍 → **建议只留动作句，把诊断折进 tooltip**　〔已是新文案〕
- [x] `backend/app/optimization/service.py` :1141 · [运维口吻] link 层 detail `"disabled": "补关系这一层关掉了（MINDMAP_OPTIMIZATION_LINK=0）。"` → **改成「补关系这一层已关闭」**
- [x] `backend/app/optimization/service.py` :1251 · [说明机制] 「补关系这一层这次没有产出。」 → **保留**　〔保留〕（清单标保留）

### `backend/app/optimization/verify.py`

- [x] `backend/app/optimization/verify.py` :552 · [免责] 「核对没有做：这次联网搜索一篇正文都没拿到（不代表节点是编的，只是没核对）」 → **删掉括号免责**　〔已是新文案〕
- [x] `backend/app/optimization/verify.py` :554 · [说明机制] 「核对没有做：这棵树没有可判的节点」 → **改成「没有可核对的节点」**　〔已是新文案〕
- [x] `backend/app/optimization/verify.py` :556 · [说明机制] 「核对没有做：模型没有给出任何一条可用的判定」 → **改成「核对没有结果」**　〔已是新文案〕
- [x] `backend/app/optimization/verify.py` :559 · [过长] `f"已用一次联网搜索核对 {n} 个节点（{m} 篇正文，来自 …）；{a} 个在正文里找得到支持…{b} 个未证实（保留，未删除）…{c} 个与正文相矛盾…"` → **压成「核对了 {n} 个节点：{a} 有支持、{b} 未证实、{c} 矛盾」**　〔已是新文案〕

### `backend/app/optimization/source_refs.py`

- [x] `backend/app/optimization/source_refs.py` :379 · [说明机制] `f"来源 {id}：引文确实在原文里，但落在父块中与本次查询无关的部分；已保留，可人工核对"` → **改成「引文在原文里，但位置相关度低」**
- [x] `backend/app/optimization/source_refs.py` :387 · [说明机制] `f"来源 {id} 的引文已匹配，但当前无逐页文本映射，页码尚未核验"` → **改成「引文已匹配，页码未核验」**
- [x] `backend/app/optimization/source_refs.py` :395 · [免责] `f"节点「{l}」没有可核验的原文引用；不代表节点内容错误"` → **删掉后半句**　〔已是新文案〕
- [x] `backend/app/optimization/source_refs.py` :514 · [过长] `f"节点「{l}」与来源 {id} 的引文语义相反（置信 {s:.2f}）；引用本身逐字匹配，问题出在语义方向"` → **改成「引文与节点说法相反」**
- [x] `backend/app/optimization/source_refs.py` :523 · [leak内部] `f"来源 {id} 引文语义判定：{label}（{score:.2f}）"` —— NLI 英文标签 + 浮点 → **改成「引文与节点说法{label}」**

### `backend/app/optimization/repair.py`

- [x] `backend/app/optimization/repair.py` :130 · [leak内部] `"NEAR_DUPLICATE_LABEL": "「是不是同一件事」要人判：字面像不等于语义同（实测 40 对里 0 对真近义）"` → **删掉实测数字**　〔已是新文案〕
- [x] `backend/app/optimization/repair.py` :130 · [leak内部] `"DEPTH_LIMIT": "没有可执行的动作：契约禁止第 9 层（见 service.NOT_SUGGESTED）"` → **删掉代码引用**　〔已是新文案〕
- [x] `backend/app/optimization/repair.py` :672 · [说明机制] `f"把「{l}」并进了同级同名节点「{k}」：子树取并集（{a} + {b} 个），引用取并集（{c} 条）"` → **改成「同名节点已合并，子树与引用取并集」**
- [x] `backend/app/optimization/repair.py` :711 · [说明机制] `f"根「{o}」下只有一条支「{i}」，已把两层合成一层（标题为「{m}」{fate}）"`；`fate` = 「，原上级标题「…」放不进两行、已写进说明」 → **删掉「放不进两行」的排版机制**　〔已是新文案〕
- [x] `backend/app/optimization/repair.py` :695 · [leak内部] `f"合并后超出契约上限（引用 ≤{MAX_SOURCE_REFS}、正文 ≤{MAX_NODE_DETAIL_CHARS} 字）"` → **改成「合并后超上限」**
- [x] `backend/app/optimization/repair.py` :688 · [说明机制] `f"现在它有 {n} 个子节点（诊断过期）"` → **保留**　〔保留〕（清单标保留）
- [x] `backend/app/optimization/repair.py` :28 · [说明机制] `_TREE_ONLY = "结构体检只支持树型导图（鱼骨与流程的判据不同，暂不支持）"` → **改成「结构体检只支持树型导图」**　〔已是新文案〕

---

## ⑥ 其他（15 条）

### `backend/app/mindmaps/`

- [x] `backend/app/mindmaps/router.py` :292 · [教操作] 「这张导图你没有改的权限。可以让创建者（或有管理权限的人）在「成员」里把你加成「可写」，或者用「另存为」新建一份自己的。」 → **改成「你没有改的权限，可以另存为」**
- [x] `backend/app/mindmaps/router.py` :334 · [教操作] 「这张导图你没有删的权限。删除只有创建者与「可管理」成员能做；想留住它的内容，可以先「导出」或「另存为」一份再离开。」 → **改成「你没有删的权限」**
- [x] `backend/app/mindmaps/router.py` :387 · [教操作] `f"没有叫「{name}」的账号。成员只能授权给已注册的用户；让他先注册，再回来加。"` → **改成「没有这个账号」**
- [x] `backend/app/mindmaps/router.py` :396 · [说明机制] 「创建者本来就是「可管理」，不需要再加一次。要换人管这张图，该做的是「转让」，那是另一件事。」 → **改成「创建者已可管理」**
- [x] `backend/app/mindmaps/router.py` :402 · [leak内部] 「角色只能是 read / write / manage。」 —— 代码枚举名 → **改成「角色只能是可读/可写/可管理」**
- [x] `backend/app/mindmaps/router.py` :422 · [说明机制] 「创建者的「可管理」来自这张图归谁，收不掉。要换人管这张图，该做的是「转让」。」 → **改成「创建者的权限收不掉，请用转让」**
- [x] `backend/app/mindmaps/router.py` :254 · [说明机制] 「这张图的实时连接已经占满（同一张图最多 {N} 条）。关掉一些标签页再试；保存与刷新不受影响。」 → **改成「同时打开的人太多，请稍后再试」**
- [x] `backend/app/mindmaps/router.py` :429 · [尚可] 「这个人本来就不在成员表里。」 → **保留**　〔保留〕（清单标尚可）
- [x] `backend/app/mindmaps/edges.py` :134 · [leak内部] `f"{n} 条附加边指向不存在的节点（{names}），这些边不会被画出来"` —— 边 id 列表 → **改成「{n} 条连线指向了不存在的节点」**　〔已改〕
- [x] `backend/app/mindmaps/edges.py` :140 · [说明机制] `f"附加边有 {n} 条，超过建议上限 {N} 条；画布上已经很难读清，多出来的连线建议合并成节点"` → **改成「连线太多，画布会很挤」**　〔已是新文案〕
- [x] `backend/app/mindmaps/edges.py` :146 · [说明机制] `f"存在一个超过 {N} 个节点的环：回退路径绕得太远，画布上会绕成一团，看不出从哪里回到哪里"` → **改成「有一个圈绕得太远」**　〔已改〕
- [x] `backend/app/mindmaps/edges.py` :210 · [说明机制] `f"模型给了 {n} 条附加边，超过上限 {N} 条，已保留前 {N} 条"` → **保留**　〔保留〕（清单标保留）
- [x] `backend/app/mindmaps/merge.py` :323 · [说明机制] 「你删掉了「…」，而对方刚在它下面新增了 {n} 个节点；那几处在树上没法同时成立（父没了），一并被删掉了。」 → **改成「对方新增的 {n} 个节点随父节点一起删掉了」**　〔已是新文案〕
- [x] `backend/app/mindmaps/merge.py` :381 · [leak内部] 「「{l}」的 {name} 两边都改了：保留你这一处（本次保存是后写者），对方那一处记在这里。」 —— `{name}` 是字段名 → **改成「「{l}」两边都改了，保留你这一处」**　〔已是新文案〕
- [x] `backend/app/mindmaps/merge.py` :447 · [leak内部] `f"对方先建了一个 id 也是 {node_id} 的节点…"` —— uuid 直出 → **改成「对方先建了同名节点」**　〔已是新文案〕
- [x] `backend/app/mindmaps/merge.py` :454 · [leak内部] `f"你的新节点「{l}」挂在 {parent_id} 下面…"` —— 父节点 uuid → **改成「你的新节点挂的上级已经删了」**　〔已是新文案〕
- [x] `backend/app/mindmaps/merge.py` :497 · [leak内部] `f"你把「{l}」搬到了 {parent_id}，对方把它搬到了 {current_parent.id}；…"` —— 两个 uuid → **改成「你们把它搬到了不同地方，保留对方那一处」**　〔已是新文案〕
- [x] `backend/app/mindmaps/merge.py` :577 · [说明机制] 「「{l}」的孩子顺序两边都动过；保留对方那一份顺序（顺序冲突在界面上看不出来，保守的一边赢）。」 → **删掉括号里的策略解释**　〔已是新文案〕
- [x] `backend/app/mindmaps/merge.py` :608 · [leak内部] `f"边 {edge_id} 的 id 已经被对方用了…"` / `f"边 {edge_id} 的端点已经被删掉了…"` → **改成「这条连线没能落地」**　〔已是新文案〕
- [x] `backend/app/mindmaps/merge.py` :664 · [leak内部] `f"关系 {relation_id} 的 id 已经被对方用了…"` → **改成「这条关系没能落地」**　〔已是新文案〕
- [x] `backend/app/mindmaps/merge.py` :776 · [说明机制] `f"来源摘要取了两边的并集（多带进 {n} 条）：节点上的引用必须能指回一份来源，所以这一项不能按字段覆盖。"` → **改成「来源摘要取了两边的并集」**
- [x] `backend/app/mindmaps/merge.py` :802 · [leak内部] 「…布局档位从 manual 收回 tree——否则这张图会过不了契约校验。」 / 「…布局档位提到 manual——否则那些格子会被当成自动算出来的，下次换布局就丢了。」 → **删掉 `manual`/`tree`/「契约校验」**　〔已是新文案〕
- [x] `backend/app/mindmaps/merge.py` :844 · [leak内部] `f"只有树形状的导图能自动合并（{name} 是 {type(content).__name__}）；…"` —— 异常类名 → **改成「只有思维导图能自动合并」**　〔已是新文案〕
- [x] `backend/app/mindmaps/merge.py` :872 · [leak内部] `f"合并结果不合法：{details}"` —— pydantic 英文 msg → **改成「合并结果不合法」**

### `backend/app/prefs` / `memory` / `translate` / `auth`

- [x] `backend/app/prefs/router.py` :79 · [leak内部] `f"没有这条偏好：{pref_key}"` —— 键名直出 → **改成「没有这条偏好」**
- [x] `backend/app/prefs/service.py` :269 · [leak内部] `f"{key} 只能取 {' / '.join(allowed)} 之一，收到 {text!r}。"` —— `!r` 带引号 → **改成「这个值不允许」**
- [x] `backend/app/prefs/service.py` :275 · [leak内部] `f"不认识的偏好键 {key!r}。可写的是 {', '.join(sorted(_ALLOWED))}，以及 {NOTE_PREFIX}* 开头的自由文本备注。"` → **改成「不认识的偏好项」**
- [x] `backend/app/prefs/service.py` :660 · [尚可] `f"你最近 {n} 次都选了{label}，设为默认？"` → **保留**　〔保留〕（清单标尚可）
- [x] `backend/app/memory/router.py` :141 · [leak内部] `f"记忆档位只能是 {'/'.join(store.KINDS)} 之一"` → **改成「记忆档位只能是短/中/长之一」**
- [x] `backend/app/translate/router.py` :76 · [教操作] 「这张导图你没有改的权限，翻译与术语表都算改它的内容。可以让创建者（或有管理权限的人）在「成员」里把你加成「可写」。」 → **改成「你没有改的权限」**
- [x] `backend/app/auth/gate.py` :93 · [教操作] 「这个操作需要一个身份。刷新页面即可（会自动分配一个游客身份，每天有 3 次免费生成），或者注册账号。」 → **改成「刷新页面或注册账号后继续」**

---

## 三、值得单独说的五条

### 1. `agent/service.py:1508` 才是「模型原话上屏」的真落点

你举的反例是「模型没有调用任何工具就结束，原话：1. **BM25 是一种…**」。那句话在 `_log_failure`（`backend/app/agent/service.py:1493`）里，**只进日志**，用户看不到。真正上屏的是同一分支往下几行的：

```python
# backend/app/agent/service.py:1508
text="" if ctx.candidate is not None else _clip(said),
```

模型收尾那段话被当成 `DoneEvent.text` 直接交给前端显示。要改就改这里（比如换成固定的「这次没有生成导图，请重试」），改 `:1493` 那句日志没有用。

### 2. `optimization/service.py:395` 是 bug，不是文案风格问题

```python
# backend/app/optimization/service.py:395
f"同级节点「{key}」与 {seen[key]} 文字相同，请确认是否重复"
```

`{key}` 是节点标签，而 `{seen[key]}` 是**先前出现过的那个节点的 id**（uuid）。用户会在「检查与建议」里看到「同级节点「机器学习」与 7f3a1c92-… 文字相同」。这里应该取那个节点的 label。

### 3. 23 条把 `MINDMAP_*` 开关名 / 契约字段名 / 仓库脚本路径泄漏给用户

全部集中在 `backend/app/agent/tools.py` 与 `backend/app/knowledge/router.py`：

| 泄漏物 | 条数 | 代表位置 |
| --- | --- | --- |
| `MINDMAP_*` 环境变量名 | 9 | `tools.py:5982`、`5998`、`7232`、`9325`、`9377`、`knowledge/router.py:163`、`170`、`683`、`713` |
| 契约字段名（`detail`/`references`/`why`/`problem`/`expandable`/`FlowContent.edges`/`stages`） | 8 | `tools.py:8443`、`13757`、`8200`、`generation/service.py:1876`、`optimization/service.py:624`、`664`、`importing/normalize.py:896`、`importing/json_import.py:280` |
| 仓库脚本 / 批处理路径（`scripts/ingest_graph_corpus.py`、`run-neo4j.bat`、`check-neo4j.ps1`、`docs/DEPLOY.md`） | 4 | `tools.py:9341`、`9337`、`9114`、`asr.py:71` |
| 节点 / 边 / 关系 uuid | 6 | `mindmaps/merge.py:447`、`454`、`497`、`608`、`664`、`optimization/service.py:395` |

改法统一：**用户看得懂的是「发生了什么」和「我能做什么」，不是「它内部叫什么」。**

### 4. `settings/probe.py:198` 的「服务端原话」

```python
# backend/app/settings/probe.py:198
tail = f"（服务端原话：{snippet}）"
```

上游 4xx/5xx 的响应体被截一段拼进「测试连接」的红字里。它是排查用的，不该出现在产品界面。删掉这一行即可，`_message_for_status` 其余分支都不用动。

### 5. 生成诊断里最像「说明书」的一条

```python
# backend/app/agent/tools.py:13817
"材料总字数只有 {n} 字（阈值 {N} 字）：这个长度切不出可区分的检索单元，"
"按材料生成只会得到「引用落不到具体段落」的假依据，所以这次没有走材料路径，"
"{m} 份材料只当作主题提示…"
```

一句话里讲了阈值、切块原理、假依据的成因、内部路径名。用户只需要知道「材料太短，这次只当主题提示」。同类还有 `tools.py:11413`（讲改版史）、`tools.py:11756`（讲收尾修复的规则边界）、`tools.py:9114`（整条是给运维的）。

---

## 四、建议的通用改写原则

从这 178 条里归纳出 7 条，批量改的时候可以照着套：

1. **只说「发生了什么」+「用户能做什么」，不说系统内部怎么运作。**
   反面：「材料总字数只有 120 字（阈值 200 字）：这个长度切不出可区分的检索单元…」
   正面：「材料太短，这次只当主题提示」。

2. **凡是用户在界面上点不到的名字，都不要出现。**
   环境变量（`MINDMAP_RERANK`）、契约字段（`detail` / `references` / `why` / `problem`）、代码枚举（`read / write / manage`、`manual` / `tree`）、仓库里的脚本路径（`scripts/` 底下那些 `.py`、`run-neo4j.bat`）、异常类名（`ConnectError`）、节点 uuid —— 一个都不该进用户视野。判断方法：这句话里的名词，用户能在屏幕上找到对应的按钮吗？

3. **不教用户去点哪里。** 删掉「（页面右上角的「模型设置」里填写）」「在「成员」里把你加成「可写」」「到下拉的选项里挑一个」这类定位指引。界面自己会引导；文案只要说清状态。

4. **报内部数字只报「对用户有意义的那个」。** 字数、token 数、压缩比 kappa、`MIN_BRANCHES=3`、实体数 8、耗时 26 秒——这些是诊断用的，不是给用户决策用的。要么删，要么换成「太少 / 太多 / 稍慢」。

5. **免责句和「这不是我的错」一律删。** 「不代表节点是编的，只是没核对」「地址与密钥大概率是通的」「未检索到不等于材料里没有」「这不是故障」——它们不提供任何可操作信息，只是把责任推给读者。

6. **一句话只装一件事，中文超过 30 字就断。** 大部分超标文案的形态是「现象 + 原因 + 历史 + 建议」四段拼一句。拆开：一句给用户（现象 + 能做什么），其余进日志、进 tooltip、或者干脆删掉。

7. **降级要说，但只说「降了」不说「为什么降」。**
   「图谱这一档没生效：这台机器没有配 MINDMAP_NEO4J_PASSWORD…要用图谱就配上密码并重启后端」→「图谱增强未启用，这次按普通方式生成」。用户需要知道自己拿到的是什么档位，不需要知道部署怎么修——那属于 `docs/` 与运维手册。

---

*审计口径与原始记录：本文件起初是只读审计的产物；勾选项是事后按代码反查的结果（见文件头）。所有行号对应当前 HEAD。*
