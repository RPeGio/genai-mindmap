# MindMapContent v2 契约

> 状态：**两端已落地（后端 2026-11-10、前端 2026-11-10）**· 归属：A/B 共管 · 任何字段改动需双人 review + 迁移脚本
> v1 定义见 `backend/app/contracts/mindmap.py`（`id` / `label` / `children` / `source_refs`）。
>
> **落地状态（2026-11-10）**：`backend/app/contracts/mindmap.py` 已实现本文件全部字段与校验；`frontend/src/api/types.ts` 已补 v2 字段，保存、打开、导出都按 v2 发（`frontend/src/api/client.ts` 里原有的 `toContractV1()` / `toExportV1()` 两个裁剪函数已删除）。因为新字段全有默认值，**旧前端发来的 v1 请求体照样可用**，后端也可以先上、前端后上。
>
> 逐字段状态：**已接线**（前端已在读或在写）= `schema_version`、`layout`、`theme.direction`、`note`（详情面板可编辑并随保存落库）、`source_refs`、`diagram_type`（决定「附加关系」区块是否显示，导出 PUML 的文件头也读它）；**仅落库**（schema 里有、还没有界面读它；前端按"读到什么原样带回去"的方式透传，不会丢）= `relations`、`style`、`pos`、`collapsed`、`theme.preset / accent / font`。把它们现在写进契约的理由是"只加不删"：晚一次成本是一次 `schema_version` 升位 + 两端类型全改。
>
> R2 画布已按 `node.note ?? node.label` 渲染正文（取值收敛在 `frontend/src/stores/mindmap.ts` 的 `displayBody()`）；v2 落地前前端保存时会裁掉 `note`（`src/api/client.ts::toContractV1()`），该函数已随 v2 一起删除，`toExportV1()` 也已删除——见 [交接文档](HANDOFF.md) H1。

## 1 v1 → v2 变更摘要

| 变更 | 原因 |
|---|---|
| 新增 `schema_version: 2` | 显式版本号，迁移与兼容判断不再靠字段探测 |
| `Node` 新增 `note` / `collapsed` / `style` / `pos` | 画布编辑、样式、手动布局都需要落到数据里（`source_refs` 是 v1 已有字段，不属本次新增） |
| 新增 `layout` | 布局模式必须随导图保存，否则重开后视图错乱 |
| 新增 `theme` | 主题是导图属性，不是本地偏好 |
| 新增 `relations[]` | 跨节点因果/引用/冲突关系，v1 无法表达（只能用重复节点冒充，已明确禁止） |
| `source_usage` 保留 | 整图来源摘要，语义不变 |

**不变**：节点唯一标识仍是 `id`，节点文字仍是 `label`（不是 `topic`/`text`），接口前缀仍是 `/api`。

## 2 数据结构

```python
# backend/app/contracts/mindmap.py（v2）
class Position(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: float = Field(ge=-1e6, le=1e6)
    y: float = Field(ge=-1e6, le=1e6)


class NodeStyle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")  # 节点主色
    icon: str | None = Field(default=None, max_length=40)                  # 语义图标名，非任意 emoji
    bold: bool = False
    italic: bool = False
    shape: Literal["rounded", "rect", "pill"] = "rounded"


class SourceRef(BaseModel):
    """节点级来源引用；只允许指向本次引入的 Source。"""
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(min_length=1, max_length=100)
    page: int | None = Field(default=None, ge=1)
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, ge=0)
    quote: str | None = Field(default=None, max_length=300)


class Node(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=200)
    children: list[Node] = Field(default_factory=list, max_length=50)
    note: str | None = Field(default=None, max_length=2000)
    collapsed: bool = False
    style: NodeStyle | None = None
    source_refs: list[SourceRef] = Field(default_factory=list, max_length=20)
    pos: Position | None = None   # 仅 layout == "manual" 时有意义


class RelationType(str, Enum):
    cause = "cause"        # A 导致 B
    ref = "ref"            # A 引用/参见 B
    conflict = "conflict"  # A 与 B 冲突
    depends = "depends"    # A 依赖 B


class Relation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=100)
    source: str = Field(min_length=1, max_length=100)   # 节点 id
    target: str = Field(min_length=1, max_length=100)   # 节点 id
    type: RelationType
    label: str | None = Field(default=None, max_length=100)
    evidence: str | None = Field(default=None, max_length=300)  # 原文片段
    provenance: Literal["user", "ai", "import"] = "user"


class Theme(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset: Literal["default", "slate", "forest", "sunset", "mono"] = "default"
    accent: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")  # 覆盖主色
    font: Literal["system", "serif", "mono"] = "system"
    # 树往哪边长：界面那个四选一控件就是它。
    #
    # `down` 在这里有第二份表示（第一份是 `layout == "vertical"`），不是冗余笔误：
    # `layout` 是单值的，而"用户摆过坐标"也占它一档（`manual`，`pos` 的准入门）。
    # 「一张向下的图 + 拖了一个节点」于是装不进 `layout` —— 它只能让给 `manual`，
    # 方向就丢了，界面回落成"向右"。所以方向另存一份在这个不与坐标争位的字段里。
    # 旧记录只有 `layout == "vertical"` 时仍然读作 down，行为不变。
    direction: Literal["right", "left", "both", "down"] = "right"             # 双向仅导图布局


class LayoutKind(str, Enum):
    tree = "tree"        # 经典思维导图（左右/单向）
    vertical = "vertical"  # 根在上、子在下（画布上的"向下"）
    logic = "logic"      # 逻辑结构图（向右缩进的清单，与 vertical 不同）
    timeline = "timeline"
    fishbone = "fishbone"  # L3，不进 v1.0.0 的 UI
    manual = "manual"      # 用户拖拽后进入，pos 生效


class MindMapContent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[2] = 2
    title: str = Field(min_length=1, max_length=200)
    root: Node
    layout: LayoutKind = LayoutKind.tree
    theme: Theme = Field(default_factory=Theme)
    relations: list[Relation] = Field(default_factory=list, max_length=200)
    source_usage: list[SourceUsage] = Field(default_factory=list, max_length=50)
    edges: list[Edge] = Field(default_factory=list)   # 附加边：流程图的条件分支 / 回退
    diagram_type: DiagramKind = "tree"                # 这张图是什么图型（产物自证）
```

**`diagram_type`**（`Literal["tree", "flowchart", "fishbone"]`，默认 `"tree"`）：与
`layout` 不是一回事——`layout` 描述**排布**，它描述"这张图按什么读"（流程图要看条件
分支与回退；鱼骨图的一级分支固定是人/机/料/法/环/测）。加它的理由是产物无法自证：
一张六支的鱼骨图与一张六支的思维导图在树形状上可以完全一样，而"生成它时用了哪份
提示词"那个信息随调用一起消失了。三个读者：前端据此决定要不要摆「附加关系」区块
（`App.vue`）、导出时 PUML 文件头注明图型、以及排查"我要的鱼骨图怎么成了导图"。

默认 `"tree"` 就是全部迁移成本：旧记录没有这个键，Pydantic 的字段默认值把缺的补成
`tree`——**零迁移**（与 `edges` 同一条规矩），而"旧图本来就是思维导图"是真的，它们
全部由 `tree` 那条提示词生成。请求层（`AgentRunRequest.diagram_type`）用同一个
`DiagramKind`；`None` 表示"用户没说"，那时服务端会从 `goal` 的文字里认一次
（`app/agent/diagram_intent.py`，`source` 记 `inferred`）。

## 3 校验规则（`model_validator(mode="after")`，任一不满足 → 422）

1. 节点 `id` 全局唯一；总数 ≤ **1000**（与 `backend/app/contracts/mindmap.py::MAX_TREE_NODES` 一致，随画布承载能力调整过）；深度 ≤ **8**；每节点子节点 ≤ **50**。
2. `label` 去首尾空白后非空；`label` 内的换行折叠为空格（前端同样处理）。`title` 去首尾空白后非空。
3. `relations`：`id` 唯一；`source`/`target` 必须存在于树中；`source != target`；同一 `(source, target, type)` 不得重复；总数 ≤ 200。
4. `layout == "manual"` 时，**至少一个**节点有 `pos`；否则 `pos` 必须是 `None`（避免自动布局被历史坐标污染）。
5. `source_refs.source_id` 必须出现在 `source_usage` 中；生成接口返回时若模型编造来源，**服务端直接清空** `source_refs`（沿用 v1 对 `source_usage` 的处理策略）。
6. `note` / `quote` / `evidence` 允许为空，但不允许纯空白；纯空白视为 `None`。

## 4 迁移规则（v1 记录 → v2）

**实现方式：读时补默认值，不跑一次性脚本。** 见 `backend/app/contracts/mindmap.py::migrate_content()` 与 `backend/app/mindmaps/repository.py::_record()`。

```python
V1_TO_V2_DEFAULTS = {"schema_version": 2, "layout": "tree", "theme": {}, "relations": []}

def migrate_content(data: dict) -> dict:
    if data.get("schema_version") == 2:
        return data
    return {**{k: v for k, v in V1_TO_V2_DEFAULTS.items() if k not in data}, **data}
```

- 只补顶层缺的字段：`Node` 的新字段由 Pydantic 默认值补齐（`note=None` / `collapsed=False` / `style=None` / `pos=None`），不递归改写整棵树。
- 幂等、且不覆盖已有值：已经是 v2 的返回原对象；带未来版本字段的记录也不裁剪。
- 保存时 `model_dump_json()` 自然写出 v2，所以库里的数据是"用到才升级"，没有维护窗口。

**什么时候才需要真正的迁移脚本**：接上 PostgreSQL / SQLAlchemy（`docs/PLAN.md` Q35 顺延到验收后）之后，或者要做**数据清洗**（例如把历史上过长的 `label` 拆成 `label` + `note`）时——那是改数据语义，不是补字段，必须备份 + 可回滚：

- 迁移脚本 `backend/scripts/migrate_v1_v2.py`：读 `mindmaps` 全表 → 逐行迁移 → 写回并 `version + 1` → 输出统计（迁移数 / 跳过数 / 失败 id）。先备份再跑。
- 迁移期间服务只读（维护窗口 5 分钟即可，数据量小）。
- 回滚：保留迁移前 dump，失败则恢复并回退服务镜像 tag。

**回滚约束：v2 写回之后，不能回滚到 v1 契约。** 上面那条"读时补默认值"是单向的——v1 记录读进 v2 没问题，但一旦保存，`model_dump_json()` 就把 v2 全字段写进库（顶层的 `schema_version` / `layout` / `theme` / `relations`，以及每个节点的 `note` / `collapsed` / `style` / `pos`，值是 `null` / `false` 的也照写）。此时把服务退回 v1 契约，读这些记录会撞上 `extra="forbid"` 抛 `ValidationError`，`GET /api/mindmaps/{id}` 直接 500，不会降级成"缺字段"。

实测（把 v2 记录交给 `13cce17` 的 v1 契约解析）：手写的最小 v2 记录（顶层四件 + 根节点 `note`）报 5 个 `extra_forbidden`；库里真正保存过的记录字段更全，报错数是 `4 + 4 × 节点数`（两个节点的样例报 12 个），随树规模增长。

所以这个决定要在**发布前**做，不能等回滚时再想：

- 保守做法：回滚步骤里固定加一步——先备份 `backend/data/mindmaps.db` 再换镜像。库里有 v2 记录时，回滚等于丢这批记录，只能靠备份整库还原。
- 需要保留双向能力时，在写入侧留契约版本开关（能读 v2、只写 v1 的降级模式），代价是要为 `note` / `layout` / `theme` 定义裁剪规则，且裁剪不可逆（用户写过的正文直接消失）。
- 判断点：这次发布只要**有可能回退**，就属于必须提前决定的范围——契约升位、前后端同批上线、验收期演示，都算；纯文档与注释改动不写库，不涉及。

## 5 前端类型生成（已落地 2026-11-10）

整条链路是"后端 → 快照 → 类型 → 断言"，跑一次就能拿到与后端一致的类型：

```powershell
# 1. backend 目录：把 app.openapi() 导出成仓库里的快照
.\.venv\Scripts\python.exe scripts\export_openapi.py

# 2. frontend 目录：从快照生成类型
npm run gen:api
```

- `backend/openapi.json` 与 `frontend/src/api/schema.d.ts` **都提交入库**：一次接口变更的 diff 里能直接看到契约改了什么，不必起服务去抓。
- 快照和生成物各有一道防线：`backend/tests/test_openapi_snapshot.py` 在本地跑 pytest 时核对快照是否过期，CI 的两个 job 再各跑一次"重新生成 + `git diff --exit-code`"。三层都过了，才说明提交的生成物确实来自当前代码。
- **「本地绿」不等于「CI 绿」：快照必须用 CI 装的那个 fastapi 生成**。2026-12-04 的读数：同一份代码在 fastapi 0.142.2 下导出的 `openapi.json` 里，上传接口的 `file` 字段**没有** `format: binary`；而 0.165.x 给 `UploadFile` 补了这个字段（`fastapi._compat.v2._add_swagger_ui_file_format` 的注释写着它是给 Swagger UI 的文件选择器用的）。`requirements.txt` 钉的是 `>=0.115,<0.166`，CI 因此装 0.165.1——于是本机用旧版本导出的快照在 CI 上必红，而本地 pytest 全绿。**判据：先在本地把 fastapi 升到 CI 会装的那个版本，再导出**；`pip show fastapi` 与 CI 日志 `Successfully installed` 那一行对得上，快照才算可信。
- **手写的 `frontend/src/api/types.ts` 保留**，但降级为"读起来省事的镜像"：业务代码继续 import 它，因为它比 `components["schemas"]["MindMapContent-Output"]` 好写；而它与生成结果的一致性由 `frontend/src/api/contract-check.ts` 在 `vue-tsc` 期间断言（键集合必须一样、抹平可空性后形状必须能互相赋值）。只留生成类型的话，`note` 这种"后端有、镜像没声明"的字段会重演被整批丢掉的历史事故；只留手写类型的话，后端加字段没人发现。两者加在一起才闭合。
- 前端额外需要、后端没有的类型（如画布内部节点）放在 `src/canvas/types.ts`，**不得**与契约同名。
- `MindMapOp` / `OpBatch` 不在 OpenAPI 里（走 agent 的 SSE 事件），两端靠仓库根的 `tests/fixtures/mindmap_ops.json` 共用一份用例对齐（`backend/tests/test_ops_contract_sync.py:22` 用 `parents[2]` 定位到它）。

## 6 完整示例

```json
{
  "schema_version": 2,
  "title": "机器学习学习路线",
  "layout": "tree",
  "theme": { "preset": "forest", "accent": "#2f855a", "font": "system", "direction": "right" },
  "root": {
    "id": "root",
    "label": "机器学习",
    "children": [
      {
        "id": "n1",
        "label": "数学基础",
        "collapsed": false,
        "source_refs": [{ "source_id": "src-1", "page": 3, "quote": "线性代数与概率论是前置" }],
        "children": [
          { "id": "n1-1", "label": "线性代数", "children": [] },
          { "id": "n1-2", "label": "概率统计", "children": [] }
        ]
      },
      { "id": "n2", "label": "监督学习", "children": [] }
    ]
  },
  "relations": [
    { "id": "r1", "source": "n1", "target": "n2", "type": "depends",
      "label": "先修", "provenance": "user" }
  ],
  "source_usage": [{ "source_id": "src-1", "kind": "document", "filename": "大纲.pdf", "char_count": 4200 }]
}
```

## 7 演进纪律

- **只加不删**：新增字段必须给默认值，旧数据无需迁移即可读。
- **删/改字段 = breaking**：需双人 review + 迁移脚本 + `schema_version` 升位 + `docs/API.md` 与生成类型同步。
- `extra="forbid"` **保留**：宁可 422 也不让前后端字段悄悄漂移。
- 语义结构（树 + relations）与视图（layout/theme/pos）分离——布局算法不得往 `label` 里塞标记。
