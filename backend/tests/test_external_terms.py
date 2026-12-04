"""问题 → 检索词（`external.plan_terms`）与一致性闸（`external._trim_to_evidence`）。

这两层是同一个缺陷的两半，线上证据是同一批：`蒲公英的种子是如何传播的` 整句发给
维基的 `list=search`，回来 8 份 20 777 字，其中 4 份讲的是冬奥会开幕式 / 思想政治
教育话语传播 / 反僵尸与意识定义。根节点是对的（主题直接写进了 prompt），材料是
错的，而树跟着材料长。

这一组用例钉四件事：

  1. **剥得出**：三个真实问句各剥成什么（逐字断言，因为它们就是验收读数）；
  2. **不该动的别动**：`垃圾分类` / `对比BM25和向量检索` 这类输入本来就是查询词，
     剥它们只有风险——`对比BM25和向量检索` 第一版被剥成 `对比 BM25 向量检索`
     （`和` 被当成虚词删了），那条回归从此钉在这里；
  3. **闸会说话**：一致性闸丢了几份必须是一个能被报出来的数；
  4. **检索打哪段文本**（`tools._retrieval_topic`）：剥词只在"输入是一句话"时有用，
     而 `INPUT_EXTRACT` 打开之后主题是一个**名词短语**——对它剥词一个字都不动
     （第 5 节）。所以检索那一路必须自己去找原话，否则 `plan_terms` 等于没装。
"""

from __future__ import annotations

import types

import pytest

from app.agent import tools as tools_module
from app.knowledge import external


# ---------------------------------------------------------------- 1 剥词：真实问句

@pytest.mark.parametrize("question, expected", [
    # 线上那条连问三次的问句。
    ("蒲公英的种子是如何传播的", "蒲公英 种子 传播"),
    # 线上那棵树根节点是对的、材料全是别的领域的那一条。剥成**核心词**而不是
    # 四个词的长串：长串丢给维基仍然走泛词匹配（实测 8 条变成海洋/气候簇）。
    ("光合作用是如何把阳光变成植物的食物的", "光合作用"),
    # 陈述式请求：没有疑问标记，只有量词与结构虚词。
    ("生成式 AI 在 产品里的三个落地场景", "生成式 AI 产品里 落地场景"),
])
def test_plan_terms_turns_a_question_into_query_terms(question, expected):
    assert external.plan_terms(question) == expected


def test_plan_terms_is_stable_and_idempotent():
    """剥完的串再剥一次不变——否则它会在"整句 → 词"与"词 → 词"两条路上分叉。"""
    for question in ("蒲公英的种子是如何传播的", "光合作用是如何把阳光变成植物的食物的"):
        once = external.plan_terms(question)
        assert external.plan_terms(once) == once


# ---------------------------------------------------------------- 2 回归：逐字节不动

@pytest.mark.parametrize("text", [
    "垃圾分类",              # 4 字名词短语（本机对照实验里不跑题的那条）
    "对比BM25和向量检索",     # 专有名词 + 并列连词：剥 `和` 就是把两个词粘成一个
    "碳中和技术路径",         # "概念 + 限定语"的查询形状
    "机器学习的主要方向",      # 有 `的` 但没有骨架，动了只有风险
    "Rust 所有权",
    "深度学习 路线",
    "海",                    # 单字：剥完什么都不剩
    "传播方式",
    "最终一致性",
    "how do plants spread seeds",  # 英文问句：`_QUESTION_EVIDENCE` 全是中文/问号
])
def test_plan_terms_leaves_query_shaped_input_byte_identical(text):
    assert external.plan_terms(text) == text


def test_the_conjunction_survives_because_it_is_not_a_filler():
    """`和` / `与` / `及` **不在**填充表里，且单字填充只在段首段尾生效。

    这条单独存在是因为它是第一版真正的错：`对比BM25和向量检索` 被剥成
    `对比 BM25 向量检索`，把"BM25 与向量检索的对比"变成了两个孤立词。
    """
    for text in ("对比BM25和向量检索", "图像与语音识别", "分类及回归"):
        assert external.plan_terms(text) == text


# ---------------------------------------------------------------- 3 闸：剥过头退回

@pytest.mark.parametrize("text", [
    "为什么会这样呢",              # 句首疑问 + 残片 3 字 < QUERY_RESIDUE_MIN_CHARS
    "请告诉我碳中和是什么意思",      # 请求式开头，剥完只剩 3 字
])
def test_over_stripped_questions_fall_back_to_the_original(text):
    """剥过头就退回原话（`QUERY_RESIDUE_MIN_CHARS`）。退出的必须是**逐字节原句**，
    不是"剥了一半"的中间产物——中间产物既不像问句也不像查询词。"""
    assert external.plan_terms(text) == text


def test_empty_and_blank_are_returned_as_is():
    assert external.plan_terms("") == ""
    assert external.plan_terms("   ") == ""


def test_query_max_chars_is_applied_after_stripping():
    """先剥再截：80 字的问句截断在剥词之后，否则被截掉的正好是骨架之后的主题词。"""
    long_question = "请告诉我" + "关于光合作用" * 6 + "是如何把阳光变成食物的"
    terms = external.plan_terms(long_question)
    assert len(terms) <= external.QUERY_MAX_CHARS


# -------------------------------------------- 4 一致性闸：水位、断层、不动

def _hit(title: str, text: str, source_name: str = "wikipedia") -> external.ExternalHit:
    return external.ExternalHit(
        title=title, text=text, url=f"https://example.test/{abs(hash(title))}",
        source_name=source_name, fetched_at="2026-12-03T00:00:00+00:00",
        language="zh", raw_chars=len(text),
    )


def _faint(title: str) -> external.ExternalHit:
    """一条"只在正文 300 字之外出现过一次 query 词"的候选：score ≈ 0.017。

    真实噪声就是这个形态——它过得了 `SCORE_FLOOR`（有词面证据），但证据在引用
    深度之外，于是分数塌到最低一档。
    """
    return _hit(title, "无关内容。" * 70 + "蒲公英")


def _strong(title: str) -> external.ExternalHit:
    return _hit(title, "蒲公英是菊科植物，种子靠风力传播。")


#: 线上那一轮真实跑题批的标题（`材料入口` 里那 8 份中的 6 份）。它们的正文在两两
#: 之间几乎不共享 token，所以不会被 `_dedupe` 并成一条——那正是"跨领域噪声"在
#: 去重层的形态：各不相同，于是整批都活到了选择层。
_NOISE_TITLES = (
    "2022年冬季奥林匹克运动会开幕式",
    "人工智能时代思想政治教育话语传播的圈层化困境与破圈机制研究",
    "反向僵尸是如何揭示意识定义的荒谬性的",
    "南极洲气候变化",
    "土壤微生物学",
    "布农族征伐太阳传说",
)


def _noise(title: str) -> external.ExternalHit:
    """标题自己铺满 300 字之后才出现一次 query 词 → score ≈ 0.017 的候选。"""
    return _hit(title, (title + "，") * 60 + "蒲公英")


def test_low_water_batch_keeps_only_the_top_three():
    """整批最高分都不到 `CONSISTENCY_MIN_SCORE` → 这批里没有一条能当依据。

    留前三条而不是留零条：「材料全跑题」比「没有材料」更真——上游仍走"有材料"
    那条路，引用仍能落到具体段落上。线上那一轮就是这种批（最高 0.050）。
    """
    hits = [_faint(f"冬奥会开幕式{i}") for i in range(8)]
    assert external.score_hit("蒲公英", hits[0]) < external.CONSISTENCY_MIN_SCORE

    kept, diagnostics = external._trim_to_evidence("蒲公英", hits)

    assert len(kept) == external.CONSISTENCY_MIN_KEEP
    assert diagnostics["gate"] == "low-water"
    assert diagnostics["dropped"] == 5
    assert diagnostics["candidates"] == 8


def test_cliff_drops_the_tail_that_is_half_the_best_score():
    """低于本批最高分一半的尾巴丢掉：两条真料带五条泛料，是最容易跑题的批。"""
    hits = [_strong(f"蒲公英的传播路径{i}") for i in range(3)] + [
        _faint(f"冬奥会开幕式{i}") for i in range(5)]

    kept, diagnostics = external._trim_to_evidence("蒲公英", hits)

    assert len(kept) == 3
    assert diagnostics["gate"] == "cliff"
    assert diagnostics["dropped"] == 5


def test_same_band_batch_is_untouched():
    """同分的一批一个都不丢——那是多样性要保的东西，不是噪声。

    摘的是 `test_selection_respects_limit_and_stays_deterministic` 那 12 条：
    `score_hit` 全是 0.481，一致性闸若在这里动手，就是把"同主题不同侧面"当噪声。
    """
    hits = [_hit(f"碳中和方面{index}", "能源转型与工业减排的路径。")
            for index in range(12)]

    kept, diagnostics = external._trim_to_evidence("碳中和", hits)

    assert len(kept) == 12
    assert diagnostics["gate"] == "same-band"
    assert diagnostics["dropped"] == 0


def test_batches_under_the_keep_floor_are_not_trimmed():
    """候选不足 `CONSISTENCY_MIN_KEEP` 条时整段不动：三条的池子里没有"断层"这回事。

    这条同时保护"跨语言命中排在最后但活下来"——那批常常只有两条。
    """
    hits = [_strong("蒲公英"), _faint("別的事"), _faint("另一件事")]

    kept, diagnostics = external._trim_to_evidence("蒲公英", hits)

    assert kept == hits
    assert diagnostics["gate"] == "too-few"


def test_select_hits_applies_the_gate_before_picking():
    """端到端：`_select_hits` 在 MMR 之前裁掉尾巴。

    噪声用**线上那一轮真实跑题批的标题**（冬奥会开幕式 / 思想政治教育话语传播 /
    反僵尸与意识定义 / 南极洲气候变化 / 土壤微生物学 / 布农族太阳传说），正文是
    标题自己铺满 300 字之后才出现一次"蒲公英"——那就是它们在 `score_hit` 眼里的
    形态：有词面证据（过得了 `SCORE_FLOOR`），但证据在引用深度之外，分数 0.017。
    """
    query = "蒲公英"
    hits = [_hit("蒲公英的传播", "蒲公英是菊科植物，种子靠风力传播。")] + [
        _noise(title) for title in _NOISE_TITLES]

    picked = external._select_hits(query, hits, 8)

    # 保底 `CONSISTENCY_MIN_KEEP` 条：一条真证据 + 两条最不离题的噪声。
    assert len(picked) == external.CONSISTENCY_MIN_KEEP
    assert picked[0].title == "蒲公英的传播"


# ---------------------------------------------- 5 检索的输入源：原话优先（不是 topic）

def _ctx(goal: str) -> object:
    """`_retrieval_topic` 只读 `ctx.request.goal`（鸭子类型足够，与 `_extract_source`
    那组用例同一个替身写法：真请求的 pydantic 上限会挡住"超长"那一档）。"""
    return types.SimpleNamespace(request=types.SimpleNamespace(goal=goal))


#: 线上那一轮的两份文本：原句是**问句**（有骨架可剥），提取后是**名词短语**（没有）。
RAW_QUESTION = "蒲公英的种子是如何传播的"
COMPRESSED_TOPIC = "蒲公英种子的传播方式"


def test_the_compressed_topic_has_nothing_to_strip_and_the_question_has():
    """这条是这次改动的**因果**，不是形状：同一件事的两种投影，一个能剥一个不能。

    上面第 1 节的断言只说明"问句能剥成三个词"；这里说明"名词短语剥不动"——两句话
    合起来才是缺陷：剥词层装好了，但拿到它手里的是那个剥不动的形状。
    """
    assert external.plan_terms(COMPRESSED_TOPIC) == COMPRESSED_TOPIC  # 一个字都没动
    assert external.plan_terms(RAW_QUESTION) == "蒲公英 种子 传播"


def test_retrieval_takes_the_question_when_extract_is_on(monkeypatch):
    """开关开着：检索打原话（于是上面那三个词真的被剥出来了）。"""
    monkeypatch.setenv("MINDMAP_INPUT_EXTRACT", "1")
    assert tools_module._retrieval_topic(COMPRESSED_TOPIC, _ctx(RAW_QUESTION)) \
        == RAW_QUESTION


def test_retrieval_is_byte_identical_when_extract_is_off(monkeypatch):
    """开关关着：返回 None = 调用方仍用 topic。**这条是"关掉即逐字节不变"的那颗钉子**。"""
    monkeypatch.delenv("MINDMAP_INPUT_EXTRACT", raising=False)
    assert tools_module._retrieval_topic(COMPRESSED_TOPIC, _ctx(RAW_QUESTION)) is None
    # 关着时主题本来就是原话（`_read_input` 原样返回），换与不换是同一串——上面那条
    # 返回 None 保证连一行日志都不多打。
    assert tools_module._retrieval_topic(RAW_QUESTION, _ctx(RAW_QUESTION)) is None


@pytest.mark.parametrize("goal", ["", "   ", "\n\t "])
def test_blank_goal_falls_back_to_the_topic(goal, monkeypatch):
    monkeypatch.setenv("MINDMAP_INPUT_EXTRACT", "1")
    assert tools_module._retrieval_topic(COMPRESSED_TOPIC, _ctx(goal)) is None


def test_identical_text_is_not_a_second_source(monkeypatch):
    monkeypatch.setenv("MINDMAP_INPUT_EXTRACT", "1")
    assert tools_module._retrieval_topic(RAW_QUESTION, _ctx(RAW_QUESTION)) is None


def test_topic_wins_when_it_is_richer(monkeypatch):
    """`goal` 只打了「AI」、模型补成「AI 学习路线与阶段划分」→ 用 topic。

    与 `_extract_source` 同一条判据（取更长的那一个）：拿更短的那句去检索是退步。
    """
    monkeypatch.setenv("MINDMAP_INPUT_EXTRACT", "1")
    assert tools_module._retrieval_topic("AI 学习路线与阶段划分", _ctx("AI")) is None


def test_over_long_goal_falls_back_to_the_topic_instead_of_being_truncated(monkeypatch):
    """超长（贴了一整篇文章）→ 用 topic，**不截断**。

    与 `_extract_source` 那一档刻意不同：检索词剥完还要截到 `QUERY_MAX_CHARS=50`，
    一篇 3,000 字文本的前 50 字由"谁先出现"决定，不代表它的主题；而 topic 是模型对
    全文的压缩。这一档现实里撞不到（真贴长文时材料入口已有材料，检索不发），留着
    是为了撞到时行为是**定的**。
    """
    monkeypatch.setenv("MINDMAP_INPUT_EXTRACT", "1")
    long_goal = "长" * (tools_module.INPUT_EXTRACT_MAX_SOURCE_CHARS + 50)
    assert tools_module._retrieval_topic(COMPRESSED_TOPIC, _ctx(long_goal)) is None
    # 边界内仍然换：上限是"超过"，不是"达到"。
    at_limit = "长" * tools_module.INPUT_EXTRACT_MAX_SOURCE_CHARS
    assert tools_module._retrieval_topic(COMPRESSED_TOPIC, _ctx(at_limit)) == at_limit
