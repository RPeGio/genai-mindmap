"""翻译的 HTTP 面：检测 / 译文 / 术语表。

## 五条路径，两档权限

| 路径 | 做什么 | 权限 |
|---|---|---|
| `GET  /mindmaps/{id}/languages` | 逐节点语言检测（不落库、不调模型） | 存在即可 |
| `GET  /mindmaps/{id}/translations` | 这张图的译文全貌（含 stale / missing） | 存在即可 |
| `POST /mindmaps/{id}/translations` | 译一次（花钱的那条），译完一次性回执 | `write` |
| `POST /mindmaps/{id}/translations/stream` | 同一件事的**流式**版：每译完一批推一帧 | `write` |
| `GET/PUT /mindmaps/{id}/glossary` | 术语表（整体替换） | 读存在即可 / 写 `write` |

**两条 POST 是同一件工作的两个出口**：分批、折半重试、校验、落库全在
`service._translate_pieces` 里，区别只在"要不要每批回一帧"。留着同步那条不是兼容
包袱——它是"跑批 / 脚本 / 回归"用的形状（一个响应 = 一份回执），而界面走流式那条。

**读共享、写要 `write`**，这一条不是随手定的：它与单图读的口径一致（`GET
/mindmaps/{id}` 不判归属，列表才判），而写译文的语义是"这张图在英文里怎么写"——
它对所有能看到这张图的人生效，是**共享状态**，不是某个人的视图偏好。

**术语表与译文同档**（写要 `write`）：术语表改一次会改变下一次翻译的产出，也就
改变了这张图的英文长什么样。给它更松的档等于让"能读"的人改"所有人都看得到的措辞"。

判据本身一行都不在这里：`repository.may_write` 是 `_access_verdict` 的薄封装，
"权限判据只有一处"这条硬要求照旧成立（见 `repository` 里那一节的开头）。
"""
from __future__ import annotations

import logging
from typing import NoReturn

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.contracts.translate import (
    GlossaryRequest,
    GlossaryView,
    LanguageGuess,
    TargetLang,
    TranslateReport,
    TranslateRequest,
    TranslationView,
)
from app.core.errors import AppError
from app.mindmaps import repository
from app.translate import service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/mindmaps", tags=["多语言翻译"])


def _deployer() -> bool:
    """与 `mindmaps/router.py::_deployer` 同一个判据（这台机器上第一个注册的账号）。

    各写一份而不是共用：那边判"能不能接管无主的历史导图"，这里判"能不能给无主图
    添译文"，两个问题今天答案相同、明天可能不同，合并成一个会让改一处动两处。
    """
    from app.auth import identity as identity_module
    from app.auth import store as auth_store

    user = identity_module.current_user()
    if user is None:
        return False
    first = auth_store.first_user()
    return first is not None and first.id == user.id


def _deny(message: str) -> NoReturn:
    """403 而不是 404：这张图你**看得见**（单图读共享），假装它不存在只会让人以为
    自己的图丢了。与 `mindmaps/router._deny` 同一条理由，文案按这一件重写。"""
    raise AppError(code="map_forbidden", message=message, status=403)


def _require(map_id: str, *, write: bool) -> None:
    """存在 + （要写时）够 `write` 档。两件事一起判，因为它们共用同一个 404。"""
    if repository.get_map(map_id) is None:
        raise HTTPException(status_code=404, detail="导图不存在")
    if not write:
        return
    if not repository.may_write(map_id, allow_unowned=_deployer()):
        _deny("这张导图你没有改的权限，翻译与术语表都算改它的内容。可以让创建者"
              "（或有管理权限的人）在「成员」里把你加成「可写」。")


@router.get("/{map_id}/languages", response_model=list[LanguageGuess])
def list_languages(map_id: str):
    """逐节点的语言检测。**这是"翻译之前先看一眼"的那条路**。

    它不花一分钱：纯码点统计，一千个节点是毫秒级。存在的理由是"检测错了用户要能
    看见"——纯汉字的短标题在中文与日文之间分不开（判据见 `translate/detect.py`），
    而用户点翻译之前，应当能先看到"这条被当成了什么语言"。
    """
    record = repository.get_map(map_id)
    if record is None:
        raise HTTPException(status_code=404, detail="导图不存在")
    return service.guesses(record.content)


@router.get("/{map_id}/translations", response_model=TranslationView)
def get_translations(map_id: str, lang: TargetLang = Query(...)):
    """这张图在某条语向下的译文全貌。`stale` 是**读时算的**，不落库。

    `missing` 一起给：界面要显示的是"还有多少条是中文"，而它自己数不出来——译文表
    里没有的那些节点，正是它手里没有的东西。
    """
    _require(map_id, write=False)
    try:
        return service.view(map_id, lang)
    except LookupError:
        raise HTTPException(status_code=404, detail="导图不存在") from None


@router.post("/{map_id}/translations", response_model=TranslateReport)
async def translate_map(map_id: str, body: TranslateRequest):
    """译一次。**幂等**：没过期的译文不会被重译（`force=true` 才重来一遍）。

    ## 为什么是 `async def`

    `service.translate_map` 里每一次模型调用都是 await 出去的，而读库那几步走
    `asyncio.to_thread`。写成同步函数的话，一次翻译会占住线程池几十秒——而线程池
    与生成本身共享，那会让"同时有人翻译"变成"别人都生成不动"。
    """
    _require(map_id, write=True)
    try:
        return await service.translate_map(map_id, body)
    except LookupError:
        raise HTTPException(status_code=404, detail="导图不存在") from None


@router.post("/{map_id}/translations/stream",
             responses={200: {"content": {"text/event-stream": {}}}})
async def translate_map_stream(map_id: str, body: TranslateRequest):
    """译一次，**边译边推**：每落库一批推一帧 `{seq, type:"batch", items:[…], done, total}`。

    ## 为什么权限在开流之前判

    SSE 一旦开始，HTTP 状态码就固定是 200 了——403 写在流里只会变成一帧前端要自己
    解析的"失败"，而任何一段不解析它的客户端都会把"没有权限"显示成"正在翻译"。
    所以 `_require(write=True)` 必须在 `StreamingResponse` 之前抛（与 `runs/stream`
    对 422 / 429 的处理同一条理由）。

    ## 帧格式

    `data: {json}\n\n`，`type` ∈ `start` / `batch` / `done` / `error`，字段见
    `contracts/translate.py::TranslateFrame`。前端用 `api/client.ts` 的 `postSse`
    读它——与生成流、协作通道同一份切帧实现（不写第二份：两份帧解析器的漂移会
    表现为"同样的网络条件下只有一条流偶发丢帧"）。
    """
    _require(map_id, write=True)
    return StreamingResponse(
        service.stream_map(map_id, body),
        media_type="text/event-stream",
        headers={
            # 与 `mindmaps/router.py::map_events` 同一组头：一条被缓存的 SSE 会让
            # 客户端再也收不到第二帧，而表现是"连上了但不更新"。
            "Cache-Control": "no-cache",
            # nginx 看到它才关掉自己的缓冲（`proxy_buffering off` 是第二道保险）。
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{map_id}/glossary", response_model=GlossaryView)
def get_glossary(map_id: str, lang: TargetLang = Query(...)):
    """这张图这条语向的术语表。空的 `terms` 是合法状态：这张图没有术语表。"""
    _require(map_id, write=False)
    return service.glossary_view(map_id, lang)


@router.put("/{map_id}/glossary", response_model=GlossaryView)
def put_glossary(map_id: str, body: GlossaryRequest):
    """整体替换一条语向的术语表。**空列表是合法请求**，等于清空。

    同步函数（不调模型、只写两张表的几行）：让它与 `get_glossary` 一样跑在线程池里，
    而不是占住事件循环——术语表可能有两百条，逐条 INSERT 是两百次往返。
    """
    _require(map_id, write=True)
    from app.translate import store

    store.replace_glossary(map_id, body.lang, body.terms)
    logger.info("替换术语表：map_id=%s lang=%s 条数=%d", map_id, body.lang, len(body.terms))
    return service.glossary_view(map_id, body.lang)


__all__ = ["router"]
