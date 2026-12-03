"""`/api/health` 的响应契约。

**为什么单独建一个模型而不是继续返回裸 dict**：`backend/openapi.json` 是前后端
唯一形状来源，裸 dict 在快照里的 schema 是 `{}`——`npm run gen:api` 于是生成不出
`Health` 类型，前端只能手写一份镜像（`frontend/src/api/client.ts` 里就有一份），
而后端哪天改了字段名，两份东西谁也不会变红。手工镜像与自动生成之间只差一个
`response_model`。
"""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class AsrLocalState(str, Enum):
    """本地语音转写的三态。

    只有三种取值是**有意的**：`off` 与 `missing_dependency` 必须能分开——前者是
    "没开"，后者是"开了但装坏了"，修法完全不同（改环境变量 vs 重装依赖/下模型）。
    把两者并成一个 `not_ready` 会让"装了没生效"重新变成只能翻日志的事。
    """

    off = "off"
    ready = "ready"
    missing_dependency = "missing_dependency"


class Health(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(description="进程存活即 `ok`；不探测数据库与外部服务")
    version: str = Field(description="后端版本号，来自 `app.version`")
    asr_local: AsrLocalState = Field(
        description="本地 ASR：`off` 开关关 / `ready` 依赖与模型都在 / "
                    "`missing_dependency` 开关开但缺东西（日志里带具体缺什么）")
    graph_ingest: bool = Field(
        description="**部署方**开没开图谱入图（`MINDMAP_GRAPH_INGEST`）。"
                    "与用户偏好里的 `graph_ingest.enabled` 是两半：偏好开着、"
                    "这一项是 `false` 时，界面上勾了开关也什么都不会发生。"
                    "界面靠它把那颗开关画成「这台机器没开」而不是「你关掉了」。")
