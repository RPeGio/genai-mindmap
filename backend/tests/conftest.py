"""测试会话的全局隔离：宿主机上配了什么，都不能改变任何一条断言。

为什么必须有这一层：每个测试文件各写一份 `delenv`，结局一定是漏。`test_knowledge.py`
只清了 `DASHSCOPE_API_KEY`，没清 `MINDMAP_EMBEDDING_API_KEY`——于是同一份代码在
配了 embedding key 的机器上会真的去调接口，`test_score_is_bm25` 从"BM25 原始分"
变成"RRF 分"而失败，文件耗时从 0.4s 涨到 3.5s。防护只该有一处，就写在这里。

三条默认值：

  - **没有凭证**：embedding 与 LLM 的 key/base/model 一律清空，`configured()`
    恒为假，`search_sources` 稳定走纯 BM25。
  - **开关显式关**：`MINDMAP_HYBRID_SEARCH=0`、`MINDMAP_QUERY_EXPANSION=0`、
    `MINDMAP_PARENT_RETRIEVAL=0`、`MINDMAP_GRAPH_EXTRACTION=0`、`MINDMAP_RERANK=0`。
    需要它们的用例自己 `monkeypatch.setenv(..., "1")`，
    那会覆盖这里的值；反过来，忘记开的用例只会"少测"一条路，不会偷偷发出真实请求。

    `MINDMAP_RERANK` 在**线上默认是 1**（评估跑出 R@1 +14.2pp 之后翻的，见
    `app/knowledge/rerank.py`），这里仍然置 0，理由与其余开关不同：它是唯一一个
    "开着就要多一次网络往返"的开关，而绝大多数用例关心的不是重排。置 0 之后
    "重排这条路"只在 `tests/test_rerank.py` 里被覆盖——那是刻意的，别在这里改成
    1，否则每个配了 `MINDMAP_EMBEDDING_API_KEY` 替身的用例都会多出一次被 mock
    的 rerank 调用，断言会以"多了一条请求"的形式莫名失败。
  - **数据库连测试库**：`MINDMAP_PG_DSN` 指向一个专门的测试库（缺省见
    `TEST_DSN`），建表只在会话开始时做一次，每个用例之间用 `DELETE FROM` 清空。
    `MINDMAP_DB_PATH` 被**显式清掉**：它还留在环境里的话，任何忘了改的旧代码会
    以为自己在用 SQLite，读到的却是一个不存在的路径。
  - **`MINDMAP_NEO4J_*` 一律清空**：宿主机上可能正好跑着一个 Neo4j（开发机上很
    常见），不清空的话图存储的用例会去连它、写它、然后断在别人的数据上。清空之后
    "没配置图存储"是每个用例的默认前提，需要真 Neo4j 的用例自己 `setenv` 进去
    （见 `tests/test_graph_neo4j.py` 的 `graph` fixture）。

图存储的驱动是模块级单例，`monkeypatch` 只撤环境变量、撤不掉已经建好的连接池，
所以再加一条 `reset_graph_driver`：每个用例前后都断开，谁知道上一个用例把单例
指到哪个实例上去了。

另有一道网络闸：真走到 `httpx` 传输层的请求直接抛断言。所有需要 HTTP 的用例
都在更外层替换了 `httpx.Client` / `httpx.AsyncClient`（或用 `MockTransport`），
根本走不到传输层；这道闸证明的是"这些断言不依赖网络"，而不是"实现不发请求"。
"""
from __future__ import annotations

import os

import httpx
import pytest

# 凭证与外部服务地址。`DASHSCOPE_API_KEY` 单独列：embedding 与 ASR 都会回退到
# 它，只清 `MINDMAP_EMBEDDING_API_KEY` 是上一版漏掉的那一半。
CREDENTIALS = (
    "DASHSCOPE_API_KEY",
    "MINDMAP_EMBEDDING_API_KEY",
    "MINDMAP_EMBEDDING_BASE_URL",
    "MINDMAP_EMBEDDING_PROTOCOL",
    "MINDMAP_EMBEDDING_MODEL",
    "MINDMAP_EMBEDDING_DIM",
    "MINDMAP_LLM_MODE",
    "MINDMAP_LLM_BASE_URL",
    "MINDMAP_LLM_API_KEY",
    "MINDMAP_LLM_MODEL",
    # DeepSeek 的 tools API（`knowledge/external.py` 的 Search / Fetch）。key 与 base
    # 都要清：它们**会回落**到上面那对 `MINDMAP_LLM_*`，只清专用的两个等于没清——
    # 宿主机上配了 LLM key 时，Search 的用例会真的打出去。
    "MINDMAP_DEEPSEEK_TOOLS_API_KEY",
    "MINDMAP_DEEPSEEK_TOOLS_BASE_URL",
    # 公共免费密钥（`generation/quota.PUBLIC_KEY_ENV`）。**必须清**：它的存在本身就是
    # "免费额度开了"这个开关（`quota.enabled()` 就是 `bool(public_key())`），宿主机上
    # 配过它会让几百条生成用例的 `api_key_source` 一起变成 `public`。
    "MINDMAP_FREE_TIER_API_KEY",
)

# 其余会改变行为的环境变量：开关、本地模型目录、外部程序路径。
BEHAVIOUR = (
    "MINDMAP_AGENT_ENABLED",
    "MINDMAP_NLI_ENABLED",
    "MINDMAP_NLI_MODEL_DIR",
    "MINDMAP_NLI_MIN_FREE_MB",
    "MINDMAP_SOFFICE_CMD",
    # 知识库检索（`tools.library_search_enabled`）。**清空而不是置 0**：它默认开，
    # 而"默认开 + 临时库是空的 = 既有用例行为不变"正是接线时要验证的那条前提。
    # 置 0 会把那条前提整个跳过：所有用例都不会经过"查了一次空库"的那条路，
    # 于是"库空时逐字节不变"永远没被人跑过。需要关掉的用例自己 `setenv(..., "0")`。
    "MINDMAP_LIBRARY_SEARCH",
    # 外部检索的代理地址（`knowledge/external.py`）。清空 = 用默认的 Clash Verge 地址；
    # 不清的话，宿主机上为别的用途配的代理会让外部源的请求目标随机器漂。
    # 单测一律替换 `external._client`，这条只是防止"以为在测 A、其实连了 B"。
    "MINDMAP_EXTERNAL_PROXY",
    # 重排模型名（`knowledge/rerank.py`）。清空 = 用默认值。不清的话宿主机上换个
    # 模型名会让 `tests/test_rerank.py` 里断言请求体的几条换一个字符串。
    "MINDMAP_RERANK_MODEL",
    # 输出 token 上限（`generation/service.max_tokens_cap`）。清空 = 用默认值 65536。
    # 不清的话，宿主机上为 qwen 配过 32768 的机器会把"发出去的 max_tokens"整批改小，
    # `tests/test_budget.py` 与 `test_agent_tools.py` 里断言数值的那几条会随机器漂。
    "MINDMAP_LLM_MAX_TOKENS",
    # 材料要不要在生成时入库（`knowledge/remember.py`）。**清空而不是置 0**：默认开，
    # 而"默认开 + 临时库是空的"就是这些用例要验的起点。不清会继承宿主机变量：
    # 谁在本地设过 `MINDMAP_LIBRARY_REMEMBER=0`，"入库后换 id"那批用例就会集体变红
    # ——一个只在某些机器上出现的绿/红。
    "MINDMAP_LIBRARY_REMEMBER",
    # 风格画像要不要拼进 user 末尾（`prefs/style.PROMPT_SWITCH_ENV`）。**清空而不是
    # 置 0**：它默认**开**（代价只有几十个汉字），而"默认开 + 临时库的 style_profile
    # 是空表 = 拼出来是空串 = 既有断言逐字节不变"正是接线时要验的那条前提。
    # 置 0 会让所有生成用例都不经过"读了画像表但没读到"那条路。
    "MINDMAP_STYLE_PROMPT",
    # 每人每天的公共免费次数（`generation/quota.LIMIT_ENV`）。清空 = 用默认的 3。
    # 不清的话宿主机上为了压测把它调成 100，会让断言"第三次之后 429"整批变绿。
    "MINDMAP_FREE_QUOTA_LIMIT",
)

SWITCHES = ("MINDMAP_HYBRID_SEARCH", "MINDMAP_QUERY_EXPANSION", "MINDMAP_PARENT_RETRIEVAL",
            "MINDMAP_GRAPH_EXTRACTION", "MINDMAP_RERANK", "MINDMAP_GRAPH_SEARCH",
            # 外部检索的多方向拆分（`external.DIRECTIONS_ENV`）。**置 0**：线上默认也是
            # 关（实测三条全相关 13/20 → 6/20，见 `external.DIRECTIONS_ENV` 那段），
            # 而这里置 0 让每条既有生成用例都不经过"多打两轮源 + 一次模型往返"，
            # 需要它的用例自己 `setenv(..., "1")`。
            "MINDMAP_EXTERNAL_DIRECTIONS",
            # 外部知识检索（`tools.external_knowledge_enabled`）**在这里置 0**，不在
            # BEHAVIOUR 里清空。它现在默认**开**（`dceae7e` 之后翻的，实测见 `tools.py`
            # 那段注释），清空等于让每一条生成用例都真的去搜一次外网：
            # `no_real_http` 会把请求变成断言失败，而 `_external_sources` 会把它当
            # "外部源全挂"吞掉，于是每条用例都多出一句"没有搜到外部资料"和多一个
            # `external` 键——几百条断言一起变红。需要它的用例自己 `setenv(..., "1")`；
            # "默认开"这件事由 `test_external_knowledge.py` 的一条专门用例
            # （`delenv` + 直接问 `external_knowledge_enabled()`）钉着。
            "MINDMAP_EXTERNAL_KNOWLEDGE",
            # DeepSeek 的第六个源与"按链接抓取"。两者**默认关**（成本 + query 出境，
            # 理由见 `external.DEEPSEEK_SEARCH_ENV`），这里置 0 让每条既有生成用例都
            # 停在"六源里的五个"——也就是 `3c40ba6` 的形状。要它们的用例自己
            # `setenv(..., "1")`，并同时把 `_client` 换成假响应。
            "MINDMAP_EXTERNAL_DEEPSEEK_SEARCH",
            "MINDMAP_EXTERNAL_DEEPSEEK_FETCH",
            # 画像加权（`prefs/profile.SWITCH_ENV`）。**置 0**：它默认关（打开之后
            # 每条命中要多一次 embedding，见 `profile.SWITCH_ENV`），而这里的用例
            # 全部走 `no_real_http`——清空会让"默认开"那一侧的用例真的去 embed。
            # 需要它的用例自己 `setenv(..., "1")` 并替换 `embed_texts`。
            "MINDMAP_PROFILE_RERANK",
            # 第三档骨架（`tools.GRAPH_OUTLINE_ENV`）。它线上默认**开**——补的是
            # "材料抽不出章节标题"那个缺口。这里置 0 而不是清空，理由与
            # `MINDMAP_EXTERNAL_KNOWLEDGE` 完全相同：清空 = 默认开 = 每条"无标题
            # 材料"的生成用例都会去问一次图存储，而宿主机上很可能正跑着一个 Neo4j
            # （`NEO4J` 那组只清连接参数，挡不住用例自己 `setenv` 进去之后的那批）。
            # 需要它的用例自己 `setenv(..., "1")`；"默认开"由
            # `tests/test_graph_outline.py` 的一条专门用例（`delenv` + 直接问
            # `graph_outline_enabled()`）钉着。
            "MINDMAP_GRAPH_OUTLINE",
            # 每段说明的字数伸缩（`budget.DETAIL_SCALE_ENV`）。置 0 = 80–150 的现状
            # 区间：宿主机上留着 `MINDMAP_DETAIL_SCALE=1` 时，每条生成用例的第三段
            # 提示词都会悄悄换一个区间，而断言里那些"80–150 字"逐字比的就是它。
            "MINDMAP_DETAIL_SCALE",
            # 一级分支概括（`tools.BRANCH_DIGEST_ENV`）。**置 0**：它默认关，而既有生成
            # 用例的模型替身全部按"骨架 → 结构 → 说明"三段回放（`test_detail_round._chat`
            # 就是这样：不认识 system 的一律 `return tree`）——多出一次以
            # `BRANCH_DIGEST_PROMPT` 开头的调用，那些替身会拿它当"结构那一次"返回一棵树，
            # 断言会以"节点数不对"的形式失败，而真正的原因是这次多发了一次调用。
            # 需要它的用例自己 `setenv(..., "1")`；"默认关"由
            # `tests/test_branch_digest.py` 的第一条用例钉着。
            "MINDMAP_BRANCH_DIGEST",
            # 节点预算的旧口径（`budget.NODE_POOL_ENV`：总量池 + 前序裁剪）。置 0 =
            # 按支摊（默认）。清空与置 0 效果相同，但置 0 更明确：宿主机上留着
            # `MINDMAP_NODE_POOL=1` 时，`test_branch_budget` 里那两条对照会一起变绿。
            "MINDMAP_NODE_POOL",
            # 按分数取数（`tools.KEEP_BY_SCORE_ENV`）。**置 0**：线上默认开，而
            # 几百条既有生成用例钉的是"每支 3 条"那个条文（它们按 user 里
            # "第 N 支「标题」的检索结果"分组造引用，条数变了引用位置就变）。
            # 这里置 0 之后，那些用例的检索行为**逐字节**是改动前的口径；新口径由
            # `tests/test_keep_by_score.py` 显式传 policy 覆盖（那批不读这个开关）。
            "MINDMAP_KEEP_BY_SCORE",
            # 外部检索的相关性判定（`external.JUDGE_ENV`）。**置 0**：线上默认开，而
            # 它会让"有外部材料"的那批用例**多出一次模型调用**——那些替身是按
            # "骨架 → 结构 → 说明"三段回放的（同 `MINDMAP_BRANCH_DIGEST` 那条注释），
            # 多出来的这一次会被当成"下一次该返回什么"，于是断言以"节点数不对"的形式
            # 失败，而真正的原因是这次多发了一次调用。
            # 需要它的用例自己 `setenv(..., "1")` 并给出判官的假返回；
            # "默认开"由 `tests/test_external_judge.py` 的一条专门用例
            # （`delenv` + 直接问 `judge_enabled()`）钉着。
            "MINDMAP_EXTERNAL_JUDGE")

# 图存储的连接参数。清空而不是设默认值：URI/USER/DATABASE 有代码默认，PASSWORD
# 没有——"没配"必须是可见的未配置状态，否则宿主机上跑着的 Neo4j 会被单测连上。
NEO4J = (
    "MINDMAP_NEO4J_URI",
    "MINDMAP_NEO4J_USER",
    "MINDMAP_NEO4J_PASSWORD",
    "MINDMAP_NEO4J_DATABASE",
)

#: 测试库的 DSN。**故意与部署用的 `MINDMAP_PG_DSN` 同名**，所以宿主机上配了它
#: 也能被这里覆盖掉（`monkeypatch.setenv` 是设而不是清）——`clean_env` 的职责就是
#: "宿主机上配了什么，都不能改变任何一条断言"，库地址同理。
#:
#: 库名带 `_test`：这个 fixture 每个用例都 `DELETE FROM` 全部表，指到开发库上就是
#: 数据丢失。`MINDMAP_TEST_DSN` 留给"我用 docker 起了一个"的那种机器。
TEST_DSN_ENV = "MINDMAP_TEST_DSN"
TEST_DSN = "postgresql://postgres@127.0.0.1:55433/mindmap_test"


def _database_name(dsn: str) -> str:
    """从 DSN 里取库名（不带查询串）。取不出来返回空串，由调用方判红。"""
    from urllib.parse import urlsplit

    try:
        path = urlsplit(dsn).path
    except ValueError:
        return ""
    return path.lstrip("/").split("?")[0]


def _refuse_non_test_database(dsn: str) -> None:
    """`fresh_db` 每个用例都 `DELETE FROM` 全部表，所以库名必须以 `_test` 结尾。

    ★ 这条判据 2026-11-30 之前【只是一句注释】（就写在这个 fixture 的 docstring 下方：
      "库名带 `_test`：这个 fixture 每个用例都 `DELETE FROM` 全部表，指到开发库上就是
      数据丢失"）—— 而注释不拦人。当天实际发生：`mindmaps` 库的 574 条 `edit_events`
      与 29 张图被清空（`pg_stat_user_tables` 里 `n_tup_ins == n_tup_del`、`n_live_tup=0`）。

    ★ 它还解释了另一种"玄学"：多个会话共用同一个 `mindmap_test` 库并行跑时，
      彼此的 `DELETE FROM` 会互相清表，症状是"PUT 返回 200 而库里没有那一行"、
      "同一个文件单独跑绿、混着跑红"。那条不是这条判据能治的（同一台机器共用
      测试库本身就要约定），但至少"指到非 `_test` 库"这一档从此会【当场停】。
    """
    name = _database_name(dsn)
    if not name:
        pytest.exit(
            f"读不出库名，拒绝运行：DSN={dsn!r}。\n"
            f"  `fresh_db` 每个用例都 DELETE FROM 全部表，库名必须以 `_test` 结尾。",
            returncode=2,
        )
    if not name.endswith("_test"):
        pytest.exit(
            f"拒绝在 {name!r} 上跑测试：库名必须以 `_test` 结尾。\n"
            f"  `fresh_db` 每个用例都 DELETE FROM 全部表 —— 指到开发库上就是数据丢失。\n"
            f"  2026-11-30 已经发生过一次：mindmaps 的 574 条 edit_events 与 29 张图被清空。\n"
            f"  改 MINDMAP_TEST_DSN 或 MINDMAP_PG_DSN 指到 `*_test` 库再跑。",
            returncode=2,
        )


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    """每个测试的起点：没凭证、开关全关、连测试库、图存储未配置。"""
    for name in (*CREDENTIALS, *BEHAVIOUR, *NEO4J):
        monkeypatch.delenv(name, raising=False)
    for name in SWITCHES:
        monkeypatch.setenv(name, "0")
    # 旧变量显式清掉：留着它只会让"忘了改的代码"以为自己在用 SQLite。
    monkeypatch.delenv("MINDMAP_DB_PATH", raising=False)
    monkeypatch.setenv("MINDMAP_PG_DSN", os.getenv(TEST_DSN_ENV, "").strip() or TEST_DSN)
    # 图谱降级的"这个原因已经报过"账本是**模块级**状态（`tools._GRAPH_NOTICES`）：
    # 不清的话，第一个用例把四种原因报完，后面每个用例拿到的诊断都是空的——而那些
    # 用例正是要验"这一次报了什么"。
    from app.agent.tools import reset_graph_notices
    reset_graph_notices()
    yield


@pytest.fixture(scope="session")
def _test_schema():
    """建一次表。session 级：`init_schema` 建 20 张表 + 索引，每个用例跑一次纯属浪费。

    连接串取自**运行 pytest 的那个进程**的环境（这里不经过 `monkeypatch`，它只在
    函数作用域生效），所以 runner 需要把 `MINDMAP_TEST_DSN` 或 `MINDMAP_PG_DSN`
    配好；两个都没配时用 `TEST_DSN`。
    """
    from app.db import pool as pool_module
    from app.db.schema import init_schema

    dsn = (os.getenv(TEST_DSN_ENV, "").strip() or os.getenv(pool_module.DSN_ENV, "").strip()
           or TEST_DSN)
    _refuse_non_test_database(dsn)
    os.environ[pool_module.DSN_ENV] = dsn
    pool_module.close_pool()
    init_schema()
    yield
    pool_module.close_pool()


@pytest.fixture(autouse=True)
def fresh_db(_test_schema):
    """每个用例一张干净的表。

    **`DELETE FROM` 而不是 `TRUNCATE`/重建 schema/换库**：这几档在当前 17 张表上
    实测过（全部含 commit，中位数）：`DELETE` + 重置序列 **17.4ms**、`TRUNCATE`
    **332ms**、`CREATE SCHEMA`+建表 14.0ms、`CREATE DATABASE ... TEMPLATE` 127ms。
    `TRUNCATE` 慢 19 倍且不是被 WAL 拖的（`synchronous_commit=off` 对它无效），慢在
    自己的文件截断路径上。`CREATE SCHEMA` 那一档只快 3ms，代价却是每条连接都要带
    对 `search_path`——而 21 处连接入口共用一个池一个 DSN，把隔离塞进 DSN 的结果是
    谁写个直连就绕过了隔离（"坏了和本来就没有长得一样"）。完整对比与取舍见
    `app/db/schema.clear_all` 的 docstring。

    **这笔代价是真的**：2775 条用例 × 17.4ms ≈ 48 秒，占全量 150 秒的三分之一。

    也**不是**"事务回滚隔离"（`docs/PLAN.md` 原来写的口径）：本项目大量代码自己
    调 `conn.commit()`，包在一个外层事务里回滚不掉已经提交的那部分，会造出"这条
    用例过了、下一条被上一批残留数据绊倒"的串味失败。

    **顺带清进程级缓存**：SQLite 时代每个用例换一个 `MINDMAP_DB_PATH`，那些以库
    路径为键的缓存（`settings/store._CACHE` 的键就含 `db_path()`）自然互不可见。
    换成一个固定的测试 DSN 之后，键不再变，上一轮的配置就会被下一轮读到——
    表现为"单跑绿、整文件红"的串味。这里显式清掉，与清表同一个理由。
    """
    from app.db.conn import Conn
    from app.db.pool import get_pool
    from app.db.schema import clear_all
    from app.knowledge import shelf
    from app.settings import store as settings_store

    settings_store._CACHE.clear()
    settings_store._WRITES = 0
    shelf._cited_cache = None

    conn = Conn(get_pool().getconn(), get_pool())
    try:
        clear_all(conn)
    finally:
        conn.close()
    yield


@pytest.fixture(autouse=True)
def full_text_material_off(monkeypatch):
    """把"装得下的材料直接塞进 prompt"这条路**置关**（`FULL_TEXT_MATERIAL_CHARS=0`）。

    与 `SWITCHES` 里那几项同一个理由：它线上默认是**开**（5 万字，依据见
    `tools.FULL_TEXT_MATERIAL_CHARS` 的注释），而绝大多数既有用例钉的是"带材料 →
    按支检索"那条路——它们的模型替身（`test_one_path._tree_chat`）就是按 user 里的
    "第 N 支「标题」的检索结果"分组造引用的，全塞一开、那些分组不在 user 里了，
    引用自然造不出来，断言会以"引用被剔掉了"的形式失败，而真正的原因是这次请求
    走了另一条路。

    需要它的用例自己 `monkeypatch.setattr(tools, "FULL_TEXT_MATERIAL_CHARS", ...)`
    （见 `tests/test_full_text_material.py`）；"默认值是 50_000"这件事由那个文件里
    的一条专门用例钉着——放这里等于把产品口径藏进测试配置。
    """
    from app.agent import tools

    monkeypatch.setattr(tools, "FULL_TEXT_MATERIAL_CHARS", 0)
    yield


@pytest.fixture(autouse=True)
def reset_graph_driver():
    """图存储的驱动单例在每个用例前后都关掉。

    不关的后果不是"慢"，是"错"：上一个用例把单例指到某个实例上，下一个用例改了
    `MINDMAP_NEO4J_*` 却拿到旧连接池，于是它在写上一个用例的库——这种错在测试里
    表现为"偶尔失败"，最难查。
    """
    from app.knowledge import graph_store

    graph_store.close_driver()
    yield
    graph_store.close_driver()


#: 门禁（`app/auth/gate.py`）打开之后，任何走 HTTP 的写法都必须先"有身份"。
#:
#: 测试里没有浏览器，所以 `guest_client()` 就是"拿到一个游客身份"的全部——它等价于
#: 前端启动时调的那次 `GET /api/auth/me`。**不要**为了省事把门禁在测试里关掉：那会让
#: 几千条断言里没有一条覆盖到"门禁真的在拦人"，而这条口径出错的后果是整站 401 或者
#: 整站敞着，两种都只有在线上才看得见。
def guest_client():
    """起一个**带游客身份**的 `TestClient`：先 `GET /api/auth/me` 拿 cookie。

    绝大多数既有 HTTP 用例都该用它。它们的断言关心的从来不是"没有身份能不能访问"
    （那是 `tests/test_gate.py` 的事），而是"有身份时这个接口对不对"——所以这里
    自动补上身份，而不是给它们逐个加断言。

    用法与 `TestClient(app)` 相同：`with guest_client() as api:` 或 `client = guest_client()`。
    需要"匿名"的用例直接 `TestClient(app)`（见 `tests/test_gate.py`）。

    ★ **要建图 / 改图 / 删图的用例改用它旁边的 `user_client()`。** 游客从 2026-12 起
    不能往 `mindmaps` 写（403 `guest_cannot_save`，判据在
    `app/mindmaps/router.py::_refuse_guest`）：那批用例关心的不是"游客能不能建"，
    而是"建完之后删除 / SSE / 翻译对不对"，所以它需要的只是一个**能写**的身份。
    游客身份的用途现在只剩两个——真正的读路径（列表、单图、`edits`、`members`、
    SSE 订阅），以及 `tests/test_gate.py` 那类"有身份就放行"的门禁断言。
    """
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    # `/api/auth/me` 是全站唯一发游客 cookie 的地方（见 `app/auth/router.py`）。
    # 断言它 200 是必要的：如果它哪天变成了需要身份，这一层会静默地什么 cookie
    # 都拿不到，然后所有用例都以"401"的形式失败，而真正的原因在另一个文件里。
    response = client.get("/api/auth/me")
    assert response.status_code == 200, f"游客身份拿不到：{response.status_code} {response.text}"
    assert client.cookies.get("mm_guest"), "`/api/auth/me` 没发游客 cookie，门禁会挡住后面每一条请求"
    return client


def session_cookie_header(username: str = "handwritten_scope") -> bytes:
    """给**手写 ASGI scope** 的用例（`test_api` / `test_errors` / `test_skeleton`）用。

    它们不经过 `TestClient` 的 cookie 罐，要的是能直接塞进 `headers` 的一对字节
    （`(b"cookie", ...)`），所以这里返回 bytes 而不是客户端。

    为什么不再是游客 cookie：游客从 2026-12 起不能写 `mindmaps`（403
    `guest_cannot_save`），而那几个文件里要做的事全是"存一张图、再看它/再改它"。
    同一个 `username` 换来同一个账号，所以"上一段存下的图"仍然属于下一段——那条前提
    （"整个文件共用一个身份"）没变，只是身份从游客换成了账号。
    """
    from app.auth import store as auth_store

    user = auth_store.find_user(username)
    if user is None:
        user = auth_store.create_user(username, "password123")
    return f"mm_session={auth_store.open_session(user.id)}".encode()



    """起一个**带游客身份**的 `TestClient`：先 `GET /api/auth/me` 拿 cookie。

    绝大多数既有 HTTP 用例都该用它。它们的断言关心的从来不是"没有身份能不能访问"
    （那是 `tests/test_gate.py` 的事），而是"有身份时这个接口对不对"——所以这里
    自动补上身份，而不是给它们逐个加断言。

    用法与 `TestClient(app)` 相同：`with guest_client() as api:` 或 `client = guest_client()`。
    需要"匿名"的用例直接 `TestClient(app)`（见 `tests/test_gate.py`）。

    ★ **要建图 / 改图 / 删图的用例改用它旁边的 `user_client()`。** 游客从 2026-12 起
    不能往 `mindmaps` 写（403 `guest_cannot_save`，判据在
    `app/mindmaps/router.py::_refuse_guest`）：那批用例关心的不是"游客能不能建"，
    而是"建完之后删除 / SSE / 翻译对不对"，所以它需要的只是一个**能写**的身份。
    游客身份的用途现在只剩两个——真正的读路径（列表、单图、`edits`、`members`、
    SSE 订阅），以及 `tests/test_gate.py` 那类"有身份就放行"的门禁断言。
    """
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    # `/api/auth/me` 是全站唯一发游客 cookie 的地方（见 `app/auth/router.py`）。
    # 断言它 200 是必要的：如果它哪天变成了需要身份，这一层会静默地什么 cookie
    # 都拿不到，然后所有用例都以"401"的形式失败，而真正的原因在另一个文件里。
    response = client.get("/api/auth/me")
    assert response.status_code == 200, f"游客身份拿不到：{response.status_code} {response.text}"
    assert client.cookies.get("mm_guest"), "`/api/auth/me` 没发游客 cookie，门禁会挡住后面每一条请求"
    return client


def user_client(username: str = ""):
    """起一个**已注册**的 `TestClient`：注册一个账号，带着会话 cookie 返回。

    与 `guest_client()` 的分工见上：能写 `mindmaps` 的身份是账号，不是游客。95% 的
    既有 HTTP 用例其实要的是"一个有身份、能落库的人"，游客只是当年唯一拿得到的
    身份（门禁上线时还没有注册入口）。

    两条必须知道的副作用：

    - **它在空表上注册，所以它是部署方**（`auth.store.first_user()`，见
      `mindmaps/router.py::_deployer`）。于是它会看到无主的历史行、`can_edit_instance`
      为真。需要"不是部署方"的用例自己再注册一个——`fresh_db` 每个用例清表，所以
      "谁是第一个"在每个用例里都是可重现的（`tests/test_isolation.py` 就是这么做的）。
    - **用户名默认是随机串**：`create_user` 对重名给 409，而同一个用例里常常要起两个
      以上客户端（A 建图、B 订阅）。要固定名字的用例自己传（例如断言 `actor_name`）。
    """
    from uuid import uuid4

    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    name = username or f"u{uuid4().hex[:12]}"
    response = client.post("/api/auth/register",
                           json={"username": name, "password": "password123"})
    assert response.status_code == 201, f"注册失败：{response.status_code} {response.text}"
    assert client.cookies.get("mm_session"), "注册之后没拿到会话 cookie"
    return client


@pytest.fixture(autouse=True)
def no_real_http(monkeypatch):
    """真发到传输层的请求一律失败，并指出目标 URL。"""
    def blocked(self, request):
        raise AssertionError(
            f"测试不该发真实网络请求：{request.method} {request.url}")

    async def blocked_async(self, request):
        raise AssertionError(
            f"测试不该发真实网络请求：{request.method} {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked_async)
