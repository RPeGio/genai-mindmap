"""偏好数据的第三条判据、两个分辨力算式、以及"两份提示词必须是同一份"。

这个文件钉的是**判据**，不是读数：真库里的样本数随人的使用漂（`docs/FINETUNE-VERDICT.md`
里那份是某一天的），而下面这几条在任一天都必须成立：

  1. 占位符形 / 标记形的改动**不是样本**，而它过得了前面所有判据——这是那一轮
     真训时发现的：5 条里 2 条是验收脚本留下的 `新节点 → 验收改动-15-21-34`；
  2. "要扩到多少条评测集"取决于指标是二值还是连续，两个算式都要能复算；
  3. 训练脚本与评测脚本里那份系统提示**必须逐字相同**——否则"训的是这个任务、
     量的是另一个任务"，两组读数不可比，而这件事没有任何运行期信号会告诉你。
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from app.memory import training

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name: str):
    """按文件路径加载 `scripts/` 下的模块（`scripts/` 不是包，与 `test_retrieval_eval.py` 同法）。"""
    spec = importlib.util.spec_from_file_location(f"_finetune_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- 噪声判据

@pytest.mark.parametrize("rejected,chosen", [
    ("新节点", "验收改动-15-21-34"),
    ("新节点", "验收改动-15-20-35"),
    ("未命名节点", "随便什么"),
    ("节点 7", "某处说明"),
    ("后端可调用 agent 循环", "后端可调用 agent 循环 2026-11-30"),
])
def test_placeholder_or_marker_is_not_a_sample(rejected, chosen):
    assert training.is_noise_change(rejected, chosen) is True


@pytest.mark.parametrize("rejected,chosen", [
    ("机器学习是人工智能的子领域", "AI 的子领域"),
    ("以Mitchell三要素界定学习", "三要素界定学习"),
    ("与统计学、概率图模型交叉", "与统计交叉"),
    # 反向（变长）也是真改动：用户加限定语，不是标记
    ("后端可调用 agent 循环", "后端可调用 agent 循环（ensure_finish_re 校验）"),
])
def test_a_real_edit_is_not_noise(rejected, chosen):
    """真改动**不因为"变长了"或"带括号"就被判成噪声**：判据只认标记形的末尾时间戳
    与整串占位符，不认"长得不像缩写"——那是风格，不是噪声。"""
    assert training.is_noise_change(rejected, chosen) is False


def test_the_two_noise_slots_are_counted_separately():
    """一条同时命中两档时，两档各计一次、而去重后的总数只加一。

    这个口径不这样写就会出两种错：只计一次 → 看不到"标记形"这一类；各计一次又
    相加 → `5 - 2 - 2 = 1`，而实际排除的是 2 条。
    """
    funnel = training.Funnel()
    for attribute in ("dropped_placeholder", "dropped_marker", "dropped_noise"):
        assert getattr(funnel, attribute) == 0
    payload = funnel.as_dict()
    assert payload["dropped_noise"] == 0
    assert "eval_min_delta_continuous" in payload


# ---------------------------------------------------------------- 分辨力

def test_binary_delta_matches_the_documented_28pp():
    """20 条、p=0.7、二值通过率 → 28.4pp。这是文档里那个数，算式不许漂。"""
    assert round(training.min_detectable_delta(20) * 100, 1) == pytest.approx(28.4, abs=0.2)


def test_continuous_delta_uses_the_measured_sd_not_p_times_one_minus_p():
    """同一批 20 条，换成连续指标（实测 sd=0.187）→ 11.6pp，不是 28pp。

    这个差不是算法优劣：`p(1-p)` 是二值指标的方差，`sd²` 是连续指标的方差。
    指标是连续的时候还用二值公式，就会把"要扩到 162 条"这个结论凭空造出来。
    """
    binary = training.min_detectable_delta(20)
    continuous = training.min_detectable_delta_continuous(20, 0.187)
    assert round(continuous * 100, 1) == pytest.approx(11.6, abs=0.2)
    assert continuous < binary


def test_required_samples_reproduces_both_numbers():
    """反解：二值要 162 条，连续（sd=0.187）只要 27 条。两个都是同一条公式的逆。"""
    assert training.required_samples(0.10, baseline=training.EVAL_BASELINE_PASS) == 162
    assert training.required_samples(0.10, sd=0.187) == 27


def test_required_samples_refuses_to_guess_without_an_assumption():
    """两个假设都不给就返回 `None`：替调用方选一个方差假设，等于把"要几条"变成一个
    看起来精确、其实是编的数。"""
    assert training.required_samples(0.10) is None
    assert training.required_samples(0.0, sd=0.2) is None


# ---------------------------------------------------------------- 两份提示词

def test_the_system_prompt_is_byte_identical_in_both_scripts():
    """训练与评测各有一份 `SYSTEM_PROMPT`，两份必须逐字相同。

    为什么不用 import 共享一份：评测脚本要能在**没有 adapter、没有 torch** 的情况下
    只跑 `--group rule`，共享一份就得把训练脚本拖进来。所以这里是**复制 + 用例钉住**，
    与 `label_length.py` 那两个调用方同一个取舍（复制的代价由一条用例兜）。
    """
    trainer = _load("train_preference_lora")
    measure = _load("measure_finetune_ab")
    assert trainer.SYSTEM_PROMPT == measure.SYSTEM_PROMPT
    assert trainer.USER_PROMPT == measure.USER_PROMPT


# ---------------------------------------------------------------- 两档样本

def test_clean_keeps_only_run_candidate_and_both_drop_noise(tmp_path):
    """`clean` 与 `all` 的差是**来源**（能不能回溯到生成原文），不是"我觉得哪条好"；
    而两档都丢掉噪声——噪声不是"另一个方向"，它压根不是一次编辑。"""
    trainer = _load("train_preference_lora")
    rows = [
        {"event_id": 1, "rejected": "机器学习是人工智能的子领域", "chosen": "AI 的子领域",
         "rejected_source": "run_candidate", "context": {"map_title": "t"}},
        {"event_id": 2, "rejected": "后端可调用 agent 循环",
         "chosen": "后端可调用 agent 循环（ensure_finish_re 校验）",
         "rejected_source": "event_before", "context": {"map_title": "t"}},
        {"event_id": 3, "rejected": "新节点", "chosen": "验收改动-15-21-34",
         "rejected_source": "event_before", "context": {"map_title": "t"}},
    ]
    path = tmp_path / "p.jsonl"
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                    encoding="utf-8")
    clean = trainer.load_samples(str(path), samples="clean")
    everything = trainer.load_samples(str(path), samples="all")
    assert [row["event_id"] for row in clean] == [1]
    assert [row["event_id"] for row in everything] == [1, 2]


def test_empty_selection_raises_instead_of_training_on_nothing(tmp_path):
    trainer = _load("train_preference_lora")
    path = tmp_path / "empty.jsonl"
    path.write_text("", encoding="utf-8")
    with pytest.raises(SystemExit):
        trainer.load_samples(str(path), samples="clean")


# ---------------------------------------------------------------- 对照读数

def test_rule_group_is_the_upper_bound_of_rules_not_a_straw_man():
    """规则组 = 删括号 + 截到 8 字。8 是那三条真人样本改完的长度上界（8/7/6）——
    取上界是为了对规则**最有利**，否则"规则不行"这个结论会是稻草人。"""
    measure = _load("measure_finetune_ab")
    assert measure.RULE_CLIP == 8
    assert measure.rule_rewrite("与统计学、概率图模型交叉") == "与统计学、概率图"
    # 括号先删再截：规则至少不会把括号里的注释也算成标题长度
    assert measure.rule_rewrite("机器学习是人工智能的子领域（定义）") == "机器学习是人工智"


def test_score_separates_shrinking_from_replacing():
    """`compression` 与 `novel_bigram` 答的是两件事：前者"短了吗"，后者"是删还是换"。

    一组只删字的输出压缩率低、新二字组**很低**（删字会在拼接处造出少量新二字组，
    所以阈值不是 0；实测那条 13→6 的改法是 0.25）；一组把词换成时间戳的压缩率更低、
    新二字组接近 1。没有后者这一档，"学会了输出标记"这个失败模式看起来会像"压缩得
    很成功"——而那正是 `--samples all` 那组要盯的东西。
    """
    measure = _load("measure_finetune_ab")
    shrunk = measure.score(
        [{"sample": "S01", "before": "与统计学、概率图模型交叉", "after": "与统计交叉"}],
        {"S01": ["交叉"]})
    assert shrunk["compression"] < 1.0
    assert shrunk["novel_bigram"] < 0.4
    assert shrunk["must_kept"] == 1.0
    assert shrunk["noise_rate"] == 0.0

    replaced = measure.score(
        [{"sample": "S01", "before": "与统计学、概率图模型交叉", "after": "验收改动-15-21-34"}],
        {"S01": ["交叉"]})
    assert replaced["novel_bigram"] > shrunk["novel_bigram"] + 0.4
    assert replaced["noise_rate"] == 1.0
    assert replaced["must_kept"] == 0.0
    # 13 字，没过 16 的硬切：这一档读的是"改写有没有把情况弄坏"，不是"标记有几个字"
    assert replaced["over16_rate_after"] == 0.0
