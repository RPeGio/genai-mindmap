"""翻译的编排层：**幂等**、**检测不喂模型**、**术语塞提示词**、**stale 是算出来的**。

这份用例钉的每一条都能在界面上说出后果：

1. 重复点"翻译成英文"不该重复付钱（`translated=0, calls=0`）。
2. `force` 只表示"连没过期的也重来"，它不给同语言开任何后门（中文再译成中文没有
   意义，而"改写"正是这一件要防的事）。
3. 检测不可信时**照翻**：`Node.js` 被判 `en` 只有 `LATIN_BARE_CONFIDENCE`，而它
   可能是"英文标题"，也可能是"中文图里的技术名词"——不翻的后果是英文图里留着中文。
4. **提示词里不出现源语言**（`test_prompt_never_declares_the_source_language`）。
   这是"把中文当日文"那条失效形态的全部防线：不告诉模型源语言，它看原文自己判断。
5. 术语表塞进提示词，漏用要在回执里列出来（不硬拒，但要能被看见）。
6. 源文案改了之后译文**不删不重译**，读出来标 stale——这是防漂移那条要求的落点。

**中心主题也是节点**：`iter_nodes` 从 `roots()` 起，树的那一版就是 `content.root`
本身。所以 `_tree("甲")` 是**两个**节点（根 + 甲），下面每一条数都按这个口径写。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.contracts.mindmap import FlowContent, MindMapContent
from app.contracts.translate import GlossaryTerm, TranslateRequest
from app.generation.service import (
    FreeQuotaExhausted,
    GenerationError,
    ModelNotConfigured,
    SalvagedOutput,
)
from app.mindmaps import repository
from app.translate import glossary as glossary_module
from app.translate import service, store


def _tree(*labels: str, detail: str | None = None) -> MindMapContent:
    """一张树图：中心主题 `r` + 每个 label 一个一级分支。"""
    return MindMapContent.model_validate({
        "title": "图",
        "root": {"id": "r", "label": "根", "children": [
            {"id": f"n{index}", "label": label, "detail": detail}
            for index, label in enumerate(labels)]},
    })


def _flow(label: str) -> FlowContent:
    return FlowContent.model_validate({
        "title": "流程",
        "stages": [{"id": "s1", "root": {"id": "p1", "label": label, "children": []}}],
    })


class _FakeChat:
    """模型替身：按输入回落一份"译文"，并记下每一次的提示词。

    它**故意保留 `EN::` 前缀**，于是"哪几条真的被落库"一眼看得出来；需要模拟不守规矩
    的模型时用 `mutate` 改那份输出。
    """

    def __init__(self, mutate=None) -> None:
        self.calls: list[dict] = []
        self.mutate = mutate

    async def __call__(self, system: str, user: str, **_kwargs) -> dict:
        self.calls.append({"system": system, "user": user})
        payload = json.loads(user.split("\n\n")[-1])
        items = [{"id": item["id"], "label": f"EN::{item['label']}",
                  "detail": None if item["detail"] is None else f"EN::{item['detail']}"}
                 for item in payload["items"]]
        if self.mutate is not None:
            items = self.mutate(items)
        return {"items": items}


@pytest.fixture()
def fake_chat(monkeypatch):
    fake = _FakeChat()
    monkeypatch.setattr(service, "chat_async", fake)
    return fake


def _run(map_id: str, request: TranslateRequest):
    return asyncio.run(service.translate_map(map_id, request))


def test_translations_land_and_the_report_counts_them(fake_chat):
    record = repository.create_map(_tree("服务器扩容", "缓存命中率"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.translated == 3, "根 + 两个分支"
    assert report.considered == 3
    assert report.calls == 1
    rows = store.load_translations(record.id, "en")
    assert rows["n0"].label == "EN::服务器扩容"
    assert rows["n0"].source_lang == "zh"
    assert rows["n0"].source_hash == store.source_hash_of("服务器扩容", None)
    assert rows["r"].label == "EN::根", "中心主题也要译：它画在画布正中间"


def test_second_run_is_free(fake_chat):
    """幂等的判据只有一条：没过期的译文不重译。"""
    record = repository.create_map(_tree("服务器扩容"), owner="user:t1")
    _run(record.id, TranslateRequest(lang="en"))
    again = _run(record.id, TranslateRequest(lang="en"))
    assert (again.translated, again.skipped, again.calls) == (0, 2, 0)


def test_force_redoes_fresh_rows(fake_chat):
    record = repository.create_map(_tree("服务器扩容"), owner="user:t1")
    _run(record.id, TranslateRequest(lang="en"))
    forced = _run(record.id, TranslateRequest(lang="en", force=True))
    assert (forced.translated, forced.calls) == (2, 1)


def test_source_language_equal_to_target_is_skipped(fake_chat):
    """中文图译成中文：不翻，也不花钱。`force` 同样不翻——那只会得到一次改写。"""
    record = repository.create_map(_tree("服务器扩容"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="zh", force=True))
    assert (report.translated, report.skipped, report.calls) == (0, 2, 0)


def test_unconfident_detection_still_translates(fake_chat):
    """`Node.js` 判成 `en` 只有 `LATIN_BARE_CONFIDENCE`，够不上跳过翻译的门槛——照翻。"""
    record = repository.create_map(_tree("Node.js"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.translated == 2
    assert set(store.load_translations(record.id, "en")) == {"r", "n0"}


def test_subset_limits_the_scope(fake_chat):
    """`node_ids` 给了就只翻它们——大图上"只改了一支"是常态。"""
    record = repository.create_map(_tree("甲", "乙", "丙"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en", node_ids=["n1"]))
    assert report.translated == 1
    assert set(store.load_translations(record.id, "en")) == {"n1"}


def test_prompt_never_declares_the_source_language(fake_chat):
    """**这条是"把中文当日文"那条失效形态的全部防线。**

    提示词里只有目标语言；源语言一个字都不出现。模型看原文自己判断，于是检测错
    的后果从"译错语言"降到"多翻一次"。
    """
    record = repository.create_map(_tree("服务器扩容"), owner="user:t1")
    _run(record.id, TranslateRequest(lang="en"))
    call = fake_chat.calls[0]
    prompt = call["system"] + call["user"]
    assert "源语言" not in prompt
    assert "source_language" not in prompt
    payload = json.loads(call["user"].split("\n\n")[-1])
    assert "zh" not in payload["target_language"]
    assert "英语" in prompt and "en" in prompt


def test_glossary_goes_into_the_prompt(fake_chat):
    record = repository.create_map(_tree("思维导图里的节点"), owner="user:t1")
    store.replace_glossary(record.id, "en", [
        GlossaryTerm(source_term="思维导图", target_term="mind map"),
        GlossaryTerm(source_term="节点", target_term="node"),
    ])
    report = _run(record.id, TranslateRequest(lang="en"))
    user = fake_chat.calls[0]["user"]
    assert glossary_module.prompt_block([]) == "", "没有术语表就不该有一段空抬头"
    assert "思维导图 → mind map" in user
    assert "节点 → node" in user
    assert report.glossary_used == 2


def test_glossary_miss_is_reported_not_rejected(monkeypatch):
    """模型没用规定的译法：**照落，但报出来**。

    这条判据的边界写在 `translate/glossary.py`：子串查得出"用没用"，查不出"用得
    对不对"。所以它是回执上的一条清单，不是一次硬拒。
    """
    fake = _FakeChat(mutate=lambda items: [
        {"id": item["id"], "label": "a diagram node", "detail": None} for item in items])
    monkeypatch.setattr(service, "chat_async", fake)
    record = repository.create_map(_tree("思维导图里的节点"), owner="user:t1")
    store.replace_glossary(record.id, "en", [
        GlossaryTerm(source_term="思维导图", target_term="mind map")])
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.translated == 2, "漏用术语不是硬拒"
    assert report.glossary_missed == ["思维导图"]


def test_identifier_rewritten_is_reported(monkeypatch):
    """标识符不许被译：`Node.js` 在译文里必须原样出现。这是"只译不改写"唯一能
    机械验的那一半。"""
    fake = _FakeChat(mutate=lambda items: [
        {"id": item["id"], "label": "节点.js 运行环境", "detail": None} for item in items])
    monkeypatch.setattr(service, "chat_async", fake)
    record = repository.create_map(_tree("Node.js 运行环境"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.rewritten_tokens == ["Node.js"]


def test_identifier_kept_is_not_reported(fake_chat):
    record = repository.create_map(_tree("Node.js 运行环境"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.rewritten_tokens == []


def test_missing_item_is_reported_and_the_rest_land(monkeypatch):
    """缺一条：其余照落，缺的那条进 failures。整批否决会让一张图反复失败，而缺行
    下一轮会自动被选中（缺行就是 missing）。"""
    fake = _FakeChat(mutate=lambda items: items[:1])
    monkeypatch.setattr(service, "chat_async", fake)
    record = repository.create_map(_tree("甲", "乙"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.translated == 1
    assert [failure.node_ids for failure in report.failures] == [["n0", "n1"]]


def test_unknown_id_in_the_output_is_dropped(monkeypatch):
    """模型编出来的 id：丢掉，且**不记失败**——它不来自输入，回执里报一个用户不认识
    的 id 只会制造疑问。"""
    fake = _FakeChat(mutate=lambda items: items + [
        {"id": "ghost", "label": "Ghost", "detail": None}])
    monkeypatch.setattr(service, "chat_async", fake)
    record = repository.create_map(_tree("甲"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.translated == 2
    assert report.failures == []


def test_batch_failure_does_not_kill_the_run(monkeypatch):
    """一批撞上模型错误：那一批不落库、记 failure，其它批照常。"""
    calls: list[int] = []

    async def flaky(system: str, user: str, **_kwargs) -> dict:
        calls.append(1)
        if len(calls) == 1:
            raise GenerationError("上游 503")
        payload = json.loads(user.split("\n\n")[-1])
        return {"items": [{"id": item["id"], "label": "EN::" + item["label"], "detail": None}
                          for item in payload["items"]]}

    monkeypatch.setattr(service, "chat_async", flaky)
    monkeypatch.setattr(service, "BATCH_MAX_ITEMS", 1)
    record = repository.create_map(_tree("甲", "乙"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.batches == 3, "根 + 两个分支，每批一个"
    assert report.translated == 2
    assert len(report.failures) == 1
    assert report.retries == 0, "一条一批失败没有可缩小的余地，折半不该发生"
    assert set(store.load_translations(record.id, "en")) == {"n0", "n1"}


def test_long_detail_only_translates_the_title(fake_chat):
    """两千字的说明不属于"节点短标题翻译"，只译标题，且**报出来**。"""
    record = repository.create_map(_tree("甲", detail="字" * (service.DETAIL_LIMIT + 1)),
                                  owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.detail_deferred == 1, "只有 n0 带了那段长说明"
    assert store.load_translations(record.id, "en")["n0"].detail is None


def test_view_is_stale_after_the_source_changes(fake_chat):
    """改一次源文案 → 旧译文标 stale，**不删也不自动重译**（防漂移那条要求的落点）。"""
    record = repository.create_map(_tree("旧标题"), owner="user:t1")
    _run(record.id, TranslateRequest(lang="en"))
    assert service.view(record.id, "en").stale == 0
    repository.update_map(record.id, record.version, _tree("新标题"), owner="user:t1")
    after = service.view(record.id, "en")
    assert after.stale == 1
    assert after.translated == 2, "译文还在——标 stale 不删"
    assert store.load_translations(record.id, "en")["n0"].label == "EN::旧标题"


def test_view_counts_missing_and_total(fake_chat):
    record = repository.create_map(_tree("甲", "乙", "丙"), owner="user:t1")
    _run(record.id, TranslateRequest(lang="en", node_ids=["n0"]))
    view = service.view(record.id, "en")
    assert (view.total, view.translated, view.missing) == (4, 1, 3)


def test_view_marks_orphaned_translations_stale(fake_chat):
    """节点被删掉之后那条译文还在：它的源文案已经不在，所以它当然不再作数。"""
    record = repository.create_map(_tree("甲", "乙"), owner="user:t1")
    _run(record.id, TranslateRequest(lang="en"))
    repository.update_map(record.id, record.version, _tree("甲"), owner="user:t1")
    view = service.view(record.id, "en")
    assert view.total == 2
    assert view.stale == 1, "被删掉的是 n1"
    assert {item.node_id for item in view.nodes} == {"r", "n0", "n1"}


def test_flow_shapes_are_translated_too(fake_chat):
    """三种图型共用 `Node`，译文那条路也只认 `Node` —— 流程图要一起成立。"""
    record = repository.create_map(_flow("提交"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.translated == 1
    assert store.load_translations(record.id, "en")["p1"].label == "EN::提交"


def test_missing_map_raises_lookup():
    with pytest.raises(LookupError):
        _run("nope", TranslateRequest(lang="en"))
    with pytest.raises(LookupError):
        service.view("nope", "en")


# ---------------------------------------------------------------------------
# 切批按字数、撞上限折半：这一组钉的是"121 节点的图只译成 81 条、再点还是 81"
# ---------------------------------------------------------------------------


def _candidates(count: int, chars: int) -> list:
    """`count` 条候选，每条正文 `chars` 个字（标题只占一个字，正文是字数的主体）。"""
    return [service._Candidate(node_id=f"x{index}", label="标", detail="字" * chars,
                               source_hash="h", source_lang="zh", confidence=1.0)
            for index in range(count)]


def test_batches_are_cut_by_characters_not_by_count():
    """**判据是输入字数**：12 条 × 501 字在 2000 字的闸下只能切出 3 条一批。

    按条数切（旧版 `BATCH_SIZE=40`）会把 5055 字的那个真实批次当一批发出去，输出
    撞 4096 token 被硬切、整批作废——这正是 121 条只落 81 条的那一堵墙。
    """
    pieces = service.split_batches(_candidates(12, 500))
    assert [len(piece) for piece in pieces] == [3, 3, 3, 3], "2000 字 / 501 字 = 3 条一批"
    assert sum(len(piece) for piece in pieces) == 12, "一条都不许丢"


def test_a_single_long_node_gets_its_own_batch():
    """单条就超闸时它独占一批：一条节点不能劈开，而塞进任何一批都只会拖累那一批。"""
    pieces = service.split_batches(_candidates(2, service.BATCH_MAX_CHARS + 100))
    assert [len(piece) for piece in pieces] == [1, 1]


def test_count_cap_still_guards_short_titles():
    """字数闸之外还有条数护栏：全是九字标题时一批不许塞成几百条。"""
    pieces = service.split_batches(_candidates(service.BATCH_MAX_ITEMS + 5, 8))
    assert [len(piece) for piece in pieces] == [service.BATCH_MAX_ITEMS, 5]


def test_truncation_halves_the_batch_until_it_fits(monkeypatch):
    """**这条是那个缺陷的反面**：撞上限不再整批作废，而是折半重来，直到装得下。

    替身模拟的正是真实那堵墙——"一批超过 6 条，输出就撞 `max_tokens` 被切"。
    旧实现下这 12 条会整批失败（译 0 条），而用户再点一次还是同一批、还是失败。
    """
    wall = 6
    seen: list[int] = []

    async def wall_chat(system: str, user: str, **_kwargs) -> dict:
        payload = json.loads(user.split("\n\n")[-1])
        items = payload["items"]
        seen.append(len(items))
        if len(items) > wall:
            raise GenerationError("模型输出撞上长度上限被截断，结果不完整，请重试")
        return {"items": [{"id": item["id"], "label": "EN::" + item["label"],
                           "detail": None if item["detail"] is None else "EN::" + item["detail"]}
                          for item in items]}

    monkeypatch.setattr(service, "chat_async", wall_chat)
    record = repository.create_map(_tree(*[f"标题{index}" for index in range(11)]),
                                  owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.translated == 12, "根 + 11 个分支，一条都不许少"
    assert report.failures == []
    assert report.retries == 1, "12 条劈成 6+6 就装下了"
    assert max(seen) == 12 and min(seen) == 6
    assert len(store.load_translations(record.id, "en")) == 12


def test_one_node_still_hitting_the_wall_is_the_only_real_failure(monkeypatch):
    """**最小到 1 条还失败**才是真失败——那时确实没有更小的单位了，要让人看见。"""

    async def always_fails(system: str, user: str, **_kwargs) -> dict:
        raise GenerationError("上游 503")

    monkeypatch.setattr(service, "chat_async", always_fails)
    record = repository.create_map(_tree("甲"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert (report.translated, report.retries) == (0, 1), "2 条 → 1+1，只折半一次"
    assert sorted(report.failures[0].node_ids + report.failures[1].node_ids) == ["n0", "r"]
    assert report.calls == 3, "2 条那次 + 两条各一次"


def test_configuration_errors_do_not_halve(monkeypatch):
    """模型没配：折半只会把一次失败变成六次白等。判类型，不判文案。"""
    calls: list[int] = []

    async def unconfigured(system: str, user: str, **_kwargs) -> dict:
        calls.append(1)
        raise ModelNotConfigured("没有配置模型密钥")

    monkeypatch.setattr(service, "chat_async", unconfigured)
    record = repository.create_map(_tree("甲", "乙", "丙"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert len(calls) == 1, "一批整体记失败，不折半"
    assert report.retries == 0
    assert len(report.failures) == 1
    assert len(report.failures[0].node_ids) == 4


def test_free_quota_exhausted_does_not_halve(monkeypatch):
    async def exhausted(system: str, user: str, **_kwargs) -> dict:
        raise FreeQuotaExhausted("免费额度用完了", retry_after=3600)

    monkeypatch.setattr(service, "chat_async", exhausted)
    record = repository.create_map(_tree("甲"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert (report.calls, report.retries, len(report.failures)) == (1, 0, 1)


def test_partial_output_keeps_what_arrived_and_retries_the_rest(monkeypatch):
    """输出被截断但回收出了前几条：**已回收的照落**，剩下那一半再折半重来。"""
    calls: list[int] = []

    async def half_output(system: str, user: str, **_kwargs) -> dict:
        payload = json.loads(user.split("\n\n")[-1])
        calls.append(len(payload["items"]))
        keep = payload["items"] if len(payload["items"]) <= 1 else payload["items"][:1]
        return SalvagedOutput({"items": [
            {"id": item["id"], "label": "EN::" + item["label"],
             "detail": None if item["detail"] is None else "EN::" + item["detail"]}
            for item in keep]})

    monkeypatch.setattr(service, "chat_async", half_output)
    record = repository.create_map(_tree("甲"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.translated == 2, "2 条那条给出第一条，剩下 1 条再来一次"
    assert report.failures == [], "截断后的尾巴不算失败：它只是还没译"
    assert calls == [2, 1]
