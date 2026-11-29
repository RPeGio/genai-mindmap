"""导图的 HTTP 面：保存 / 读取 / 版本 / 成员，以及**改动日志的两条读路径**。

改动日志的写入口不在这里单开一个端点——它并进 `POST` / `PUT` 的请求体（见
`contracts.mindmap.SaveRequest` 的注释）。第一次保存之前没有 `map_id`，一个
`POST /mindmaps/{id}/edits` 要么发不出去，要么必须先 create 再补发，于是多出
"内容存了、事件没存"这种半截状态，而统计从此只看见部分改动。

读有两条：`summary` 是这一版的交付物（分布），`edits` 是明细（那 42 条具体是什么）。
没有明细，一个反常的平均值只能连数据库才查得下去。

## 这里的 403 只有一种来源

`repository` 的判据返回 `"missing"` / `"forbidden"`，路由层**只负责翻译**，不判。
翻译也收在一个函数里（`_deny`）：五条路径各写一遍 `if ... 403` 的话，某天改一次文案
就会漏掉一条，而漏掉的那条会变成 500 或者 200。
"""
import logging
from typing import NoReturn

from fastapi import APIRouter, HTTPException, Query, status

from app.auth import identity as identity_module
from app.auth import owner as owner_module
from app.auth import store as auth_store
from app.contracts.edits import EditEventRow, EditHealth, EditSummary
from app.contracts.merge import SaveReceipt
from app.contracts.mindmap import MapRecord, SaveRequest, UpdateRequest
from app.contracts.mindmaps import MapMembers, MemberGrant
from app.core.errors import AppError
from app.mindmaps import edits, repository

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/mindmaps", tags=["导图管理"])


def _deployer() -> bool:
    """当前请求是不是部署方（这台机器上第一个注册的账号）。

    与 `settings/router.py::_deployer` 同一个判据，也同一个理由：不给 `MINDMAP_ADMIN`
    环境变量，因为那会多一种"忘了设 / 设错了"的故障形态，而这台机器上第一个注册的人
    只可能是部署它的人。两处各写一份是因为它们读的是两套不同的东西（那边判"能不能改
    共享配置"，这里判"能不能接管无主的历史导图"），合并成一个公共函数反而会让改一个
    影响另一个。
    """
    user = identity_module.current_user()
    if user is None:
        return False
    first = auth_store.first_user()
    return first is not None and first.id == user.id


def _deny(verdict: str, *, message: str) -> NoReturn:
    """把仓储层的判据结论翻成 HTTP。**这是全文件唯一一处翻 403 的地方。**

    `"missing"` → 404、`"forbidden"` → 403 `map_forbidden`。403 而不是 404 的那条理由
    在五条路径上都一样：**单图读是共享的**（`GET /mindmaps/{id}` 不判归属），所以看见过
    这张图的人说"它不存在"是谎话，而谎话会让他以为自己的图丢了。说清是权限问题，并给出
    唯一可行的下一步。

    "看见过"的来源在列表隔离之后只剩一种：**手里有那个 id**（链接、或者别人发给他的
    导出）。列表不再陈列别人的图，所以 403 泄露的只是"这个 id 对应一张真图"——而 404
    会让拿到链接的人以为图被删了，那是更糟的谎。

    写成一个抛函数的形状（而不是返回状态码）是因为它必须与 `raise` 绑在一起：返回一个
    状态码再由调用方判"要不要抛"，就给了"忘了抛"一个位置，而那一条会静默地继续往下
    执行——在删除那条路径上，那意味着删掉了不该删的图。
    """
    if verdict == "missing":
        raise HTTPException(status_code=404, detail="导图不存在")
    raise AppError(code="map_forbidden", message=message, status=403)


def _record_edits(body: SaveRequest, map_id: str) -> None:
    """内容已经落库之后再写事件。

    顺序不能反：`create_map` 之前没有 `map_id`。而失败方向也是刻意的——事件写不进
    只记 warning（`edits.record` 内部处理），不让用户的保存失败：为了统计丢掉一次
    真实保存，代价方向完全错了。

    `truncated` 只进日志，不落表：往行为事件表里插一条"我截断了"的假事件，会让每个
    统计口径的 `total` 都变脏。它不是丢弃——前端把超出的部分留在队列里等下次保存。

    `parent_id` 从**这次保存的那棵树**算（`edits.parents_of`），不从请求体读一个
    前端算好的值：树是权威，事件是它的描述，描述跟着权威算就不会出现"父 id 指向
    一个不存在的节点"。这也让这一列不需要动契约（`EditEventIn` 是
    `extra="forbid"`，加字段就要重导 `openapi.json` 与 `schema.d.ts`）。
    """
    if body.truncated:
        logger.warning("编辑事件分批：map_id=%s 本次提交 %d 条，另有 %d 条留到下次保存",
                       map_id, len(body.events), body.truncated)
    edits.record(map_id, body.events, parents=edits.parents_of(body.content),
                 owner=owner_module.current_owner())


@router.get("", response_model=list[MapRecord])
def list_maps():
    """**我的历史**：只列当前这个人**能读**的导图。

    "能读"的判据不在这里，在 `repository._access_verdict(need="read")`：创建者、任意档
    的被授权者（`read` / `write` / `manage`）、以及无主历史行上的部署方。所以"B 被加进
    A 的图之后，B 的列表里出现 A 那张"是判据的必然结果，不是这个端点另写的规则。

    这一行在 2026-11 之前是 `repository.list_maps()`——**列全部**。单人部署下那无所谓，
    一旦有登录页，"我的历史"里出现别人的图就是明文的数据问题（真库实测：29 张图里有
    24 张无主 + 5 张别人的游客图，一个游客打开抽屉能看到全部）。

    单图读（`GET /mindmaps/{id}`）**没有跟着收紧**：列表是"陈列"，寻址是"我知道这个
    id"。疏开陈列不等于断开寻址——那是 unlisted 而不是 private，拿到链接的人照样看得见。
    """
    return repository.list_visible_maps(allow_unowned=_deployer())


@router.post("", response_model=MapRecord, status_code=status.HTTP_201_CREATED)
def create_map(body: SaveRequest):
    record = repository.create_map(body.content)
    _record_edits(body, record.id)
    return record


# 跨图的健康检查，**必须排在 `/{map_id}` 系列之前**。理由与下面 `edits/summary`
# 那条注释同源：`/edits/health` 与 `/{map_id}/edits` 都是两个路径段，现在靠第二段
# 是 `health` 还是 `edits` 区分；一旦哪天有人把这里改成 `/{map_id}/health`，顺序就
# 不再是"看不出来但没事"，而是直接串路。放在前面最便宜。
@router.get("/edits/health", response_model=EditHealth)
def edits_health():
    """昨日编辑过的图数 / 昨日保存的图数：**死表探测器**。

    `user_prefs` 有"尚未生效"这种标记，`edit_events` 原本没有——于是"永远是 0 行"
    这种故障能静默存在很久。实测有过 40 分钟：8000 跑着旧代码，前端在发事件、
    后端在丢，而每一张图的 `summary.total` 都是 0，看起来和"没人改过"一模一样。

    跨图而不是按图，是因为"这张表还在工作吗"根本不是某一张图的属性。
    """
    return edits.health()


@router.get("/{map_id}", response_model=MapRecord)
def get_map(map_id: str):
    result = repository.get_map(map_id)
    if result is None:
        raise HTTPException(status_code=404, detail="导图不存在")
    return result


@router.put("/{map_id}", response_model=SaveReceipt)
def update_map(map_id: str, body: UpdateRequest):
    """保存。**三个人生还**：普通覆盖、自动合并、以及合并不了时的 409。

    这一行在第 ③ 环之前是"版本不匹配就 409 让人三选"——那是**人肉合并**：两个人各改
    一处，谁的第二下都会被顶回来，由用户自己判断"哪一处该留"。现在版本不匹配会走
    三方合并（`repository.update_map` 的注释写了三条出口），回执上的 `merge` 说明这次
    合了什么、丢了什么。
    """
    outcome = repository.update_map(map_id, body.version, body.content,
                                    allow_unowned=_deployer())
    if outcome.verdict in ("missing", "forbidden"):
        # 403 而不是 404：这张图你**看得见**（读是共享的），所以假装它不存在只会让人
        # 以为自己的图丢了。文案给出两条真实可行的下一步——**让有权的人加你**（第 ② 环
        # 之后这条第一次成立），或者另存为一份自己的。
        _deny(outcome.verdict, message="这张导图你没有改的权限。可以让创建者（或有管理"
                                       "权限的人）在「成员」里把你加成「可写」，或者用"
                                       "「另存为」新建一份自己的。")
    if outcome.verdict == "conflict":
        # 内容没落库，事件也就无处归属：一起拒。重试一次两者都补上，
        # 不会出现"事件已写、内容被拒"这种统计漂移。
        #
        # 走到这里只有一个原因：**这张图上找不到你基于的那一版**（版本太老，快照已被
        # `KEEP_VERSIONS` 清掉；或者这张图是加快照表之前的老数据），或者合并给不出
        # 合法的树。两种都不猜——界面上那三选（覆盖 / 放弃 / 另存）仍然是最后的答案。
        raise HTTPException(status_code=409, detail="导图已被修改，请重新打开后再保存")
    _record_edits(body, map_id)
    record = repository.get_map(map_id)
    return SaveReceipt(**record.model_dump(), merge=outcome.report)


@router.delete("/{map_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_map(map_id: str):
    """删掉一张导图。**不可恢复**，所以界面必须二次确认（`HistoryDrawer`）。

    为什么现在才有：写手册时实测 `DELETE /api/mindmaps/{id}` 返回 405，而库里有
    24 张图是"试几个主题"留下的。没有删除按钮的列表等于让用户攒垃圾数据，而他
    连自己攒了都不知道——列表里没有任何一处提示"这些删得掉"。

    `write` 成员删不掉：删除要 `manage`。写内容与毁掉整张图是两档——第 ② 环加的是
    "两个人能各改一次"，不是"其中一个人能把它删了"。
    """
    result = repository.delete_map(map_id, allow_unowned=_deployer())
    if result in ("missing", "forbidden"):
        # 403 而不是 404，与 `update_map` 逐字同一条理由：这张图你**看得见**（读是
        # 共享的），所以"假装它不存在"只会让人以为自己的图丢了。
        _deny(result, message="这张导图你没有删的权限。删除只有创建者与「可管理」成员能做；"
                              "想留住它的内容，可以先「导出」或「另存为」一份再离开。")
    # 204 不写 body：删掉的东西没有可回报的形状，返回 `{"deleted": true}` 只会让
    # 前端多一种"成功但字段为假"的可能。


# ---------------------------------------------------------------- 成员（第 ② 环）
#
# 三条端点回答同一句话"**谁能读 / 写 / 管这张图**"。判据在
# `repository._access_verdict`，这里只挑档位：
#
#   GET    /{id}/members            → 存在即可（名单与单图内容同一口径）
#   POST   /{id}/members            → manage （加人 / 改角色，upsert）
#   DELETE /{id}/members/{owner_id} → manage
#
# 为什么这一轮**要有端点**：没有它，成员表只能靠手工 SQL 改，那正是"做了但用户看不到"
# 那一类。三个端点 + 一块最小界面是这一环能被用户感知的全部出口。
#
# `read` 一档**现在有行为差异了**：`GET /mindmaps` 按它过滤（`list_visible_maps`）。
# 而"列成员"不走它——名单与内容同一口径，否则会出现"能打开整张图、看不到谁能改它"。
# 这两条的取舍写在 `repository.list_members` 的 docstring 里，不在这里重复。


@router.get("/{map_id}/members", response_model=MapMembers)
def list_members(map_id: str):
    """这张图上谁能读 / 写 / 管。创建者是 `is_owner=true` 那一项（隐式 `manage`）。"""
    verdict, view = repository.list_members(map_id, allow_unowned=_deployer())
    if view is None:
        _deny(verdict, message="这张导图不存在。")
    return view


# `username` → `user:<id>` 的解析放在这里而不是库层：那是"注册过的账号"这件事，属认证
# 层（`auth.store.find_user`）。库层只认 owner 串，于是它不需要知道用户名怎么归一，
# 也就不会在某天长出第二套用户名规则。
#
# 三种拒绝分开，因为它们要的下一步完全不同：用户名不存在（改名字）、目标是创建者
# （他本来就是 manage）、你不是 manage（找人给你开权限）。
#
# 响应一律是**改完之后的整份成员表**，不是 `{"granted": true}`：界面只有一块成员区，
# 回来就重画；给布尔值会让它紧接着再发一次 GET，而那次 GET 可能读到别人的改动。
@router.post("/{map_id}/members", response_model=MapMembers)
def grant_member(map_id: str, body: MemberGrant):
    """加一个成员，或改他的角色（upsert）。只有创建者与「可管理」成员能调。"""
    user = auth_store.find_user(body.username)
    if user is None:
        raise AppError(code="member_unknown_user",
                       message=f"没有叫「{body.username}」的账号。成员只能授权给已注册的"
                               "用户；让他先注册，再回来加。",
                       status=404)
    result = repository.grant_member(map_id, f"user:{user.id}", body.role,
                                     allow_unowned=_deployer())
    if result == "is_owner":
        # 400 而不是 409：这不是"状态冲突"，是这条请求本身没有意义（创建者是隐式
        # manage，落一行进去会造出第二个真相）。
        raise AppError(code="member_is_owner",
                       message="创建者本来就是「可管理」，不需要再加一次。要换人管这张图，"
                               "该做的是「转让」，那是另一件事。",
                       status=400)
    if result == "bad_role":
        # 契约层的 `Literal` 已经挡了（422），这一支是给"绕过 HTTP 直接调库层"的调用方
        # 留的自证——真走到这里说明有人绕过了契约。
        raise AppError(code="member_bad_role", message="角色只能是 read / write / manage。",
                       status=400)
    if result != "granted":
        _deny(result, message="这张导图你没有管成员的权限。成员只有创建者与「可管理」"
                              "成员能改。")
    verdict, view = repository.list_members(map_id, allow_unowned=_deployer())
    if view is None:  # pragma: no cover - 刚判过 manage，图不可能在这一瞬间消失
        _deny(verdict, message="这张导图不存在。")
    return view


# `member_owner` 是 owner 串（`user:<uuid>`），不是用户名：收回是**移除**一个已知的身份，
# 而列表里已经把它给你了（`MapMember.owner_id`）。按用户名收回要多一次"用户名 → id"的
# 解析，而那个解析在"这个人已经被删号"时给不出答案——那时你仍然应该能把那一行清掉。
@router.delete("/{map_id}/members/{member_owner}", response_model=MapMembers)
def revoke_member(map_id: str, member_owner: str):
    """收回一个人的授权，返回改完之后的成员表。创建者的授权收不掉（要换人请「转让」）。"""
    result = repository.revoke_member(map_id, member_owner, allow_unowned=_deployer())
    if result == "is_owner":
        raise AppError(code="member_is_owner",
                       message="创建者的「可管理」来自这张图归谁，收不掉。要换人管这张图，"
                               "该做的是「转让」。",
                       status=400)
    if result == "absent":
        # 与 `delete_map` 第二次返回 404 同一个取向：重复撤回是调用方弄错了（界面没
        # 刷新），报成成功会让"我撤了他怎么还能改"无从排查。
        raise AppError(code="member_not_found",
                       message="这个人本来就不在成员表里。",
                       status=404)
    if result != "revoked":
        _deny(result, message="这张导图你没有管成员的权限。成员只有创建者与「可管理」"
                              "成员能改。")
    verdict, view = repository.list_members(map_id, allow_unowned=_deployer())
    if view is None:  # pragma: no cover - 刚判过 manage
        _deny(verdict, message="这张导图不存在。")
    return view


# `/{map_id}/edits/summary` 必须排在 `/{map_id}/edits` **之前**：两条路径段数不同，
# 现在的匹配不受顺序影响；把它写对是因为下一个人加 `/{map_id}/edits/xxx` 时不会
# 记得回头调换，而那时 `summary` 会被当成一个 `limit` 值或另一条子路径。
@router.get("/{map_id}/edits/summary", response_model=EditSummary)
def edit_summary(map_id: str):
    """这张图的改动分布。**这一版真正的交付物。**

    404 而不是"空统计"：给一个不存在的 id 查统计是调用方错了，返回一份全零的
    报告会让它以为"这张图没人改过"——那是完全不同的一件事。
    """
    if repository.get_map(map_id) is None:
        raise HTTPException(status_code=404, detail="导图不存在")
    return edits.summary(map_id)


@router.get("/{map_id}/edits", response_model=list[EditEventRow])
def list_edits(
    map_id: str,
    limit: int = Query(default=edits.RECENT_DEFAULT, ge=1, le=edits.RECENT_LIMIT),
):
    """最近的改动明细，新的在前。`limit` 有上限：这是给人读的一屏，不是导出通道。"""
    if repository.get_map(map_id) is None:
        raise HTTPException(status_code=404, detail="导图不存在")
    return edits.recent(map_id, limit)
