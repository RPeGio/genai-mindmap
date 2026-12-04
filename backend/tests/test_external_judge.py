"""检索相关性判定（`external.filter_by_relevance`）：**逐条打分，留不留由代码算**。

这一层的失败方向与前面两道闸**相反**：它扔的不是"看起来相关的东西"，而是**用户
真正需要的材料**。所以每条用例都在钉两件事——判对了谁被丢，以及**判不出来时一条
都不许丢**。

判定从二元分类改成分数 + 体裁之后，"稳定"这件事第一次可以**用用例钉住**：模型只
交读数，交付的 `kept` 由 `JUDGE_KEEP_SCORE` 与 `JUDGE_ZERO_GENRES` 两个常量算出来，
所以同一份裁决跑多少次结果都一样（第 6 组）。

七组：

  1. 开关：默认开、显式关、关着时零调用；
  2. 解析：合法的分数清单，以及九种"不合法"（漏项 / 未知 id / 重复 / 分数越界 /
     分数不是数 / 分数是 bool / 体裁不在清单 / `items` 不是数组 / 顶层形状错）；
  3. 裁剪：阈值两侧、体裁清零、保原序、理由跟着走；
  4. 全判无关：一份不留（0 份材料），材料入口不崩；
  5. 降级：抛异常 / 超时 / 非法 JSON → 原列表、原顺序、同一批对象；
  6. 稳定性：同一份裁决跑 5 次，`kept` 与顺序完全一致；
  7. 提示词：十个体裁、0.5 那条线、输出形状，且**不再出现**旧的二元字段名。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.knowledge import external


def _hit(
    title: str,
    text: str = "",
    *,
    source_name: str = "openalex",
    url: str = "https://example.invalid/x",
) -> external.ExternalHit:
    return external.ExternalHit(
        title=title, text=text, url=url, source_name=source_name,
        fetched_at="2026-01-01T00:00:00Z", language="zh", raw_chars=len(text),
    )


#: 线上那一轮的原样：6 份里 5 份是另一个"蒲公英"（散文 / 教案 / 文化IP / 年会 / 志愿）。
_PUGONGYING = [
    _hit("因风飞扬 落地即生——我心中的“蒲公英”", "蒲公英飘走了，像一段回不去的时光。"),
    _hit("第一册《蒲公英的种子》微型教案", "认识蒲公英的种子，了解种子靠风传播。"),
    _hit("文化IP在高校心理健康教育中的赋能作用", "以蒲公英文化IP为例谈心理育人。"),
    _hit("在观察想象中发展思维和语言——《蒲公英》教学", "语文课文《蒲公英》的教学设计。"),
    _hit("蒲公英第八届（天津）年会召开医药行业", "蒲公英医药公司第八届年会日前召开。"),
    _hit("在志愿服务中传播中医药文化的探索", "蒲公英志愿服务品牌的传播路径。"),
]


def _verdict(*rows: tuple[float, str, str]) -> dict:
    """`(score, genre, why)` 的序列 → 判官那一段 JSON（id 按 `m1..mN` 自动编号）。"""
    return {"items": [
        {"id": f"m{index}", "score": score, "genre": genre, "why": why}
        for index, (score, genre, why) in enumerate(rows, start=1)
    ]}


#: 「蒲公英的传播」应该**一份都不留**：四份体裁就不对，另两份是同一个词的另一件事。
_ALL_DROP = _verdict(
    (0.0, "文学赏析", "抒情散文"),
    # 这一条是整个分数化设计的靶心：**分数很高但体裁是教案**。二元版它会以"相关"
    # 进树（线上那 2 份 KEPT 正是这种），体裁闸在这里把它清零。
    (0.9, "教案与教学设计", "课文教案"),
    (0.1, "其他", "文化IP比喻"),
    (0.0, "教案与教学设计", "教学设计"),
    (0.0, "会议报道", "医药年会"),
    (0.2, "品牌宣传", "志愿服务品牌"),
)


def _sender(verdict, *, seen: list | None = None, raises: Exception | None = None):
    """假模型出口：记下每一次 (system, user)，返回给定裁决。"""

    async def chat(system: str, user: str, **kwargs):
        if seen is not None:
            seen.append((system, user, kwargs))
        if raises is not None:
            raise raises
        return verdict

    return chat


@pytest.fixture(autouse=True)
def _judge_switched_on(monkeypatch):
    """本文件的默认前提是"判定开着"。

    `tests/conftest.py` 把 `MINDMAP_EXTERNAL_JUDGE` 置 0（它会让既有那些按三段回放
    模型替身的用例多发一次调用），所以这里显式打开——否则每条用例都在测"关着"。
    """
    monkeypatch.setenv(external.JUDGE_ENV, "1")


def _filter(hits, *, goal: str = "蒲公英的传播", chat=None):
    return asyncio.run(external.filter_by_relevance(goal, hits, chat=chat))


# ---------------------------------------------------------------- 1 开关


def test_the_judge_is_on_by_default(monkeypatch):
    """线上默认**开**：它是那道缺陷的修复本身，关掉等于让线上继续长出别的蒲公英。"""
    monkeypatch.delenv(external.JUDGE_ENV, raising=False)
    assert external.judge_enabled() is True


@pytest.mark.parametrize("value", ["0", "off", "no", "false"])
def test_an_explicit_off_switch_is_off(monkeypatch, value):
    monkeypatch.setenv(external.JUDGE_ENV, value)
    assert external.judge_enabled() is False


def test_switched_off_makes_zero_model_calls(monkeypatch):
    """关着时一次调用都不发：这是"关掉 = 改动前"的第一条可执行证据。"""
    monkeypatch.setenv(external.JUDGE_ENV, "0")
    seen: list = []
    hits, report = _filter(_PUGONGYING, chat=_sender(_ALL_DROP, seen=seen))
    assert seen == []
    assert hits == list(_PUGONGYING) and report is None


# ---------------------------------------------------------------- 2 解析


def test_a_full_verdict_parses_into_ordered_items():
    judgement = external.parse_judgement(_ALL_DROP, len(_PUGONGYING))
    assert judgement is not None
    assert [item.id for item in judgement.items] == [f"m{i}" for i in range(1, 7)]
    assert judgement.items[1].score == pytest.approx(0.9)
    assert judgement.items[1].genre == "教案与教学设计"
    assert judgement.items[0].why == "抒情散文"


def test_the_items_are_sorted_by_id_even_when_the_model_orders_by_score():
    """模型常按分数从高到低写。下游日志要能与提示词里的编号逐行对上，所以按 id 排。"""
    shuffled = {"items": list(reversed(_ALL_DROP["items"]))}
    judgement = external.parse_judgement(shuffled, len(_PUGONGYING))
    assert judgement is not None
    assert [item.id for item in judgement.items] == [f"m{i}" for i in range(1, 7)]


def test_a_fenced_json_string_parses():
    """注入缝给的可能是原文（带 ``` 围栏）：与 `parse_model_json` 同一条容忍度。"""
    body = json.dumps(_ALL_DROP, ensure_ascii=False)
    judgement = external.parse_judgement(f"```json\n{body}\n```", len(_PUGONGYING))
    assert judgement is not None
    assert len(judgement.items) == 6


@pytest.mark.parametrize(
    "mutate, why",
    [
        (lambda v: v["items"].pop(), "漏掉一项（覆盖不全）"),
        (lambda v: v["items"].append({"id": "m9", "score": 0.9, "genre": "其他"}), "未知 id"),
        (lambda v: v["items"].append(dict(v["items"][0])), "重复 id"),
        (lambda v: v["items"][0].update({"score": 1.5}), "分数 > 1"),
        (lambda v: v["items"][0].update({"score": -0.1}), "分数 < 0"),
        (lambda v: v["items"][0].update({"score": "很高"}), "分数不是数"),
        (lambda v: v["items"][0].update({"score": True}), "分数是 bool"),
        (lambda v: v["items"][0].update({"genre": "科普文章"}), "体裁不在清单"),
        (lambda v: v.update({"items": "m1 相关"}), "items 不是数组"),
        (lambda v: [v.pop("items"), v.update({"relevant": ["m1"]})], "旧的二元形状"),
    ],
)
def test_illegal_verdicts_return_none(mutate, why):
    """任何一处不合法 → `None`（整批不裁）。**删错了材料用户看不见**，所以严进。"""
    payload = json.loads(json.dumps(_ALL_DROP))
    mutate(payload)
    assert external.parse_judgement(payload, len(_PUGONGYING)) is None, why


def test_a_missing_why_is_tolerated():
    """理由只进日志：缺它不作废整批，否则一个勤快的模型会因少写一个字段白判一遍。"""
    payload = {"items": [
        {"id": f"m{i}", "score": 0.0, "genre": "其他"} for i in range(1, 7)
    ]}
    judgement = external.parse_judgement(payload, len(_PUGONGYING))
    assert judgement is not None
    assert all(item.why == "" for item in judgement.items)


# ---------------------------------------------------------------- 3 裁剪


def test_the_threshold_keeps_only_the_ones_above_it():
    """阈值两侧各放一份：0.6 留、0.4 丢，边界由常量而不是模型决定。"""
    verdict = _verdict(
        (0.8, "研究论文", "讲的就是这件事"),
        (0.4, "研究论文", "只有关键词共现"),
    )
    hits, report = _filter(_PUGONGYING[:2], chat=_sender(verdict))
    assert [hit.title for hit in hits] == [_PUGONGYING[0].title]
    assert report is not None
    assert report["threshold"] == external.JUDGE_KEEP_SCORE
    assert report["dropped"] == 1


def test_the_threshold_line_itself_is_kept():
    """`>=` 而不是 `>`：正好等于阈值的那一份留下（线是"及格"，不是"超过"）。"""
    verdict = _verdict((external.JUDGE_KEEP_SCORE, "研究论文", "刚刚够"))
    hits, _report = _filter(_PUGONGYING[:1], chat=_sender(verdict))
    assert len(hits) == 1


@pytest.mark.parametrize("genre", sorted(external.JUDGE_ZERO_GENRES))
def test_the_zero_genres_are_dropped_even_with_a_perfect_score(genre):
    """**体裁优先于分数**：教案 / 文学赏析 / 机构介绍 / 品牌宣传 / 会议报道 一律清零。

    这条就是用户那句"教案也算偏题"的代码形态。它不靠提示词请求模型配合，而是
    `apply_judgement` 里的一个 `in` 判断——模型打 1.0 也进不去。
    """
    assert genre in external.JUDGE_ZERO_GENRES
    verdict = _verdict((1.0, genre, "写得很好但不是这件事"))
    hits, report = _filter(_PUGONGYING[:1], chat=_sender(verdict))
    assert hits == []
    assert report is not None and report["dropped"] == 1


def test_the_order_of_the_survivors_is_the_candidate_order():
    """留下的按**候选原序**，不按分数排：下游按顺序拼文件名与字数，重排会让读数漂。"""
    verdict = _verdict(
        (0.9, "研究论文", "很相关"),
        (0.0, "其他", "无关"),
        (0.6, "综述", "相关"),
    )
    hits, _report = _filter(_PUGONGYING[:3], chat=_sender(verdict))
    assert [hit.title for hit in hits] == [_PUGONGYING[0].title, _PUGONGYING[2].title]


def test_the_report_carries_every_score_and_genre():
    """`verdicts` 是"判官稳不稳定"的唯一可观测面：同一批材料跑两次，分数在阈值附近
    抖而 `kept` 相同，只有这一列能看出来。"""
    _hits, report = _filter(_PUGONGYING, chat=_sender(_ALL_DROP))
    assert report is not None
    assert len(report["verdicts"]) == 6
    assert report["verdicts"][1] == ("m2", pytest.approx(0.9), "教案与教学设计")


# ---------------------------------------------------------------- 4 全判无关


def test_when_everything_is_irrelevant_nothing_is_kept():
    """「蒲公英的传播」的判据：**0 份**。退化成纯主题生成，不崩、不跑题。

    这不是失败：0 份材料是材料入口已有的一条分支（`_intake` 的"没有材料"），而
    "没有材料"比"有错误的材料"干净。
    """
    hits, report = _filter(_PUGONGYING, chat=_sender(_ALL_DROP))
    assert hits == []
    assert report is not None
    assert report["kept"] == 0 and report["dropped"] == 6


# ---------------------------------------------------------------- 5 降级


def test_a_raising_sender_keeps_the_whole_batch():
    hits, report = _filter(_PUGONGYING, chat=_sender(None, raises=RuntimeError("boom")))
    assert hits == list(_PUGONGYING)
    assert report is not None and report["dropped"] == 0
    assert report["reason"] == "调用未给出可用裁决"


def test_a_timeout_keeps_the_whole_batch(monkeypatch):
    monkeypatch.setattr(external, "JUDGE_TIMEOUT_SECONDS", 0.01)

    async def slow(system: str, user: str, **kwargs):
        await asyncio.sleep(0.2)
        return _ALL_DROP

    hits, report = _filter(_PUGONGYING, chat=slow)
    assert hits == list(_PUGONGYING)
    assert report is not None and report["dropped"] == 0


def test_an_unparsable_answer_keeps_the_whole_batch():
    hits, report = _filter(_PUGONGYING, chat=_sender("这件事我觉得都还行"))
    assert hits == list(_PUGONGYING)
    assert report is not None and report["dropped"] == 0


def test_too_many_candidates_are_not_judged_at_all():
    """超过 `JUDGE_MAX_ITEMS` 不判（prompt 会随份数线性变长）：降级方向是"一份都不裁"。"""
    many = [_hit(f"材料 {index}") for index in range(external.JUDGE_MAX_ITEMS + 1)]
    seen: list = []
    hits, report = _filter(many, chat=_sender(_ALL_DROP, seen=seen))
    assert seen == [] and report is None and hits == many


# ---------------------------------------------------------------- 6 稳定性


def test_the_same_verdict_gives_the_same_kept_file_every_time():
    """★ 稳定性：同一份裁决跑 5 次，`kept` 的份数与内容**完全一致**。

    这就是"判官不稳定"那个缺陷的回归用例。二元分类版里，模型每一份都必须判一次
    翻转（同一个 prompt 两次跑出 KEPT 2 / KEPT 0）；分数化之后，留不留是 `kept =
    f(score, genre)` 这个纯函数，采样抖动只能改变分数、不能改变同一条分数线。
    """
    runs = []
    for _ in range(5):
        hits, report = _filter(_PUGONGYING, chat=_sender(_ALL_DROP))
        runs.append((tuple(hit.title for hit in hits), report["kept"]))
    assert runs[0] == ((), 0)
    assert len(set(runs)) == 1


def test_a_survivor_batch_is_stable_too():
    """有留存时同样稳定：三份 0.8 / 0.7 / 0.3，5 次都是前两份、同一个顺序。"""
    verdict = _verdict(
        (0.8, "研究论文", "很相关"),
        (0.7, "综述", "相关"),
        (0.3, "其他", "边缘之下"),
    )
    runs = []
    for _ in range(5):
        hits, _report = _filter(_PUGONGYING[:3], chat=_sender(verdict))
        runs.append(tuple(hit.title for hit in hits))
    assert len(set(runs)) == 1
    assert runs[0] == (_PUGONGYING[0].title, _PUGONGYING[1].title)


# ---------------------------------------------------------------- 7 提示词


def test_the_prompt_asks_for_scores_and_a_closed_genre_list():
    """十个体裁、0.5 那条线、`items` 形状：三样都是解析器的前提，缺一条就是整批不裁。"""
    prompt = external.JUDGE_SYSTEM
    assert all(genre in prompt for genre in external.JUDGE_GENRES)
    assert str(external.JUDGE_KEEP_SCORE) in prompt
    assert '"items"' in prompt
    assert "score" in prompt and "genre" in prompt


def test_the_prompt_no_longer_uses_the_binary_shape():
    """旧的 `relevant` / `irrelevant` 两个键必须消失：留着会让模型按旧形状回答，
    而新解析器对那种形状一律判不合法 —— 那等于每次都白花一次调用。"""
    assert "relevant" not in external.JUDGE_SYSTEM
    assert "irrelevant" not in external.JUDGE_SYSTEM


def test_the_genre_gate_is_a_subset_of_the_listed_genres():
    """清零清单必须是清单的子集：写成清单外的名字，那道 `in` 判断永远不命中。"""
    assert external.JUDGE_ZERO_GENRES <= set(external.JUDGE_GENRES)


def test_the_user_message_carries_the_question_and_every_material_id():
    seen: list = []
    _filter(_PUGONGYING, chat=_sender(_ALL_DROP, seen=seen))
    assert len(seen) == 1
    _system, user, _kwargs = seen[0]
    assert "蒲公英的传播" in user
    for index in range(1, 7):
        assert f"m{index} " in user
