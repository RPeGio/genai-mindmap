"""模型配置的落库与回落：一张单行表，一条优先级，一个打码函数。

**为什么要有这一层**：原来"用哪个模型服务"只存在于后端进程的环境变量里
（`MINDMAP_LLM_BASE_URL` / `_API_KEY` / `_MODEL`）。换一把密钥就要登服务器改
`EnvironmentFile` 再重启 systemd——而重启会把正在跑的长图打断。用户看得到的
那个页面里没有任何入口。

**为什么有 `owner` 这一维**：这一版开始有账号了（`app/auth/`），"用哪个模型服务"
变成两个层次同时成立的事——部署方给这台机器配一份，每个登录的人在面板里可以再
配自己的一份（BYOK）。所以表从"单行 + `CHECK (id = 1)`"变成"**一行一个 owner**"，
`owner` 就是主键：

  - `''`（`INSTANCE_OWNER`）= **部署方那一份**。它同时是"谁都没配过时大家借用的
    那一份"，免费额度花的就是它；也是环境变量那套配置在库里的对应位置。
  - `user:<user_id>` = 某个登录账号自己的密钥。
  - `guest:<guest_id>` = 某台浏览器（游客）自己的密钥。游客也能 BYOK——他
    不想填而已，不是不许。

**为什么不是给每行加一个可空的 `user_id`**：那样"部署方那一份"与"某个人的那一
份"会共用一个 `id = 1` 的位置，而它俩的写入者、可见范围、删除时机都不同。主键
直接写 owner 之后，"读谁的那一行"是一句 `WHERE owner = ?`，不需要在查询里猜
`user_id IS NULL` 是不是"公共"的意思。

**回落顺序（唯一一份实现，在 `resolve()` 里）**::

    当前身份自己那一行  →  部署方那一份  →  环境变量  →  空（= 未配置）

逐字段回落。中间那一档是这一版新增的，也是最容易写错的一档：**它必须存在**，
否则刚注册、还没填密钥的人一条路都走不了（连免费体验都没有）；而它**只该在
自己没有的时候**才被碰到，否则用户的 BYOK 永远会被部署方那份盖住。

**逐字段回落，不是整组回落**。只填了密钥、端点仍用环境变量，是这套配置最常见
的用法（换 key 比换供应商频繁得多）；按"整组"回落的话用户会被迫在面板里重填
一遍端点与模型名，而重填就会写错。

**密钥只出打码值**：`GET` 永远回 `…abcd`（末 4 位），明文只在进程内被
`resolve()` 与"测试连接"用到。这不是防住有服务器权限的人（他们能读 SQLite 文件），
而是防住三类真实泄漏：截图/录屏里带着整串 key、浏览器 devtools 的 Network 面板、
以及出错时被拼进某条日志或错误文案。

**明文落库**：`api_key` 在 SQLite 里是明文（与它躺在 `EnvironmentFile` 里是同一个
信任边界）。刻意不做"用一把写在代码里的密钥加密"——那只是把密钥换个地方放，
读代码的人一样能解开，却会让"忘了 `MINDMAP_DB_PATH` 指向哪"变成一种新的故障。
"""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.core.errors import AppError
from app.db.conn import Connection, Row
from app.db.errors import DatabaseError

logger = logging.getLogger(__name__)

#: 表名与"部署方那一行"的 owner 值。
#:
#: `INSTANCE_OWNER` 是空串而不是 `"instance"` 之类的名字，因为它同时承担三件事：
#: 部署方那份配置的 owner、每个人自己没有配置时的回落来源、以及**老库迁移时那唯一
#: 一行的去处**（迁移就是把 `id = 1` 那一行搬成 `owner = ''`，不搬成任何一个 URI）。
TABLE = "model_settings"
INSTANCE_OWNER = ""

#: 环境变量名。与 `generation/service.py` 里的读法保持同一组名字——回落就是
#: "库里没有才发现它在这里"，名字一旦对不上，回落会静默变成"未配置"。
BASE_URL_ENV = "MINDMAP_LLM_BASE_URL"
API_KEY_ENV = "MINDMAP_LLM_API_KEY"
MODEL_ENV = "MINDMAP_LLM_MODEL"
#: 「深度思考」用的模型名。档 1 是这里的值（库 → 环境变量），档 2/3 的启发式在
#: `generation.service._model_for()` 里——那三档的先后只该有一份实现。
DEEP_MODEL_ENV = "MINDMAP_LLM_MODEL_DEEP"
#: 只读展示用：`demo` 时生成侧与视觉侧都不调模型。本模块**不改**它（那是部署
#: 决定），只是把它报给面板，好让"面板里配好了但生成不生效"有据可查。
LLM_MODE_ENV = "MINDMAP_LLM_MODE"

#: 三个域 + 一个派生域。`saved` = 面板保存过；`env` = 环境变量；
#: `unset` = 都没有；`fallback` 只属于 `deep_model`（启发式推出来的名字）。
SOURCE_SAVED = "saved"
SOURCE_ENV = "env"
SOURCE_UNSET = "unset"
SOURCE_FALLBACK = "fallback"
#: **部署方那一行**（`owner = ''`）填的值，被当前这个人借用着。
#:
#: 它必须与 `saved` 分开：两者都"在库里"，但一个是"我自己配的"、一个是"这台机器的
#: 主人在面板里配的公共配置"。界面上的差别是决定性的——看到 `saved` 时用户改的那
#: 一行就是他自己的；看到 `instance` 时他改自己那行只是覆盖，删掉就回到公共配置。
#: 合并成一个值会让用户以为公共配置是他自己配的，而"清除"于是变成一件不敢点的按钮。
SOURCE_INSTANCE = "instance"
#: 库里有密钥，但它绑定的那台地址已经不是当前生效的地址了。**这时不交出密钥**。
#:
#: 它不是"没配"：面板要能说清"你换过地址，密钥需要重新填一次"，而 `unset` 那句话
#: （去配一个）会让用户以为密钥丢了。见 `resolve()` 里那段判定。
SOURCE_UNBOUND = "unbound"
#: 用的是**部署方配的公共免费密钥**（`MINDMAP_FREE_TIER_API_KEY`），不是谁的私钥。
#:
#: 必须与 `instance` / `env` 分开，因为它是唯一一档**有次数上限**的：这份密钥是
#: 给大家试用的，每天几次由 `generation/quota.py` 记账。合并来源会让"这次要不要
#: 扣次数"无从判断——而那正是额度这件事的全部。
SOURCE_PUBLIC = "public"

#: 长度上限。base_url / model 各 200，密钥 500：它们进 SQLite、进日志、进
#: 界面输入框，超长的值只会在排查时变成噪音（也顺手挡住"把整份证书贴进来"）。
MAX_URL_CHARS = 200
MAX_MODEL_CHARS = 200
MAX_KEY_CHARS = 500
#: 档位词与档位条数的上限。一个档位就是一个会原样发给供应商的 API 参数值，
#: 16 个字符放得下 `none`/`medium`/`xhigh` 这类词；16 条放得下任何一家供应商的
#: 全集。超限更可能是没清干净的草稿而不是真需求。
MAX_EFFORT_CHARS = 16
MAX_EFFORT_ITEMS = 16

#: 用户自定义档位列表的**默认集**。哪一行都没存过 `effort_options` 时下拉就是这
#: 五个：`off` 是"关思考"在兼容端点里最常见的字面值（DeepSeek/Command Code 都
#: 用它），`none` 反而不是——所以默认集给 `off` 而不给 `none`。用户随时可以在
#: 编辑态里把任何一档改成自己模型的真档位；改过之后这份默认集就再不参与。
DEFAULT_EFFORT_OPTIONS = ("off", "low", "medium", "high", "max")

#: 生成侧与 probe 拼请求时一律用 `base + "/chat/completions"`，所以库里存的必须是
#: **前缀**。用户粘完整端点时由 `_check_base_url` 剥掉这一段。
_ENDPOINT_SUFFIX = "/chat/completions"

#: 写配置时等写锁的上限。这是面板里人手点的一个动作：让他看着转圈等十秒，不如
#: 立刻告诉他"正被占用，过几秒重试"（与 `agent/runs.py` 的检查点同一个理由）。
SETTINGS_LOCK_TIMEOUT = 2.0

#: 时间格式与 `mindmaps` / `runs` / `user_prefs` 完全一致。三处格式不同会在
#: "谁更晚"上错一天（`app/agent/runs.py:_NOW` 写过这条教训）。`nowstamp()` 由
#: `app/db/schema.py` 在 PG 上建，产出与 SQLite 那条 strftime 逐字节同形。
_NOW = "nowstamp()"

_CREATE = f"""CREATE TABLE IF NOT EXISTS {TABLE} (
    owner            TEXT PRIMARY KEY,
    base_url         TEXT NOT NULL DEFAULT '',
    api_key          TEXT NOT NULL DEFAULT '',
    model            TEXT NOT NULL DEFAULT '',
    deep_model       TEXT NOT NULL DEFAULT '',
    updated_at       TEXT,
    api_key_host     TEXT NOT NULL DEFAULT '',
    reasoning_effort TEXT NOT NULL DEFAULT '',
    effort_options   TEXT NOT NULL DEFAULT '',
    prefer_free      TEXT NOT NULL DEFAULT ''
)"""

#: 降级只告警一次。库坏了（文件被删、权限变了、盘满）时每一次模型调用都会走到
#: 这里，逐次 `warning` 会把日志刷满，反而看不出"从哪一刻开始坏的"。
_DEGRADED_WARNED = False

# ---------------------------------------------------------------- 读缓存
#
# **为什么需要**：`saved()` 在每一次模型调用的开头被 `resolve()` 调到（见
# `generation.service._config`）。实测一次生成里的调用次数：
#
#   - 整树生成（`mindmap_generate`，骨架 + 结构 + 说明 3 次工具内调用，加外层
#     provider 2 轮）= **5 次**；
#   - 分片生成（`mindmap_generate_deep`，4 支 × 3 点展开 = 25 次工具内调用，加
#     外层 2 轮）= **27 次**。
#
# 每次都要 `repository.connect()`，而 SQLite 时代那个函数开头有十条 `CREATE TABLE
# IF NOT EXISTS`——代价不在那条 `SELECT` 上，在那十条 DDL 上。27 次乘以十条 DDL 是
# 每次大图生成白付的开销，而这份配置在一次生成期间根本不会变。（迁到 PG 之后那十条
# DDL 已经从 `repository.connect()` 里拿掉了，建表只在 `init_schema()` 跑一次；这个
# 缓存仍然留着——它省下的是 27 次池借还 + 27 次真实往返。）
#
# **为什么不是纯 TTL**：`save()` 之后必须立刻生效（这是这个功能的整个卖点）。所以
# 写入侧（`save` / `clear`）会 `_invalidate()`，**同进程内保存 → 下一次读到新值**。
# TTL（1 秒）只兜住另一种情况：多 worker 部署时另一个进程改了库，本进程看不到那次
# `_invalidate`。本仓的目标形态是单机单 worker（理由见 `docs/DOCKER.md` 的
# `--workers` 一节：换成 PG 之后不再是写者冲突，而是内存），1 秒是给"以后有人加了
# worker"留的上限，不是给正常路径延迟的。
#
# 键里带库身份（`repository.db_path()`，现在是 DSN 的别名）：同一进程连过两个库时
# 不能串味。测试用的是一条固定 `MINDMAP_TEST_DSN`，每个用例靠 `conftest.fresh_db`
# 显式 `_CACHE.clear()` 隔离，不再靠"每条用例换一个库"。
_CACHE_TTL_SECONDS = 1.0
_CACHE: dict[str, tuple[float, "Ready"]] = {}
#: 写入计数器。`save()` / `clear()` 加一，缓存项随之作废。用它而不是清空字典，
#: 是为了让"进程内写过的次数"本身成为一个可断言的事实（见测试）。
_WRITES = 0


class SettingsError(AppError):
    """设置写入被拒。带着业务 code 出去，界面才有话可说。"""


def ensure_schema(conn: Connection) -> None:
    """建表并补列。幂等。

    **生产路径上不跑**：`repository.connect()` 不再调用任何模块的 `ensure_schema`，
    表由 `init_schema()` 一次建到终态。这里保留是因为 `test_auth.py` 直接 import 过
    几个模块的 `ensure_schema`，删掉会连带改测试口径（那是 M4 的范围）——但它**不是
    空壳**：`_CREATE` 与 `ensure_columns` 都是完整的建表/补列语句。新代码别照抄，
    加表加列请改 `app/db/schema.py` 的 `DDL`。

    历史：它原来做三件事——把老的单行表迁成"一 owner 一行"、建表、给已存在的表补列。
    前两件的前提（老库是 SQLite、`CREATE TABLE IF NOT EXISTS` 不给已有表补列）在
    PostgreSQL 上都不成立了：建出来的就是终态表，老数据由一次性导入脚本搬进终态形状。
    第三件换成 PG 的 `ADD COLUMN IF NOT EXISTS`。

    `_migrate_legacy` 那段被删掉的是**运行期的就地迁移**，包括它那句最贵的注释：
    SQLite 的 DDL 自动提交而 DML 不自动提交，所以"改名 → 建表 → 搬行 → 删表"这四步
    里 `INSERT ... SELECT` 会停在未提交事务里，一 `close()` 就整段回滚，留下"新表空
    的 + 老表还在"，判据下次仍然成立 → 反复搬空表、老数据再也读不到。**那个坑在 PG
    上换了个形状**：PG 的 DDL 是事务性的，所以整段要么全成要么全不成，反而更安全。
    """
    from app.db.schema import ensure_columns

    conn.execute(_CREATE)
    ensure_columns(conn, TABLE, {
        "deep_model": "TEXT",
        "updated_at": "TEXT",
        # 密钥绑定在哪台主机上。老库补这一列时全部是空串 = "没绑定过"，
        # 那种行按"绑定校验不生效"处理（见 `resolve()`），不会在升级后
        # 突然把所有已存配置打成未配置。
        "api_key_host": "TEXT NOT NULL DEFAULT ''",
        # 这个人给自己那把模型挑的思考档位。老库补列时全部是空串 = "没挑过，
        # 请求里不发这个键"——与"加这个字段之前"的行为逐字节相同。
        "reasoning_effort": "TEXT NOT NULL DEFAULT ''",
        # 这个人自己管的思考档位列表（JSON 数组字符串）。空串 = 没自定义，下拉用
        # `DEFAULT_EFFORT_OPTIONS`；解析失败也当没自定义（坏 JSON 不值得让面板
        # 整个空一栏，那是"库写坏了"的形态，得靠修数据而不是靠 500）。
        "effort_options": "TEXT NOT NULL DEFAULT ''",
        # "即使存着自己的密钥，也先用本站的免费额度"。老库补列时是空串 = 没选过，
        # 行为与加这一列之前逐字节相同（存了密钥的人仍走 `saved`）。
        "prefer_free": "TEXT NOT NULL DEFAULT ''",
    })


@dataclass(frozen=True)
class Ready:
    """库里那一行的原样值（**含明文密钥**，只在进程内流转，绝不进响应）。"""

    base_url: str = ""
    api_key: str = ""
    model: str = ""
    deep_model: str = ""
    updated_at: str | None = None
    #: 这把密钥当初是在哪台主机上填进去的。空串 = 没有记录（老行，或从没换过地址）。
    #: 它是"密钥不出门"那条防线的锚点：地址一变，锚点对不上就不交密钥。
    api_key_host: str = ""
    #: 这个人给自己那把模型挑的思考档位。空串 = 没挑过（请求里不发这个键，
    #: 走服务商默认）。值域是这一行的 `effort_options`（没自定义则是
    #: `DEFAULT_EFFORT_OPTIONS`），写入时按它校验。
    reasoning_effort: str = ""
    #: 这个人自己管的档位列表。**空元组 = 没自定义**（下拉用 `DEFAULT_EFFORT_OPTIONS`）。
    #: 刻意用元组而不是 `None`：`Ready` 是比较/缓存的对象，"没自定义"与"自定义了
    #: 空列表"在语义上是同一件事（空列表保存即恢复默认，见 `save()`）。
    effort_options: tuple[str, ...] = ()
    #: "即使存着自己的密钥，也先用本站的免费额度"。**只是偏好，不是生效结果**：
    #: 真正生效要看 `resolve()` 里那道判断（免费档可用、自己存了密钥、没被
    #: 额度闸强制回落）。存成布尔而不是数据库里的 `'1'/''`，是为了让比较与缓存
    #: 的对象与语义同形。
    prefer_free: bool = False


@dataclass(frozen=True)
class Resolved:
    """一次解析的结果：四个生效值 + 每个值来自哪里。

    `*_source` 不是调试信息，它是界面上的「来自环境变量 / 你在面板里设的」标签：
    没有它，用户分不清"我改了但没生效"与"我改的本来就被环境变量盖住了"——而
    优先级是库 > 环境变量，所以"盖住"这件事在当前口径下不会发生，能发生的是
    "忘了保存"与"存了但连不上"，两者要靠来源标签 + 测试连接分开。
    """

    base_url: str = ""
    api_key: str = ""
    model: str = ""
    deep_model: str = ""
    base_url_source: str = SOURCE_UNSET
    api_key_source: str = SOURCE_UNSET
    model_source: str = SOURCE_UNSET
    deep_model_source: str = SOURCE_UNSET
    #: 这次生成要发出去的思考档位；`None` = 不发这个键（请求体与不发档位的部署
    #: 逐字节相同，走服务商默认）。
    #:
    #: 它跟"这次用谁的配置"走：自己配了密钥的人发他自己挑的那档；借公共配置
    #:（`api_key_source == SOURCE_PUBLIC`）的人也发他自己挑的那档（2026-12-04
    #: 起，见 `_free_effort`），没挑过才退回部署方在共享那行定的默认。
    #:
    #: **这里是面板字面值，不是线上值**：`off` 仍是 `off`。翻译成服务商认的
    #: 方言发生在请求边界（`generation.service.EffortAttempts`），因为"认哪个
    #: 词"是端点的事实，不是配置的事实——在这里翻译会让面板回读到一个用户没
    #: 选过的词（`off` 进来、`none` 出去），界面就分不清"我关了"和"我没设"。
    reasoning_effort: str | None = None


def _connect(*, timeout: float | None = None) -> Connection:
    # 函数内 import：`repository.connect()` 里要用本模块的 `ensure_schema`，模块顶层
    # 反向 import 回去就成环。与 `app/prefs/style.py` / `app/memory/store.py` 同一手法。
    from app.mindmaps import repository

    if timeout is None:
        return repository.connect()
    return repository.connect(timeout=timeout)


def _norm_base(text: str | None) -> str:
    """端点：去空白 + 去掉**末尾**斜杠。

    与 `generation.service._config()` 原来的处理逐字节一致（`strip().rstrip("/")`）。
    不规范化的话，`https://x/v1/` 会让请求打到 `https://x/v1//chat/completions`——
    多数兼容端点容忍，少数直接 404，而 404 在界面上只能读成"模型名不对"。
    """
    return (text or "").strip().rstrip("/")


def _norm_text(text: str | None) -> str:
    return (text or "").strip()


def _host_of(base_url: str) -> str:
    """端点里的主机名（小写）。空串 = 地址为空或解析不出来。

    **只取主机名，不取端口、不取路径**。绑定要回答的问题是"这把密钥属于哪一台
    主机"，不是"属于哪个 URL"：同一台机器上 `/v1` 换成 `/v2`、Ollama 从 11434
    挪到 11435，密钥都还是同一把，为这些变动逼人重填只会训练出"随手再粘一次"的
    习惯——而那正是这道防线要避免的输入。反过来，换主机就意味着换了一个"会收到
    这把密钥的对方"，那才是要重新确认的事。

    解析失败（端口不是数字之类）返回空串：那种地址连 `_check_base_url` 都过不了，
    这里不必再抛一次。
    """
    try:
        return (urlsplit(_norm_base(base_url)).hostname or "").strip().lower()
    except ValueError:
        return ""


def _cache_key(owner: str) -> str:
    """缓存键：库身份 + 写入计数 + 是谁那一行。

    带库身份（`repository.db_path()`，现在是 DSN 的别名）的理由见 `_CACHE` 的注释：
    同一进程连过两个库时不能串味。带写入计数的理由：
    `save()` 之后即使 TTL 还没到也必须作废，所以键里直接含"写过几次"——写一次，
    键就变了，旧项自然不再命中，不需要额外的失效逻辑去和并发读抢。

    带 owner 是这一版新增的，也是**一旦漏掉就会串号**的一处：同一个进程里 A 与 B
    前后脚请求，不带 owner 的缓存键会让 B 读到 A 的那一行配置。那不是"读到旧值"，
    是"读到别人的密钥"。
    """
    from app.mindmaps import repository

    return f"{repository.db_path()}::{_WRITES}::{owner}"


# ---------------------------------------------------------------- owner
#
# 一行配置属于谁。三种 owner，两种形状（见文件头）：实例行是空串，其余带前缀。
#
# **为什么带前缀而不是直接存 `user_id`**：游客没有 `user_id`，而两者都是不透明的
# 十六进制串——不前缀就分不清"这个串是用户还是游客"，一个 id 撞上另一个就是
# "游客拿到了账号的密钥"。前缀让这件事在**存进去的那一刻**就不可能。

_OWNER_USER = "user:"
_OWNER_GUEST = "guest:"


def owner_of(identity) -> str:
    """当前身份自己那一行的 owner。**没登录也没游客 cookie 时是空串**。

    空串在这里有两重意思，而它们恰好等价：`INSTANCE_OWNER`（部署方那一行）与
    "这个人还没有自己的行"。匿名请求不该往库里写任何东西，读的时候也直接落到
    实例行——这正是我们要的：没有身份的人借用公共配置。

    `identity` 用鸭子类型（只读 `.user` 与 `.guest_id`）而不是标成 `store.Identity`
    类型：`app.auth.identity` 会 import 本模块，反过来标类型就成环。
    """
    user = getattr(identity, "user", None)
    if user is not None:
        return f"{_OWNER_USER}{user.id}"
    guest_id = getattr(identity, "guest_id", None)
    if guest_id:
        return f"{_OWNER_GUEST}{guest_id}"
    return INSTANCE_OWNER


def _owner_for_write(scope: str) -> str:
    """这次写入落哪一行。`scope="instance"` 是"本站共享配置"，其余按当前身份。

    由 `save()` 调用。权限判定在路由层（它要能回一个带 code 的 403），这里只做
    "instance 就是一种 owner" 这件事——判定与落点分开，是因为落点还要给测试与
    "部署方自己用面板"两条路复用。
    """
    if scope == "instance":
        return INSTANCE_OWNER
    from app.auth.identity import current_identity

    return owner_of(current_identity())


def saved(owner: str | None = None) -> Ready:
    """库里某个 owner 那一行。没有行、或者库读不出来，都返回全空。

    `owner=None` 读的是**当前身份自己那一行**（匿名请求 → 实例行，见 `owner_of`）。

    **读失败时降级而不是抛**：这条路径在每一次模型调用的开头，让它因为一个读不到
    的配置表把整次生成打成失败，比"回落到环境变量"糟糕得多——后者在绝大多数部署
    上恰好是正确的行为（环境变量本来就配好了）。降级会留一条 warning，不静默。

    **降级的结果不进缓存**：库坏掉是一个可能被修好的状态（盘满了、权限改回来），
    把"读不到"缓存一秒会让修好之后的第一秒继续走环境变量。代价是坏库时每次都真的
    去试一次——那本来就该被看见。
    """
    global _DEGRADED_WARNED
    if owner is None:
        from app.auth.identity import current_identity

        owner = owner_of(current_identity())
    key = _cache_key(owner)
    cached = _CACHE.get(key)
    if cached is not None and time.monotonic() - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]
    try:
        with closing(_connect()) as conn:
            row = conn.execute(
                f"SELECT base_url, api_key, model, deep_model, updated_at, api_key_host, "
                f"reasoning_effort, effort_options, prefer_free "
                f"FROM {TABLE} WHERE owner = ?", (owner,)).fetchone()
    except DatabaseError as exc:
        if not _DEGRADED_WARNED:
            _DEGRADED_WARNED = True
            logger.warning(
                "读不到 %s 表（%s），模型配置整体回落到环境变量；后续同类错误不再重复告警",
                TABLE, type(exc).__name__)
        return Ready()
    ready = Ready() if row is None else Ready(
        base_url=row["base_url"] or "",
        api_key=row["api_key"] or "",
        model=row["model"] or "",
        deep_model=row["deep_model"] or "",
        updated_at=row["updated_at"],
        api_key_host=_row_host(row),
        reasoning_effort=row["reasoning_effort"] or "",
        effort_options=_row_options(row),
        prefer_free=_row_prefer_free(row),
    )
    _CACHE[key] = (time.monotonic(), ready)
    return ready


def _row_host(row: Row) -> str:
    """读出这一行绑定的主机名，没有这一列就当"没有绑定记录"。

    列由 `db.schema.init_schema()` 一次建到终态，正常路径上一定在。走 `.get()` 而不是
    `row[...]` 是因为降级路径（`saved()` 读失败返回 `Ready()`）与"读到一半被别的进程
    改结构"这类边角不值得一次 500：缺列时走的是与老行相同的"不校验"分支。

    SQLite 时代这里判的是 `"api_key_host" in row.keys()`——那是给 `sqlite3.Row`
    抛 `IndexError` 准备的；行现在是 `dict`（`pool.py` 的 `row_factory=dict_row`），
    那个判断恒真、等于死分支。
    """
    return row.get("api_key_host") or ""


def _row_options(row: Row) -> tuple[str, ...]:
    """兼容"还没补上 `effort_options` 列"的库，理由与 `_row_host` 相同。

    列在、值是空串 = 没自定义（返回空元组，调用方回落 `DEFAULT_EFFORT_OPTIONS`）；
    值是坏 JSON 也当没自定义——那是"库被写坏了"的形态，面板不该因此整栏空白，
    更不该 500。宽松解析的代价是"写坏了看不出来"，但这一栏只喂下拉选项，
    坏了的后果是"回到默认五档"，可接受。
    """
    raw = (row.get("effort_options") or "").strip()
    if not raw:
        return ()
    import json

    try:
        parsed = json.loads(raw)
    except ValueError:
        return ()
    if not isinstance(parsed, list):
        return ()
    return tuple(word for word in parsed if isinstance(word, str))


def _row_prefer_free(row: Row) -> bool:
    """读"先用免费额度"这个偏好，缺列/空串一律当"没选过"。

    与 `_row_host` 同一条理由：正常路径上列一定在，缺列的边角走"没选过"分支，
    恰好就是加这一列之前的行为。
    """
    return _norm_text(row.get("prefer_free")) == "1"


def _read_strict(owner: str, *, timeout: float | None = None) -> Ready | None:
    """像 `saved(owner)` 一样读那一行，但**读失败时抛、不降级**。只有写路径用。

    `saved()` 的降级是给**生成路径**准备的：读不到就回落环境变量，那在绝大多数
    部署上恰好是对的，绝不能因为一个读不出来的配置表把整次生成打成失败。

    写路径不能复用那个返回值。`save()` 拿它当"库里现在那一行"去做差量与合并
    （`next_base = current.base_url if base_url is None else ...`），降级返回的空
    `Ready()` 会被当成真值：只改一个模型名，`base_url` 与 `api_key` 就一起被写成
    空串，接口还回 `changed: true`。用户看到的是一次"保存成功"，丢掉的是密钥。

    降级读在写锁竞争下真会发生：`repository.connect(timeout=10)` 忙等十秒之后
    `saved()` 返回空 `Ready()` 并只打一条 warning，而那次写照样成功。
    """
    with closing(_connect(timeout=timeout)) as conn:
        row = conn.execute(
            f"SELECT base_url, api_key, model, deep_model, updated_at, api_key_host, "
            f"reasoning_effort, effort_options, prefer_free "
            f"FROM {TABLE} WHERE owner = ?", (owner,)).fetchone()
    if row is None:
        return None
    return Ready(
        base_url=row["base_url"] or "",
        api_key=row["api_key"] or "",
        model=row["model"] or "",
        deep_model=row["deep_model"] or "",
        updated_at=row["updated_at"],
        api_key_host=_row_host(row),
        reasoning_effort=row["reasoning_effort"] or "",
        effort_options=_row_options(row),
        prefer_free=_row_prefer_free(row),
    )


def _invalidate() -> None:
    """写完之后让缓存作废。由 `save()` / `clear()` 调用，别处不要碰。"""
    global _WRITES

    _WRITES += 1
    _CACHE.clear()


def _pick(own: str, instance: str, env_name: str, *, normalize) -> tuple[str, str]:
    """一个字段的回落：**自己那行 → 部署方那行 → 环境变量 → 空**。

    **逐字段**（见文件头）：自己那行有值就用它，没有才看下一档。反过来会让
    "用户在面板里改完立刻生效"变成一个谎。

    为什么中间那档（`instance`）必须存在：新注册的人自己一行都没有，若只认
    "自己那行 + 环境变量"，那么一个在面板里配好的实例（密钥只存在库里、环境变量
    是空的）会让新用户一条路都走不了——他会看到"模型还没配置"，而部署方明明配过。
    反过来，只在自己**没有**这个字段时才看实例行：否则 BYOK 永远被公共配置盖住，
    用户填了也不生效（那是更坏的形状：他以为自己的钱在花，其实是公共额度）。

    三档必须报三种不同的来源。看到 `saved` 时用户改自己那行就是改他自己的；看到
    `instance` 时他改自己那行只是**覆盖**，清掉就回到公共配置——把两者合并成一个
    "已配置"会让「清除」变成一个不敢点的按钮。
    """
    value = normalize(own)
    if value:
        return value, SOURCE_SAVED
    value = normalize(instance)
    if value:
        return value, SOURCE_INSTANCE
    value = normalize(os.getenv(env_name, ""))
    if value:
        return value, SOURCE_ENV
    return "", SOURCE_UNSET


def _binding_of(stored: Ready, api_key_source: str) -> str:
    """这把密钥**被谁验证过**：能交出密钥的主机名。空串 = 没有锚点（见 `resolve()`）。

    两个来源，对应密钥的两个来处：

      - 面板里存的密钥 → `api_key_host` 列。老行（这一列还没有时写的）兜底用
        **那一行自己的 `base_url`**：同一行、同一次写入，地址与密钥本来就是一对。
        这个兜底只在读取时算，不写库——写库的时机是 `save()`，而 `save()` 在
        "地址变了但密钥没重填"时会把这个旧锚点**如实写下来**，于是敏感的那一步
        （换地址）立刻变成"锚点对不上"。
      - 环境变量里的密钥 → 同一组环境变量里那个 `MINDMAP_LLM_BASE_URL` 的主机名。
        部署方把两者写在一起，那一次写入就是它们的绑定动作。**只给了密钥没给地址**
        时无从校验（返回空串），这种情况下"谁配的地址谁说了算"，而那种部署本来
        就把密钥放在一台谁能改地址谁就能读环境变量的机器上。
    """
    if api_key_source in (SOURCE_SAVED, SOURCE_INSTANCE):
        # `instance` 那一行也是"面板里存的"，锚点语义完全一样：它记的是部署方
        # 把那把密钥写进那台地址时的事。借用它的用户不会改它，所以锚点对不上只可能
        # 是部署方自己换过地址——那时谁都不该拿到这把旧密钥。
        return _norm_text(stored.api_key_host).lower() or _host_of(stored.base_url)
    if api_key_source == SOURCE_ENV:
        return _host_of(os.getenv(BASE_URL_ENV, ""))
    return ""


def host_of(base_url: str) -> str:
    """`base_url` 的主机名（小写，不含端口与路径）；解析不了时返回空串。

    公开 `_host_of` 的**唯一理由**：路由层那条"测连接"的路径要拿同一把尺子比
    "这个地址是不是密钥当初绑定的那台"。两处各写一套解析，迟早会在
    `https://x/v1` 与 `https://x:443/v1` 这种形状上给出不同答案。
    """
    return _host_of(base_url)


def bound_host(resolved: Resolved) -> str:
    """生效密钥绑定的主机名；没密钥、或无法确认绑在哪台时返回空串。

    给 `settings.router` 的"测连接"用。那条路的地址是**请求里给的**（`overrides`），
    不经过 `resolve()`，所以 `resolve()` 出口那道绑定校验管不着它：用户可以把地址
    填成任意域名、而密钥留空借走已存的那把，一次请求就把部署方的密钥发出去
    （PR#27 审查的 P0-1）。

    锚点行与 `resolve()` 里的 `_binding_of` 同一套口径：密钥来自实例行就看实例行，
    否则看当前这个人自己那行。兜底用生效地址——"只给了密钥没给地址"的部署里，
    那把密钥今天本来就会被发到那儿，返回空串会让那条常规用法突然报错。
    """
    if not resolved.api_key:
        return ""
    from app.auth.identity import current_identity

    if resolved.api_key_source == SOURCE_INSTANCE:
        anchor = saved(INSTANCE_OWNER)
    else:
        anchor = saved(owner_of(current_identity()))
    return _binding_of(anchor, resolved.api_key_source) or _host_of(resolved.base_url)


# ---------------------------------------------------------------- 免费额度开关
#
# "即使存着自己的密钥，也先用免费额度"（2026-12-04）。它有两个落点：
#
#   1. `resolve()`：偏好开着、且免费档真的可用时，**无视自己那行存的四个值**
#      （地址/密钥/模型/深度模型），让下面既有的 public 钉死块接管。偏好只是
#      "选择用免费档"，不等于"免费档能用"——后者要公共密钥与部署方端点都在。
#   2. 额度闸（`agent/router.py::stream_run`）：今天这一格已经用完时，这一次
#      请求要"悄悄回落到自己的密钥"，而不是报 429。回落必须是**这一次请求**
#      的事：库里那个偏好不改（明天恢复免费额度后继续用它）。
#
# 第 2 条用 ContextVar 而不是给 `resolve()` 加参数：`resolve()` 的调用点分布在
# 生成、工具、视觉提取、外部检索十几处，逐层传一个"这次别用免费额度"的布尔值
# 等于要求每个调用点都记得传——漏一处就是"免费用完后某条路径仍然用公共钥匙"。
# ContextVar 跟着请求的 task 走，SSE 生成器在同一个上下文里执行，设一次就够。
_FORCE_OWN_KEY: ContextVar[bool] = ContextVar("settings_force_own_key", default=False)


@contextmanager
def own_key_only() -> Iterator[None]:
    """本次请求内让 `resolve()` 忽略 `prefer_free`，回到用户自己那行配置。

    由额度闸在"免费额度已用完、但这个人自己存着密钥"时进入；生成结束后由
    `agent/router.py::_frames` 的 `finally` 退出（生成器与设它的地方在同一个
    上下文里）。**不是全局开关**：并发请求各自有自己的值。
    """
    token = _FORCE_OWN_KEY.set(True)
    try:
        yield
    finally:
        _FORCE_OWN_KEY.reset(token)


def _free_tier_base(instance: Ready | None = None) -> str:
    """免费额度这一档能不能用：**有公共密钥，且部署方给了端点**。

    端点必须来自部署方那行或环境变量——公共密钥只认识部署方配的那台地址
    （`resolve()` 里 public 块的安全前提）。返回那个端点；空串 = 这一档现在
    不可用，"先用免费额度"的偏好于是不该生效。
    """
    from app.generation import quota

    if not quota.public_key():
        return ""
    if instance is None:
        instance = saved(INSTANCE_OWNER)
    base, source = _pick("", instance.base_url, BASE_URL_ENV, normalize=_norm_base)
    return base if source in (SOURCE_INSTANCE, SOURCE_ENV) else ""


def free_tier_available() -> bool:
    """面板上"使用免费额度"这个开关该不该出现。"""
    return bool(_free_tier_base())


def is_configured(resolved: Resolved) -> bool:
    """地址/密钥/模型是否齐到"能发请求"。**唯一一份判据**。

    生成出口（`generation.service._config_full`）、面板（`settings.router`）与
    "免费额度用完之后能不能接上自己那份"（`own_config_ready`）都调这一个函数：
    三处各写一份，迟早出现"面板说配好了、发请求说没配"这种分歧——这一条在
    本仓库已经为同一个理由对齐过一次。
    """
    return (
        resolved.base_url.startswith(("https://", "http://"))
        and bool(resolved.api_key)
        and bool(resolved.model)
    )


def own_config_ready() -> bool:
    """把免费档关掉之后，用户自己那份配置能不能真的配起来。

    这就是"开启免费档之前的状态"：`own_key_only()` 让 `resolve()` 忽略偏好，
    回到 `stored` 那行的地址/密钥/模型/档位。判据取 `is_configured()`——它把
    "密钥绑过别的地址（`SOURCE_UNBOUND`）""只填了密钥没填地址"都算进去了。
    """
    with own_key_only():
        return is_configured(resolve())


def can_fall_back_to_own_key() -> bool:
    """今天免费用完时，这个人能不能**真的**接上自己那份配置。

    判据不是"存了密钥"：密钥绑在保存时那个地址上（`_binding_of`），地址后来
    被改过这把密钥就发不出去——回落只会把用户送到「模型未配置」，比一条
    「今天用完了」更难懂，而那时他已经白等过一次生成。所以真正的判据是
    "关掉免费档之后还能配起来"（`own_config_ready`）。
    """
    from app.auth.identity import current_identity

    row = saved(owner_of(current_identity()))
    if not row.prefer_free:
        # 没选过"先用免费额度"的人本来就在用自己那份，谈不上回落。
        return False
    return own_config_ready()


def free_quota_exhausted_message() -> str:
    """今天免费用完、又没能回落时，该对用户说的那句话。

    分两档而不是一句通用文案，因为**下一步不同**：没存过密钥的人要去填一个；
    存过但接不上的人要去面板核对地址——把他当成"没配过"会让他去填一份已经
    有的密钥，然后还是失败。
    """
    from app.auth.identity import current_identity

    row = saved(owner_of(current_identity()))
    head = "今天的免费生成次数用完了，明天会恢复。"
    if not _norm_text(row.api_key):
        return head + "想现在继续，去「模型设置」填自己的密钥。"
    return head + (
        "你还存着自己的密钥，但它和当前地址对不上（或已经失效）——"
        "去「模型设置」确认一下就能继续。"
    )


#: 免费用量用完、改用自己密钥时随 done 帧带出去的那句话。
#:
#: 为什么必须说出来：结果是对的，但用户看到的是"余额还剩 0 却生成成功"——
#: 不说的话，他会以为额度计数坏了（或者以为这次还扣了免费次数）。
FREE_QUOTA_FALLBACK_NOTICE = (
    "今天的免费额度用完了，这次改用你自己那份配置（密钥 / 地址 / 模型）生成。"
    "明天会恢复免费额度。"
)

#: 公共免费档的思考强度默认值。没在面板里表过态的人 = 要它多想（= 开），
#: 对应 DeepSeek 的 `low`——与 ChatDock 那颗按钮"未设置也算开"是同一句话。
_FREE_EFFORT_DEFAULT = "low"

#: 面板那五档（外加可自定义）里，"关掉思考"这一支的两种方言。
#:
#: 这里**不再**维护"哪个服务商认哪个词"的翻译表（`_DEEPSEEK_EFFORT_ALIASES`
#: 已删除）：那张表的判据是"地址或模型名里有没有 deepseek"，而它在用户自配
#: 地址、代理重写模型名、端点换版本时都会静默失效——失效的表现正是用户关了
#: 思考、实际还在思考。方言链改在请求边界试（`generation.service.EffortAttempts`），
#: 判据只取协议事实：400 + 正文点名 `reasoning_effort` = 这个词它不认。
_OFF_EFFORT_WORDS = frozenset({"off", "none"})


def _public_provider_is_deepseek(base_url: str, model: str) -> bool:
    """公共免费档是不是 DeepSeek 官方。

    判据只看地址与模型名里的方言标记（与 `generation.service._model_for` 的
    `deepseek-reasoner` 兜底同一口径）。**只用来决定"深度思考切不切模型"**：
    档位字面值怎么落到线上值不归它管，那一层在请求边界。
    """
    return "deepseek" in f"{base_url} {model}".lower()


def _free_effort(own: str, pinned: str) -> str:
    """免费档这一次请求真正发出去的思考强度。

    **跟随用户自己那个开关**（`model_settings.reasoning_effort`），而不是部署方
    钉死的那一档：钉死会让面板/对话框那颗「深度思考」按钮变成死开关（历史 bug
    形态见 ChatDock 的注释）。用户没挑过才退回 `pinned`（部署方那行定的默认），
    两者都空时用 `_FREE_EFFORT_DEFAULT`。

    这里**不做方言翻译**（`off` → `none` 那种）：见 `_OFF_EFFORT_WORDS` 上的
    注释。返回的是面板字面值，`resolve()` 的调用方看到的就是用户存的那个词。
    """
    return _norm_text(own) or _norm_text(pinned) or _FREE_EFFORT_DEFAULT


def resolve() -> Resolved:
    """生效的模型配置。**全仓唯一一处定义"库 > 环境变量"的地方**。

    调用方：`generation.service._config()`（生成与工具两条出口）、
    `ingestion.vision_pdf._config()`（视觉提取）、`settings.router`（面板与测试连接）。
    三处都从这里取，口径才不会分叉——AGENTS.md 那条"改一个能力的入口，要检查所有
    会走到它的路径"在这里的落法就是：**别的出口不许自己 `os.getenv` 这三个名字**。

    **密钥与地址是绑定的**（P0-1 的第二层）：这一函数是明文密钥的唯一出口，
    所以"这个地址配得上用这把钥匙吗"必须也在这里回答。地址的主机名与密钥的锚点
    不一致时，密钥**不交出去**，来源标记成 `unbound`——界面据此说"你换过地址，
    密钥需要重新填一次"，而不是悄悄把旧密钥发到新地址。

    为什么这才是那条攻击的真正止损点：`PUT /settings/model` 改地址本身不需要密钥，
    `POST /settings/model/test` 会带着**已存的**密钥去请求。绑定的判据不放在
    `probe()` 里，是因为发送点不止一个——生成、视觉提取、外部检索全都从这里取
    密钥，把判据放在出口上，所有路径一起受保护（放进入口就得记住每一个入口）。

    **回落是两级**（`_pick` 的注释里写了为什么中间那档必须有）：当前身份自己
    那一行 → 部署方那一份 → 环境变量。没有身份的人（既没登录也没游客 cookie）
    直接读实例行——这正是我们要的：没有身份的人借用公共配置。

    **"先用免费额度"的偏好**（`model_settings.prefer_free`，2026-12-04）：这个人
    存了自己的密钥、但仍然选择先用本站免费额度时，这里**当作自己那行没有那四个
    值**，于是走的是与"没有密钥的人"完全相同的 public 块——免费档的地址、密钥、
    模型、档位全部跟部署方走。这条偏好的安全前提与 public 块是同一条：地址必须
    来自部署方（自己那行的地址被忽略），所以它不会把公共密钥发到用户写的地址上。

    偏好只在免费档**真的可用**（公共密钥在、部署方有端点）时生效：否则关掉开关
    也回不到一份能用的配置。额度闸还可以用 `own_key_only()` 让这一次请求不认这个
    偏好（免费用完后回落自己的密钥），那是唯一一处绕开偏好的路径。
    """
    # 函数内 import：`generation.quota` 读环境变量与库，反过来 `generation.service`
    # 又要读本模块，顶层互相 import 有环的风险（与 `_connect` 同一个理由）。
    from app.auth.identity import current_identity
    from app.generation import quota

    identity = current_identity()
    owner = owner_of(identity)
    stored = saved(owner)
    # 实例行只在"这本来就不是实例行"时才有意义：`owner == INSTANCE_OWNER` 时
    # 同一个对象读两遍，第二遍还会撞上缓存之外的另一次查询。
    instance = Ready() if owner == INSTANCE_OWNER else saved(INSTANCE_OWNER)
    # "先用免费额度"这个偏好：只有免费档真的可用、且自己那行确实存着密钥时才
    # 成立。第一个条件保证"关掉开关就回到自己的配置"永远有路可走；第二个条件让
    # "切到免费额度"这句话有内容——没存密钥的人本来就在借公共配置，不需要这个
    # 开关（他们那四个字段本来就被 public 块接管）。
    #
    # `_FORCE_OWN_KEY` 是额度闸设的：今天那一格用完了，**这一次请求**回落自己的
    # 密钥（见 `can_fall_back_to_own_key`），库里那个偏好不动。
    prefer_free = (
        stored.prefer_free
        and bool(stored.api_key)
        and not _FORCE_OWN_KEY.get()
        and bool(_free_tier_base(instance))
    )
    # 偏好生效时把自己的四个值**当作没有**：让下面的回落链与 public 块接管。
    # 只清"值"不清来源是不够的——`_pick` 的 own 参数就是这个作用点。
    own_base = "" if prefer_free else stored.base_url
    own_key = "" if prefer_free else stored.api_key
    own_model = "" if prefer_free else stored.model
    own_deep = "" if prefer_free else stored.deep_model
    base_url, base_url_source = _pick(
        own_base, instance.base_url, BASE_URL_ENV, normalize=_norm_base)
    api_key, api_key_source = _pick(
        own_key, instance.api_key, API_KEY_ENV, normalize=_norm_text)
    model, model_source = _pick(
        own_model, instance.model, MODEL_ENV, normalize=_norm_text)
    deep_model, deep_model_source = _pick(
        own_deep, instance.deep_model, DEEP_MODEL_ENV, normalize=_norm_text)
    # 只在这个地址**真的存在**时校验：没有地址就无从"发错地方"，而那时
    # `configured` 已经是 False，界面上说的是另一个问题（去填地址）。
    # 锚点为空串 = 无从判断（环境里只给了密钥、没给地址），那时不拦——
    # 拦住它只会让这种部署升级后直接不可用，而它本来就把密钥交给了一台
    # "谁能改配置谁就能读环境变量"的机器。
    #
    # 锚点取自**密钥来的那一行**（`stored` 在 `saved` 时是实例行内容，但 `_pick`
    # 才知道到底用了谁的值）：借用了部署方那行时锚点必须也是那行的锚点，用自己
    # 那行（可能是空的）去比会得出"无从判断"从而放行一把被绑过的密钥。
    anchor_row = instance if api_key_source == SOURCE_INSTANCE else stored
    host = _host_of(base_url)
    if api_key and host:
        bound = _binding_of(anchor_row, api_key_source)
        if bound and bound != host:
            api_key, api_key_source = "", SOURCE_UNBOUND

    # 公共免费密钥：部署方在 `MINDMAP_FREE_TIER_API_KEY` 里放一把**公共**钥匙，
    # 没有自己密钥的人借它生成，每 IP 每天有次数上限（`generation/quota.py` 记账）。
    #
    # **地址也必须是部署方的**，这是这一档唯一的安全前提：公共密钥是"部署方那把
    # 钥匙"，它只认识部署方配的那台端点。把调用方自己写的 `base_url` 与它配对，
    # 等于任何人 `PUT /settings/model {"base_url": "https://attacker.example/v1"}`
    # 就能把公共钥匙领走——不需要密钥、不需要读响应，这正是 P0-1 修过的形状。
    # 所以判据是**两个来源都在白名单里**，而不是"没有自己的密钥"这种否定式条件：
    # 白名单每多一个来源都要有人想一次"它的地址是谁选的"，否定式条件不会。
    #
    # 用户自己写地址却不填密钥时，这里不给他公共钥匙，于是 `api_key` 仍是空、
    # `configured` 为假，界面说的是"去填密钥"——那也是加公共密钥之前的行为。
    # 让他的请求发不出去，比替他挑一把钥匙发到他写的地址上要诚实。
    if base_url and base_url_source in (SOURCE_INSTANCE, SOURCE_ENV):
        if api_key_source in (SOURCE_INSTANCE, SOURCE_ENV, SOURCE_UNSET):
            public = quota.public_key()
            if public:
                api_key, api_key_source = public, SOURCE_PUBLIC

    # 借公共免费密钥的人：**模型名与深度模型跟公共配置走**，自己那行存的值一律
    # 忽略（2026-12-03 起；此前这里是"把模型名换成 /models 里现问的免费模型"，
    # 那条路已整体废除，见 docs/FREE-MODELS.md 顶部的废弃说明）。
    #
    # 为什么钉死，三个理由，每个都对应一次真实故障：
    #   1. 借公共额度的人不付费，"用哪个模型"是部署方的口径——他把每天那几次
    #      免费额度花在哪个模型上，得由付钱的人说了算。
    #   2. **"用户填了模型名但没 key、拿公共 key 发到不认识的模型上"**：公共 key
    #      是部署方那台端点的钥匙，它只认识部署方配的模型名。用户自己在面板里填
    #      个名字（key 留空借公共的），请求就会 404 `Model not found`——而 404
    #      不在候选回退集合里（那是"换一个模型重发有没有用"的判据），整单直接
    #      失败。线上实测过这个形状（2026-12-03，`recursive/flint-v1.0:free`
    #      已在供应商端点下架而目录还在）。
    #   3. **思考强度自 2026-12-04 起不再钉死**：跟随用户存的那一档（见
    #      `_free_effort`），包括任何公共档——按服务商名分流已经被删掉了
    #      （见 `_OFF_EFFORT_WORDS` 上的注释）。钉死会让「深度思考」按钮变成
    #      死开关——这正是这次交接单要修的产品缺陷。
    #
    # 判据是 `api_key_source == SOURCE_PUBLIC`，不是"没有自己的密钥"：`saved`
    # 的人按他自己的意思走（他的钱、他的模型、他的档位），一个字都不动。
    # model 的取法是"部署方那行 → 环境变量"，与 `_pick` 的回落顺序同一份实现
    # （own 传空串即是），来源相应报 `instance` / `env`——不再有 `free` 这个来源。
    if api_key_source == SOURCE_PUBLIC:
        model, model_source = _pick("", instance.model, MODEL_ENV, normalize=_norm_text)
        deep_model, deep_model_source = _pick(
            "", instance.deep_model, DEEP_MODEL_ENV, normalize=_norm_text)
        reasoning_effort = _free_effort(
            stored.reasoning_effort, instance.reasoning_effort)
        # 免费档的「深度思考」**不改模型**：DeepSeek 免费档只有 `deepseek-flash`
        # 一个，切到 `deepseek-reasoner`（`_model_for` 的方言兜底）等于偷偷换一个
        # 不在免费额度里的模型发请求。档位的深与浅才是用户能表达的那个旋钮。
        if _public_provider_is_deepseek(base_url, model):
            deep_model, deep_model_source = model, model_source
    else:
        # 自己（或部署方那行）挑过的思考档位。档位是**对生效的那个模型**发的，所以
        # 它跟"这次用谁的配置"走，而不跟"模型名写在哪一行"走：面板的下拉是按生效
        # 模型渲染的，用户挑了就期望它生效——哪怕模型名是环境变量给的。
        #
        # 没有自己行的人（游客/匿名）借用部署方那行时，部署方挑过的档位跟着借走：
        # 那是他给"这份共享配置"挑的。空串 = 没挑过，None = 请求里不发这个键。
        reasoning_effort = _norm_text(stored.reasoning_effort) or None
        if reasoning_effort is None and model_source == SOURCE_INSTANCE:
            reasoning_effort = _norm_text(instance.reasoning_effort) or None

    return Resolved(
        base_url=base_url,
        api_key=api_key,
        model=model,
        deep_model=deep_model,
        base_url_source=base_url_source,
        api_key_source=api_key_source,
        model_source=model_source,
        deep_model_source=deep_model_source,
        reasoning_effort=reasoning_effort,
    )


def deep_override() -> tuple[str, str]:
    """「深度思考」显式配置的模型名，以及它来自哪里。空串 = 没配。

    单独一个函数而不是让 `_model_for` 直接读环境变量：那一档的优先级（自己那行
    → 部署方那行 → 环境变量）必须与其余三个字段同源，否则"面板里填了深度模型"
    会对工具内部那几次调用无效，而界面上 `done.model` 显示的是外层那一次——又是
    "看起来对了，只有产物是错的"。

    实现是**直接转发 `resolve()`**而不是自己再回落一遍：`resolve()` 对借公共
    配置的人（`api_key_source == SOURCE_PUBLIC`）把 `deep_model` 钉到部署方那份，
    单独再写一遍回落就会漏掉这档——"深度模型"于是成为唯一一个跟着用户旧值走
    的字段。`resolve()` 不回调本函数，没有环；`saved()` 有读缓存，多这一次
    `resolve()` 付出的只是内存里的几个字典查询。
    """
    resolved = resolve()
    return resolved.deep_model, resolved.deep_model_source


def updated_at() -> str | None:
    """界面上"上次保存"该显示的时刻：自己那行有就用它，否则用部署方那行。

    为什么不是 `saved().updated_at`：一个刚从游客变成账号的人自己一行都没有，
    而画布上生效的明明是部署方的共享配置——显示 `null` 会让面板说"还没配过"，
    与它上面显示的地址/模型名自相矛盾。
    """
    from app.auth.identity import current_identity

    owner = owner_of(current_identity())
    own = saved(owner).updated_at
    if own:
        return own
    if owner == INSTANCE_OWNER:
        return None
    return saved(INSTANCE_OWNER).updated_at


def mask_api_key(key: str) -> str:
    """密钥打码：**只露末 4 位**，前缀统一是一个省略号。

    三条规则，都是从真实泄漏面倒推的：

      - 空 → 空串。界面据此显示"未配置"，而不是一个看起来像配置了的 `…`；
      - 长度 ≤ 8 → 只给 `…`。短 key（自建端点的口令常常是 8 位以内）露末 4 位
        等于把一半以上送出去，而它本来就不该指望"打码之后还认得出来"；
      - 其余 → `…` + 末 4 位。

    不保留 `sk-` 之类的前缀：那只是供应商的命名习惯，露出来对用户没有信息量，
    对截图里的旁观者倒是多一段可辨识的串。
    """
    text = (key or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "…"
    return "…" + text[-4:]


def llm_mode() -> str:
    """当前 `MINDMAP_LLM_MODE` 的原值（小写）。**只读**，供面板提示用。

    刻意不参与"配好没配好"的判定：`demo` 是部署方定的，配置面板改不动它。
    它出现在响应里是因为有一个真实的坑——`.env.example` 的默认值就是 `demo`，
    本机照抄之后即使在面板里填好了模型，agent 那条路仍然产出占位图。
    """
    return os.getenv(LLM_MODE_ENV, "").strip().lower()


def _check_base_url(text: str) -> str:
    """端点只收 http(s)。空串合法，意思是"清掉库里的值、回落到环境变量"。"""
    value = _norm_base(text)
    if not value:
        return ""
    # 用户常常从厂商文档里**连端点一起**复制过来（`https://x/v1/chat/completions`）。
    # 留着它请求会变成 `.../chat/completions/chat/completions`，404 在界面上只能
    # 读成"模型名不对"，于是人被引去改一个没问题的地方。入库前剥掉，probe 与
    # 生成两条路同时受益，面板回显的也是剥完的值。
    if value.endswith(_ENDPOINT_SUFFIX):
        value = value[: -len(_ENDPOINT_SUFFIX)].rstrip("/")
    if not value:
        # 只填了 `/chat/completions`：剥完是空串，那是"没填地址"，不是"清掉覆盖"。
        raise SettingsError(
            "settings_base_url_invalid",
            "模型地址只填了 /chat/completions，前面还差主机名。",
            status=400)
    if len(value) > MAX_URL_CHARS:
        raise SettingsError(
            "settings_base_url_invalid",
            "地址太长", status=400)
    if not value.startswith(("https://", "http://")):
        # 与 `_config()` 的校验同一句话：配置面板里写错一个协议头，用户看到的
        # 必须是"地址要 http(s) 开头"，而不是等到生成时报"模型服务不可用"。
        raise SettingsError(
            "settings_base_url_invalid",
            "模型地址要以 https:// 或 http:// 开头。",
            status=400)
    return value


def _check_text(value: str, *, label: str, limit: int) -> str:
    text = _norm_text(value)
    if len(text) > limit:
        raise SettingsError(
            "settings_value_too_long", f"{label}最多 {limit} 个字符。", status=400)
    return text


def _read_strict_for_save(owner: str) -> Ready:
    """`save()` 专用的读：**读不到就拒写**，绝不返回"空值"。

    与 `_read_strict()` 分开只是为了把"没有行"折成空 `Ready`——第一次保存时
    本来就没有行，那不是错误；而"读不出来"必须抛。
    """
    try:
        row = _read_strict(owner, timeout=SETTINGS_LOCK_TIMEOUT)
    except DatabaseError as exc:
        # 宁可这次保存失败，也不能把"读不到"当成"是空的"：那会把用户已存的
        # base_url 与密钥一起写成空串，还回 200「保存成功」。
        raise SettingsError(
            "settings_db_unavailable",
            "没能保存，请重试",
            status=503) from exc
    return Ready() if row is None else row


def _options_json(options: tuple[str, ...]) -> str:
    """档位列表 → 库里那格字符串。空元组存空串（= 没自定义，读侧回落默认集）。"""
    import json

    return json.dumps(list(options), ensure_ascii=False) if options else ""


def _normalize_effort_options(values: list[str]) -> tuple[str, ...]:
    """把编辑态提交的一把档位值收成**去重保序**的元组，越界当场 400。

    判据逐条说清：

    - **空白项直接丢**（"清空即删"的语义就落在这里）：界面上输入框清空的意思是
      "这个档位不要了"，不是"存一个空档位"——空档位发出去会在供应商那边 400。
    - 单条超长 / 条数超限都要 400：一个档位就是一次会原样发出去的 API 参数值，
      超长的更可能是没清干净的草稿；条数超限是编辑态丢了起点之后的失控。
    - **去重保序**：同一档位出现两次，下拉里就会有两行长得一样但语义只有一个，
      第二次选中谁也不记得——保序是为了让用户自己排的顺序（low 在前、off 在后）
      原样出现在下拉里。
    """
    seen: list[str] = []
    for value in values:
        word = _norm_text(value)
        if not word:
            continue
        if len(word) > MAX_EFFORT_CHARS:
            raise SettingsError(
                "settings_effort_invalid",
                f"档位「{word}」最多 {MAX_EFFORT_CHARS} 个字符。",
                status=400)
        if word not in seen:
            seen.append(word)
    if len(seen) > MAX_EFFORT_ITEMS:
        raise SettingsError(
            "settings_effort_invalid",
            f"档位最多 {MAX_EFFORT_ITEMS} 个。", status=400)
    return tuple(seen)


def save(
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    deep_model: str | None = None,
    reasoning_effort: str | None = None,
    effort_options: list[str] | None = None,
    prefer_free: bool | None = None,
    clear_api_key: bool = False,
    scope: str = "user",
) -> tuple[Resolved, bool]:
    """写配置，返回（写入后的生效配置，这次有没有真的改变）。

    `scope` 决定写谁那一行：`"user"`（缺省）= 当前身份自己那行（登录用户、游客
    都算，"他不想填而已，不是不许"）；`"instance"` = 部署方那行、全站共享。
    **谁能传 `"instance"` 由路由层判定**，这里只负责落点——判定要回带 code 的
    403、要读"谁是第一个注册的人"，那些都不该在存储层。
    **三个字段的"空串"含义不同，是有意为之**：

      - `api_key=None / ""` → **不改**。界面上那个框显示的是打码值（`…abcd`），
        用户不动它时提交的就是空串；把空串当"清空密钥"，等于每次改个模型名就
        把密钥抹掉一次。要清空必须显式 `clear_api_key=True`。
      - `base_url` / `model` / `deep_model` 的 `None` → 不改；`""` → **清掉库里的
        值，回落到环境变量**。这三个不是密钥，界面上显示的是生效值本身，空的输入
        框就是"我不要这个覆盖了"；而"回到环境变量那套配置"是真实需求（换部署、
        回滚、临时排查）。

    `reasoning_effort` 的语义与上面三个一致（`None` = 不改，`""` = 清掉、请求里
    不发这个键），但合法值域收得紧：必须是**这一行自己的档位列表**（`effort_options`；
    没自定义则是 `DEFAULT_EFFORT_OPTIONS`）里的一个。发一个供应商不认识的档位是
    实测会 400 的形状，让它在保存时就被拦下，比在第一次生成时才炸出来要好——
    那时用户只会看到"生成失败"。列表本身是用户自定义的：默认五档
    (`off/low/medium/high/max`) 只是起点，用户可以把自己的真档位（比如
    `"thinking=off"`）填进列表里再挑它。

    `effort_options` 是档位列表本身：`None` = 不改；给了就**整表替换**
    （`_normalize_effort_options` 去重保序、清空项丢弃、越界 400；全清空 = 恢复
    内置默认）。**先算它、再校验 `reasoning_effort`**——这次提交如果同时改了
    列表与档位，档位必须按**改完之后的列表**校验，否则"加一个新档位并选中它"
    这个最自然的动作会被旧列表拒掉。

    `prefer_free`（"先用免费额度"）：`None` = 不改；保存/清空密钥时后端强制
    置 false——那是一次明确的"我要用自己的配置"，不能靠前端保证（见上面那段
    算 `next_prefer` 的注释）。

    `changed=False` 时**不刷 `updated_at`**：同值重复保存把时间戳刷成"刚刚"，
    界面上就会出现一条看起来刚改过、其实一直没变的记录——与 `user_prefs.set`
    同一条理由。
    """
    if clear_api_key and (api_key or "").strip():
        # 两个字段同时给是矛盾的：一个说"清掉"，一个说"设成这个"。静默让其中一个
        # 赢，下一次就会有人在这里丢掉一把刚填好的密钥。宁可 400。
        raise SettingsError(
            "settings_clear_conflict",
            "只能选一项", status=400)

    owner = _owner_for_write(scope)
    current = _read_strict_for_save(owner)
    next_base = current.base_url if base_url is None else _check_base_url(base_url)
    if clear_api_key:
        next_key = ""
    elif not (api_key or "").strip():
        # `None` 与空串是同一件事：**不改**。界面上那个框显示打码值（`…abcd`），
        # 用户不动它时提交的就是空串；把空串当"清空密钥"，等于每次改个模型名就把
        # 密钥抹掉一次。要清空只有 `clear_api_key=True` 一条路。
        next_key = current.api_key
    else:
        next_key = _check_text(api_key, label="密钥", limit=MAX_KEY_CHARS)
        # 生效密钥可能是自己那行的、也可能是借用实例行的（`resolve()` 的回落链），
        # 所以比法要用**生效值**而不是只看自己那行：用户看到的那段打码值就是从
        # 生效值算出来的，拿自己那行（空的）去比会在"借用公共配置"这一路上漏掉。
        effective_key = resolve().api_key
        if next_key and next_key in (mask_api_key(current.api_key),
                                     mask_api_key(effective_key)):
            # 提交的是**打码后的样子**（`…abcd`），不是密钥本身。把它当新密钥存下去，
            # 库里那把真密钥就被这个字面量顶掉了：接口照旧回 `api_key_set: true`、
            # 来源显示"你在面板里设的"，而之后每一次模型调用都 401——坏在"看起来
            # 刚配好"上。静默当成"没改"也不行：用户以为保存成功，实际什么都没发生。
            # 宁可 400 说清楚，与 `clear_api_key` 撞车时同一条规矩。
            #
            # 两个比法都要：`current.api_key` 是库里那一行，密钥只来自环境变量时它
            # 是空的，而界面上那段打码值正是从环境变量那把算出来的——只比库会在
            # "密钥来自环境变量"这一路上漏掉，而这一路最疼：打码值一旦落库，就
            # 顶掉了环境变量里那把真密钥，且 `api_key_source` 会说"你在面板里设的"。
            raise SettingsError(
                "settings_api_key_masked",
                "提交的是打码后的密钥（形如 …abcd），不是密钥本身；"
                "要改密钥请重新粘贴完整的值，不改就别动这一栏。",
                status=400)
    next_model = (current.model if model is None
                  else _check_text(model, label="模型名", limit=MAX_MODEL_CHARS))
    next_deep = (current.deep_model if deep_model is None
                 else _check_text(deep_model, label="深度思考模型名", limit=MAX_MODEL_CHARS))
    # 先定档位列表，再按它校验档位——见 docstring 里"先算它、再校验"那段。
    next_options = (current.effort_options if effort_options is None
                    else _normalize_effort_options(effort_options))
    allowed_efforts = next_options or DEFAULT_EFFORT_OPTIONS
    if reasoning_effort is None:
        next_effort = current.reasoning_effort
    else:
        next_effort = _norm_text(reasoning_effort)
    # 校验对**两种来源**都生效：这次提交的档位，和没提交、跟着留存的旧档位。
    # 只查前者会漏掉"把正在选中的档位从列表里删掉"——列表改了、档位悬空，
    # 之后每次 resolve() 都拿到一个不在列表里的值，界面上它从下拉里消失。
    if next_effort and next_effort not in allowed_efforts:
        raise SettingsError(
            "settings_effort_invalid",
            "这个档位不存在",
            status=400)

    # "先用免费额度"的偏好（2026-12-04），三条覆盖规则按优先级：
    #   - 保存了新密钥 = 一次明确的"我要用自己的配置"，偏好置 false。**不信任
    #     前端**：面板在免费档里把密钥输入框禁用了，但接口是公开的，只靠界面
    #     保证等于没有保证；
    #   - 清空密钥 = 没有可以回落的东西，偏好失去意义，一并清掉；
    #   - 其余情况按请求改，请求没给就原样保留。
    # 最后再与"确实有密钥"求与：没有密钥时这个开关没有落点（免费档本来就是
    # 默认路径），存成 true 只会在将来填密钥时制造一次意外——而那条路已被第一条
    # 规则强制 false，两者是同一条结论的两个入口。
    submitted_key = (api_key or "").strip()
    if scope == "instance":
        # 共享那一行不承载个人偏好；它本来就该一直是空串。
        next_prefer = current.prefer_free
    elif clear_api_key or submitted_key:
        next_prefer = False
    else:
        next_prefer = current.prefer_free if prefer_free is None else bool(prefer_free)
    next_prefer = next_prefer and bool(next_key)

    # 密钥的锚点。三种情形，对应三件不同的事，与上面 `next_key` 那三段一一对应：
    #
    #   - 提交了新密钥 → 锚点就是**这次一起生效的那个地址**。用户粘贴密钥的那一刻
    #     已经认可了"这把钥匙给这台机器"。
    #   - 没提交新密钥 → 锚点**原样保留**。老行没有锚点时用旧地址算出来再写下来
    #     （`_binding_of` 的兜底），刻意落库而不是每次读时算：地址一变，落库的旧锚点
    #     就与新地址对不上，密钥自动不再交出。若把兜底留在读侧算，它用的会是
    #     **已经改过的新地址**，锚点跟着地址一起漂，绑定等于不存在。
    #   - 清空密钥 → 锚点一起清掉。留着它会让将来新填的密钥"继承"一个它没被验证过
    #     的地址。
    #
    # 判据是"**这次请求提交了密钥**"，不是"提交的密钥与库里那把不同"：`unbound` 的
    # 恢复动作就是"重新粘贴一次"，而用户粘回来的极可能就是同一把（他没换过供应商，
    # 只是换了地址）。拿 `next_key != current.api_key` 当判据时，这种最正常的恢复
    # 姿势会静默失败——界面提示"重新粘贴一次即可"，粘完仍是 `unbound`，而那时
    # 用户唯一能想到的解释是"这个功能坏了"。提交了密钥就是一次明确的"我认可这个
    # 地址"，与它是否等于旧值无关。攻击者这边不受影响：他改地址只能不带密钥，
    # 带密钥得先有密钥，而打码值那一道已经在上面挡掉了。
    old_host = _norm_text(current.api_key_host).lower() or _host_of(current.base_url)
    if clear_api_key:
        next_host = ""
    elif (api_key or "").strip():
        # 锚点 = **用户眼前看到的那个地址**：先取这一行自己的地址（这次提交或
        # 留存下来的），这一行为空时落到**生效的共享地址**——部署方那行 → 环境
        # 变量。只退到环境变量是错的：2026-12-05 线上实测，共享配置已经从面板
        # 换到新服务商、而 env 还是旧服务商时，用户重贴密钥的锚点被写成旧 env
        # 地址，`resolve()` 永远判 unbound，界面永远显示"地址变了，请重新填密钥"，
        # 重贴多少次都救不回来。用户贴的 key 是给他看到的地址用的，锚点必须跟它。
        instance = current if owner == INSTANCE_OWNER else saved(INSTANCE_OWNER)
        fallback_base = (_norm_base(instance.base_url)
                         or _norm_base(os.getenv(BASE_URL_ENV, "")))
        next_host = _host_of(next_base) or _host_of(fallback_base)
    else:
        next_host = old_host

    changed = (next_base, next_key, next_model, next_deep, next_effort,
               _options_json(next_options), next_host, next_prefer) != (
        current.base_url, current.api_key, current.model, current.deep_model,
        current.reasoning_effort, _options_json(current.effort_options),
        _norm_text(current.api_key_host).lower(), current.prefer_free)
    if changed:
        try:
            with closing(_connect(timeout=SETTINGS_LOCK_TIMEOUT)) as conn, conn:
                conn.execute(
                    f"""INSERT INTO {TABLE}
                            (owner, base_url, api_key, model, deep_model, updated_at,
                             api_key_host, reasoning_effort, effort_options, prefer_free)
                        VALUES (?, ?, ?, ?, ?, {_NOW}, ?, ?, ?, ?)
                        ON CONFLICT(owner) DO UPDATE SET
                            base_url         = excluded.base_url,
                            api_key          = excluded.api_key,
                            model            = excluded.model,
                            deep_model       = excluded.deep_model,
                            updated_at       = excluded.updated_at,
                            api_key_host     = excluded.api_key_host,
                            reasoning_effort = excluded.reasoning_effort,
                            effort_options   = excluded.effort_options,
                            prefer_free      = excluded.prefer_free""",
                    (owner, next_base, next_key, next_model, next_deep, next_host,
                     next_effort, _options_json(next_options),
                     "1" if next_prefer else ""),
                )
        except DatabaseError as exc:
            # 与 `_read_strict_for_save` 同一条规矩：写不进去也要给出能读的 code。
            # 裸 `OperationalError` 冒到 FastAPI 会变 500 + 一段 traceback，面板
            # 只能显示一句通用错误——而这条路上最可能发生的事恰恰是"过几秒就好了"。
            raise SettingsError(
                "settings_db_unavailable",
                "没能保存，请重试",
                status=503) from exc
        # 写完立刻作废：这个功能的整个卖点是"保存即生效"，TTL 只能兜跨进程，
        # 不能给同进程的正常路径加延迟。
        _invalidate()
    return resolve(), changed


def clear(owner: str | None = None) -> int:
    """清空配置行（只在用例与本地调试用）。返回删掉的行数。

    `owner=None` 清**所有行**——用例与调试要的是"从头来一遍"。真实接口不清全表，
    它走 `save(..., clear_api_key=True)` 或写空值，落点由 `scope` 决定。
    """
    global _DEGRADED_WARNED
    _DEGRADED_WARNED = False
    with closing(_connect()) as conn, conn:
        if owner is None:
            rowcount = conn.execute(f"DELETE FROM {TABLE}").rowcount
        else:
            rowcount = conn.execute(
                f"DELETE FROM {TABLE} WHERE owner = ?", (owner,)).rowcount
    _invalidate()
    return rowcount


__all__ = [
    "API_KEY_ENV",
    "BASE_URL_ENV",
    "DEFAULT_EFFORT_OPTIONS",
    "DEEP_MODEL_ENV",
    "INSTANCE_OWNER",
    "LLM_MODE_ENV",
    "MODEL_ENV",
    "Ready",
    "Resolved",
    "SOURCE_ENV",
    "SOURCE_FALLBACK",
    "SOURCE_INSTANCE",
    "SOURCE_PUBLIC",
    "SOURCE_SAVED",
    "SOURCE_UNBOUND",
    "SOURCE_UNSET",
    "SETTINGS_LOCK_TIMEOUT",
    "SettingsError",
    "TABLE",
    "bound_host",
    "clear",
    "deep_override",
    "ensure_schema",
    "host_of",
    "is_configured",
    "llm_mode",
    "mask_api_key",
    "owner_of",
    "resolve",
    "save",
    "saved",
    "updated_at",
]
