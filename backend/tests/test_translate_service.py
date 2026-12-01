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
from app.generation.service import GenerationError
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
    monkeypatch.setattr(service, "BATCH_SIZE", 1)
    record = repository.create_map(_tree("甲", "乙"), owner="user:t1")
    report = _run(record.id, TranslateRequest(lang="en"))
    assert report.batches == 3, "根 + 两个分支，每批一个"
    assert report.translated == 2
    assert len(report.failures) == 1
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
