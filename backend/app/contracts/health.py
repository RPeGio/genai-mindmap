"""基础服务的健康检查契约（`GET /api/health`）。

它同时是三件事的出口，所以字段少但都不能省：

  `status`       —— 部署脚本与容器 healthcheck 的判据（200 + `ok`）；
  `version`      —— 页面上那个"域名上跑的是不是刚部署的那份"的徽章；
  `graph_ingest` —— **部署方**开没开图谱入图（`MINDMAP_GRAPH_INGEST`）。

最后一条是界面的"点了有没有用"：用户偏好里那条 `graph_ingest.enabled` 只代表他
自己那一半，部署闸关着时勾它什么都不会发生。这个布尔值原来只活在后端环境变量里，
前端只能把胶囊画成"已开启"——用户看到绿色、等了十几秒、什么也没多出来。
契约里必须有它，否则下一处只会再写一个自己的判据。
"""
from pydantic import BaseModel, ConfigDict


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    version: str
    graph_ingest: bool
