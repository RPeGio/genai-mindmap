#!/usr/bin/env python
"""把"微调值不值"变成一组可重跑的读数：同一批真树、五种改法、一套指标。

## 它量的那个问题，和它不量的那个

`docs/SCOPE.md` §3.3 的判词是"料不够 + 评测分辨力不够，所以本期不交付"。那是判定。
这个脚本量的是**判定底下的那层事实**：

    在真库已有的 20 棵验收树上（1133 个 label），把同一批 3~4 条偏好样本
      - 写成提示词里的示例（few-shot）
      - 训成一个 LoRA adapter
      - 写成一条后处理规则
    三者分别能把 label 压到多短、压坏多少、以及"多喂一条反向样本"会让它变成什么样。

**它不量"生成整棵树的准确率"。** 那需要 20 条材料各跑一次完整生成（要模型 key、
要几分钟一次、而且 `docs/TRAINING-SAMPLES.md` §4.2 已经算过它的分辨力是 28pp）。
这里把任务切到**节点级改写**——偏好样本本身的形态就是节点级，而节点级样本单位
是 1133 个而不是 20 个。**换指标与换样本单位，比扩材料便宜得多**，而这一条正是
`docs/FINETUNE-VERDICT.md` 要回答的那一问。

## 五组，为什么是这五组

| 组 | 它代表什么 | 为什么必须在这里 |
|---|---|---|
| `base` | 什么都不做 | 没有它就是"训完好看但不知道原来什么样" |
| `fewshot` | 把样本塞进提示词 | 用户问的那条：**它是不是已经拿到 80% 的效果** |
| `lora-clean` | 只用能回溯到生成原文的样本 | 微调的"最有利情形" |
| `lora-all` | 多喂一条 `event_before` | 微调的"照单全收情形" |
| `rule` | 截断 + 删括号 | 规则的上限，而它不需要模型 |

## 指标为什么是这几个

偏好数据教的东西是"**变短，但不许改意思**"。所以每一组都要同时报两侧：

  - `compression` = 改写后字长 / 改写前字长。**越小越贴近用户偏好**；
  - `novel_bigram` = 输出里原 label 没有的二字组占比。**它是"替换/幻觉"的读数**：
    真实用户的改法（13→8、15→7）里，绝大部分是**删**，新增极少；而一个学会了
    "输出时间戳"的模型会在这里爆表；
  - `must_kept` = 原 label 含 `acc_samples.json` 关键词的那些，改写后关键词还在的比例。
    `must` 是那个验收集自带的判据，这里不复用它的"覆盖率"口径（那看整棵树，而 label
    改写不动 `detail`，覆盖率几乎不会变），只借它的**词表**；
  - `noise_rate` = 输出是占位符/时间戳标记的比例。这是 `lora-all` 那组的**定向读法**。
  - `over16` = 超过生成侧硬切上限（`GENERATED_LABEL_MAX_CHARS = 16`）的比例。改写
    如果把它推**高**，那这个 adapter 就是负收益，不管别的好看多少。

## 跑法

```bash
cd backend
python scripts/measure_finetune_ab.py --group rule,base            # 不需要模型
python scripts/measure_finetune_ab.py --group fewshot,lora-clean,lora-all
python scripts/measure_finetune_ab.py --group all --limit 300      # 抽样快跑
```

产物落在 `data/finetune/ab/*.json`（`data/` 已在 `gitignore`）。**模型文件与产物都
不进仓库**，但读数会被抄进 `docs/FINETUNE-VERDICT.md`，每条都带一条命令。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import pathlib
import re
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.dirname(os.path.abspath(__file__))
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

BACKEND = pathlib.Path(__file__).resolve().parents[1]
TREES = BACKEND / "data" / "acc_trees"
ACC_SAMPLES = BACKEND / "scripts" / "acc_samples.json"
DEFAULT_DATA = BACKEND / "data" / "training" / "preferences.jsonl"
#: 微调产物（权重 / adapter / 读数）都在**仓库根的 `data/finetune/`**，不在
#: `backend/data/` 下。两个默认值必须同源：`--model` 早就是 `BACKEND.parent`，
#: 而 adapter 那一行原先是 `BACKEND`——于是默认跑法去找
#: `backend/data/finetune/adapters/lora-clean/adapter.pt`，那里什么都没有，
#: 脚本会**静默跳过每个 lora 组**并输出一张只有基线的表。这条不是风格问题：
#: 跳过时打印的是 `跳过 lora-clean：… 不存在`，混在一屏 `Loading weights` 里，
#: 看起来像"这组没训过"，而不像"路径配错了"。（2026-12-01 修）
FINETUNE_ROOT = BACKEND.parent / "data" / "finetune"
DEFAULT_ADAPTERS = FINETUNE_ROOT / "adapters"
DEFAULT_OUT = FINETUNE_ROOT / "ab"

#: 与 `scripts/train_preference_lora.py::SYSTEM_PROMPT` **逐字相同**。两份必须一样，
#: 否则"训的是这个任务、量的是另一个任务"。`tests/test_training_finetune.py` 钉这一条。
SYSTEM_PROMPT = (
    "你是中文思维导图的节点标题编辑器。用户会把模型生成的标题改短：删掉修饰性成分"
    "（如「是……的子领域」「以……界定」「与……、……交叉」），保留核心名词短语。"
    "只输出改写后的标题本身，不要引号、不要解释、不要序号。"
)

USER_PROMPT = "图标题：{map_title}\n父节点：{parent}\n同级：{siblings}\n原标题：{label}"

#: 生成侧硬切（`app/generation/service.py` 的 `GENERATED_LABEL_MAX_CHARS` 同一件事）。
#: 不 import 那个常量：它属于生成链路，而这个脚本测的是"改写会不会把情况弄坏"，
#: 写死一个数才能让读数在生成侧改动时**保持不变**——读数跟着被测对象漂，就是没读数。
GENERATED_LABEL_MAX_CHARS = 16

#: 规则组：删括号注释 + 截到 8 字。8 是从偏好样本里那三条"用户改完的长度"取的上界
#: （8 / 7 / 6），取上界是为了对规则最有利。
RULE_CLIP = 8

_BRACKET = re.compile(r"[（(][^）)]*[）)]")
_NOISE = re.compile(r"^\s*(新节点|未命名(节点)?|节点\s*\d*|待补充)\s*$|\d{1,2}[-_:.]\d{1,2}[-_:.]\d{1,2}\s*$",
                    re.IGNORECASE)


def walk(node):
    yield node
    for child in node.get("children") or []:
        yield from walk(child)


def trees() -> list[dict]:
    """20 棵验收树。缺一棵就报缺，不静默少算。``"""
    found = []
    for path in sorted(TREES.glob("S*.json")):
        body = json.loads(path.read_text(encoding="utf-8"))
        body["_id"] = path.stem
        found.append(body)
    if len(found) < 10:
        raise SystemExit(
            f"{TREES} 下只有 {len(found)} 棵树。先跑一次验收把它们生成出来：\n"
            f"  python scripts/measure_acceptance.py --limit 20"
        )
    return found


def must_words() -> dict[str, list[str]]:
    payload = json.loads(ACC_SAMPLES.read_text(encoding="utf-8"))
    return {row["id"]: list(row.get("must") or []) for row in payload["samples"]}


def bigrams(text: str) -> set[str]:
    clean = re.sub(r"\s+", "", text)
    return {clean[i:i + 2] for i in range(len(clean) - 1)}


def rule_rewrite(label: str) -> str:
    text = _BRACKET.sub("", label).strip()
    return text[:RULE_CLIP]


def score(pairs: list[dict], musts: dict[str, list[str]]) -> dict:
    """一组改写的读数。`pairs` 每项：`{sample, label, before, after}`。"""
    before_chars = [len(row["before"]) for row in pairs]
    after_chars = [len(row["after"]) for row in pairs]
    novel = []
    must_hit = must_total = 0
    noisy = empty = over16 = 0
    paren_before = paren_after = 0
    for row in pairs:
        after = row["after"]
        if not after.strip():
            empty += 1
        else:
            source = bigrams(row["before"])
            fresh = bigrams(after) - source
            novel.append(len(fresh) / max(1, len(bigrams(after))))
        if len(after) > GENERATED_LABEL_MAX_CHARS:
            over16 += 1
        if _NOISE.search(after):
            noisy += 1
        # ★ `paren` 是"过拟合到最新一条"的定向读法：第 4 条偏好样本（`event_id` 1128）
        # 教的动作是**加括号**（`后端可调用 agent 循环 → …（ensure_finish_re 校验）`），
        # 方向与前三条相反。若某一步训完括号率跳起来，那就是模型学了"最新那条"，
        # 而不是学了"删修饰"。这是本实验里唯一一个字面可查的定向信号。
        if "（" in row["before"] or "(" in row["before"]:
            paren_before += 1
        if "（" in after or "(" in after:
            paren_after += 1
        for word in musts.get(row["sample"], []):
            if word in row["before"]:
                must_total += 1
                if word in after:
                    must_hit += 1
    return {
        "labels": len(pairs),
        "mean_chars_before": round(statistics.mean(before_chars), 3),
        "mean_chars_after": round(statistics.mean(after_chars), 3),
        "compression": round(statistics.mean(after_chars) / statistics.mean(before_chars), 4),
        "novel_bigram": round(statistics.mean(novel), 4) if novel else None,
        "must_kept": round(must_hit / must_total, 4) if must_total else None,
        "must_total": must_total,
        "noise_rate": round(noisy / len(pairs), 4),
        "empty_rate": round(empty / len(pairs), 4),
        "paren_rate_before": round(paren_before / len(pairs), 4),
        "paren_rate_after": round(paren_after / len(pairs), 4),
        "over16_rate_before": round(sum(1 for n in before_chars
                                        if n > GENERATED_LABEL_MAX_CHARS) / len(pairs), 4),
        "over16_rate_after": round(over16 / len(pairs), 4),
    }


#: 按 label 长度分桶。**为什么不按"改动类型"分桶**：本轮实测过一遍，训练样本那三种
#: 删法在 1133 个 held-out label 上的字面覆盖率是 **11 条（0.97%）**——`以…`开头 2 条、
#: 含`、`9 条、含`是…的`0 条。按字面类型分桶会得到三个空桶，那条曲线画不出来。
#: 改按长度分，理由是模型学到的规律直接作用在长度上（§9 的读数：它学到的是"删掉
#: 约一半"，而"删一半"的后果随原文变长而加剧），而且它覆盖 100% 的 label。
LEN_BUCKETS = (("short", 0, 6), ("mid", 7, 12), ("long", 13, 10 ** 6))


def label_bucket(label: str) -> str:
    size = len(label)
    for name, low, high in LEN_BUCKETS:
        if low <= size <= high:
            return name
    return "long"


def score_by_bucket(pairs: list[dict], musts: dict[str, list[str]],
                    key) -> dict[str, dict]:
    """按 `key(before)` 分组再算一遍 `score`。**每组都报桶里的 n**：桶太小的时候

    读数不是"差"，是"测不出来"——把 n=2 的桶和 n=600 的桶并排放在一张表里而不标 n，
    是这类实验最常见的假读数来源。
    """
    buckets: dict[str, list[dict]] = {}
    for row in pairs:
        buckets.setdefault(key(row["before"]), []).append(row)
    return {name: score(rows, musts) for name, rows in sorted(buckets.items())}


def paren_bucket(label: str) -> str:
    return "paren" if ("（" in label or "(" in label) else "plain"


#: 统计量用的 z 与 `app/memory/training.py::Z_95` 同一个数。不 import 那个模块：
#: 这个脚本要能在"只有一个装了 torch 的 venv、没装 psycopg"的机器上跑，而
#: `app.memory.training` 会拖进数据库层。
Z_95 = 1.96


def per_tree(pairs: list[dict], musts: dict[str, list[str]]) -> dict[str, dict]:
    """按树分组再算一遍 `score`。

    **为什么要两级**：Label 级（1133 个）与树级（20 个）答的是两个问题。Label 级说
    "这个改法好不好"，树级说"这个结论在**换一批材料**之后还站不站得住"——同一棵树
    里的 label 不独立（同一个标题风格、同一段材料），所以判"要多少条固定评测材料"
    只能用**树级**的差值方差，不能用 label 级的分母。两者一起报，不给单一答案。
    """
    buckets: dict[str, list[dict]] = {}
    for row in pairs:
        buckets.setdefault(row["sample"], []).append(row)
    return {sample: score(rows, musts) for sample, rows in buckets.items()}


def paired_delta(candidate: dict[str, dict], reference: dict[str, dict],
                 metric: str) -> dict | None:
    """按树配对的差值：均值、标准差、以及"这 20 棵树能分辨的最小差"。

    配对是这里唯一能省方差的东西：同一棵树上两组的 label 长度分布、`must` 词表都
    一样，差异只剩"改法"。所以差值方差可以远小于两组各自的方差——`sd` 必须**实测**，
    拿两组各自的方差硬套会高估所需条数（把 `docs/TRAINING-SAMPLES.md` §4.2 那个
    28pp 当成唯一的答案，就是这一步没做）。
    """
    common = sorted(set(candidate) & set(reference))
    diffs = [candidate[s][metric] - reference[s][metric] for s in common
             if candidate[s].get(metric) is not None and reference[s].get(metric) is not None]
    if len(diffs) < 2:
        return None
    sd = statistics.stdev(diffs)
    return {"n": len(diffs), "mean": round(statistics.mean(diffs), 4),
            "sd": round(sd, 4),
            "min_delta": round(Z_95 * sd / math.sqrt(len(diffs)), 4) if sd > 0 else 0.0}


# ---------------------------------------------------------------- 生成后端

def _chat(torch, tokenizer, messages) -> str:
    return tokenizer.apply_chat_template(messages, tokenize=False,
                                        add_generation_prompt=True)


def _load_model(args):
    import torch
    from transformers import AutoTokenizer

    from train_preference_lora import _load_causal

    device = "cuda" if torch.cuda.is_available() else "cpu"
    tokenizer = AutoTokenizer.from_pretrained(args.model)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "left"
    model = _load_causal(torch, args.model).to(device)
    model.eval()
    return torch, tokenizer, model, device


def _generate(torch, tokenizer, model, device, prompts: list[str], batch: int,
              max_new_tokens: int) -> list[str]:
    outs: list[str] = []
    total = len(prompts)
    for start in range(0, total, batch):
        chunk = prompts[start:start + batch]
        encoded = tokenizer(chunk, return_tensors="pt", padding=True, truncation=True,
                            max_length=512).to(device)
        with torch.no_grad():
            generated = model.generate(**encoded, max_new_tokens=max_new_tokens,
                                       do_sample=False,
                                       pad_token_id=tokenizer.pad_token_id)
        for row in generated:
            text = tokenizer.decode(row[encoded["input_ids"].shape[1]:],
                                    skip_special_tokens=True)
            outs.append(text.strip().split("\n")[0].strip())
        done = len(outs)
        if done == total or (start // batch) % 20 == 0:
            print(f"    {done}/{total}", flush=True)
    return outs


def _fewshot_messages(example_prompts: list[tuple[str, str]], user: str) -> list[dict]:
    """3 条偏好样本当作示例。**示例取自训练样本本身**——那是它是"少样本提示"而不是
    "另一个模型的输出"的唯一方式；也正因为如此，`fewshot` 与 `lora-clean` 用的是
    同一批信息，差别只在注入位置（提示词 vs 权重）。"""
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    for example_user, example_answer in example_prompts:
        messages.append({"role": "user", "content": example_user})
        messages.append({"role": "assistant", "content": example_answer})
    messages.append({"role": "user", "content": user})
    return messages


def _inject(torch, model, adapter_path: pathlib.Path, rank: int, alpha: float) -> None:
    from train_preference_lora import ADAPTER_TARGETS, inject_lora

    inject_lora(torch, model, rank=rank, alpha=alpha, targets=ADAPTER_TARGETS)
    payload = torch.load(adapter_path, map_location="cpu", weights_only=False)
    present = set(model.state_dict())
    unknown = [name for name in payload["state"] if name not in present]
    if unknown:
        raise SystemExit(f"adapter 里有 {len(unknown)} 个张量在模型里找不到同名的层，"
                         f"加载会静默只装一半：{unknown[:3]}")
    model.load_state_dict(payload["state"], strict=False)
    print(f"  已加载 adapter {adapter_path.name}（state {len(payload['state'])} 项，"
          f"rank {rank} / alpha {alpha}）", flush=True)


def retain_probe(torch, tokenizer, model, device, rows: list[dict], *,
                 batch: int, max_new_tokens: int) -> list[dict]:
    """让当前 adapter **复述训练样本**：这是"灾难性遗忘"的直接读数。

    ## 为什么不用"只靠第 1 条能覆盖的那部分 held-out"

    那是这一问最自然的判法，而它在本仓库的数据上**不可执行**：实测 1133 个 held-out
    label 里落在训练样本那三种删法字面形式内的只有 **11 条（0.97%）**——`以…`开头 2 条、
    含`、`9 条、含`是…的`0 条。拿 2 条 label 去判"第 1 条样本学到的东西还在不在"，
    分辨率是 50pp/条，读不出任何东西。

    所以判法换成 rehearse：**第 n 步训完后，模型还能不能吐出第 1..n-1 条的目标**。
    这是标准遗忘测法，而且它不依赖评测集的覆盖——它直接问"参数里那件事还在不在"。
    `kept` = 输出等于目标，`prefix` = 输出包含目标的前 4 个字（近似"还记得开头"）。
    两个都给，因为 4 条样本的答案是"还能背出来"与"已经背不出了"之间的区别，
    中间态用一个数会看不出方向。
    """
    prompts = []
    from train_preference_lora import _prompt_of
    for record in rows:
        user, _ = _prompt_of(record)
        prompts.append(_chat(torch, tokenizer, [{"role": "system", "content": SYSTEM_PROMPT},
                                                {"role": "user", "content": user}]))
    outs = _generate(torch, tokenizer, model, device, prompts, batch, max_new_tokens)
    readings: list[dict] = []
    for record, output in zip(rows, outs):
        target = record.get("chosen") or ""
        readings.append({
            "event_id": record.get("event_id"),
            "target": target,
            "output": output,
            "exact": output.strip() == target.strip(),
            "prefix": bool(target[:4]) and target[:4] in output,
            "len_ratio": round(len(output) / max(1, len(target)), 3),
        })
    return readings


def report(out_dir: pathlib.Path, runners: pathlib.Path) -> int:
    """把 `*.json` 里的读数排成曲线表。**不重跑模型**，只读已落盘的读数。

    为什么要有这个模式：这一轮要判的是"逐条加样本，指标怎么走"，而每一步都是一次
    独立的进程、独立的 adapter。没有一张按顺序排的表，那些 json 就是一堆散读数，
    "曲线"只能靠人肉抄——抄错一个数，结论就反过来。
    顺序按**文件名自然序**（`inc1…inc4` / `cum1…cum4`），不按 mtime：mtime 会随重跑变。
    """
    files = sorted(p for p in out_dir.glob("*.json")
                   if p.stem != "paired" and not p.stem.endswith(".retain"))
    if not files:
        raise SystemExit(f"{out_dir} 下没有读数 json")
    meta_cache: dict[str, dict] = {}
    print("组             样本 更新  压缩率   must保留  新二字组  括号率  超16   字长")
    print("-" * 84)
    for path in files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        row = payload.get("score") or {}
        log_path = runners / path.stem.replace("lora-", "") / "train_log.json"
        meta = {}
        if log_path.exists():
            meta = json.loads(log_path.read_text(encoding="utf-8"))
            meta_cache[path.stem] = meta
        must = row.get("must_kept")
        novel = row.get("novel_bigram")
        print(f"{path.stem:<14} {str(meta.get('samples', '-')):>5} "
              f"{str(meta.get('updates', '-')):>5} "
              f"{(row.get('compression') or float('nan')):>7.3f} "
              f"{(must if must is not None else float('nan')):>9.3f} "
              f"{(novel if novel is not None else float('nan')):>9.3f} "
              f"{(row.get('paren_rate_after') or 0.0):>7.3f} "
              f"{(row.get('over16_rate_after') or 0.0):>6.3f} "
              f"{(row.get('mean_chars_after') or float('nan')):>6.2f}")
        buckets = payload.get("by_len") or {}
        if buckets:
            pieces = " ".join(
                f"{name}:{data.get('must_kept') if data.get('must_kept') is not None else 'na'}"
                f"(n={data.get('labels')})"
                for name, data in buckets.items())
            print(f"{'':<14} 长度桶 must保留  {pieces}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="偏好数据的五种用法对照读数")
    parser.add_argument("--model", default=str(BACKEND.parent / "data" / "finetune"
                                               / "models" / "Qwen2.5-1.5B-Instruct"))
    parser.add_argument("--data", default=str(DEFAULT_DATA))
    parser.add_argument("--adapters", default=str(DEFAULT_ADAPTERS))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--group", default="rule,base",
                        help="逗号分隔：rule,base,fewshot,lora-clean,lora-all,all")
    parser.add_argument("--limit", type=int, default=0, help="只取前 N 个 label（抽样）")
    parser.add_argument("--batch", type=int, default=24)
    parser.add_argument("--max-new-tokens", type=int, default=16)
    parser.add_argument("--retain-events", default="",
                        help="逗号分隔的 event_id：对每个 lora 组额外跑一次"
                             "「复述训练样本」（灾难性遗忘的直接读数）")
    parser.add_argument("--fewshot-events", default="",
                        help="fewshot4 组用哪几条样本当示例（逗号分隔 event_id）")
    parser.add_argument("--report", action="store_true",
                        help="只读已落盘的 json 打印曲线表，不加载模型")
    args = parser.parse_args(argv)

    out_root = pathlib.Path(args.out)
    if args.report:
        return report(out_root, pathlib.Path(args.adapters).parent / "runs")

    retain_ids = [int(part) for part in args.retain_events.replace(" ", "").split(",") if part]
    fewshot_ids = [int(part) for part in args.fewshot_events.replace(" ", "").split(",") if part]

    groups = (["identity", "rule", "base", "fewshot", "lora-clean", "lora-all"]
              if args.group == "all" else [g.strip() for g in args.group.split(",") if g.strip()])

    musts = must_words()
    items: list[dict] = []
    for tree in trees():
        title = tree.get("title") or ""
        for node in walk(tree["root"]):
            label = (node.get("label") or "").strip()
            items.append({
                "sample": tree["_id"], "node_id": node.get("id"),
                "map_title": title, "parent": "（见树）",
                "siblings": "（见树）", "label": label,
            })
    if args.limit:
        items = items[: args.limit]
    print(f"评测单元：{len(items)} 个 label（{len({i['sample'] for i in items})} 棵树）")

    need_model = any(group not in ("identity", "rule") for group in groups)
    retain_rows: list[dict] = []
    if retain_ids and need_model:
        from train_preference_lora import load_samples
        retain_rows = load_samples(args.data, samples="all", only_events=retain_ids)
    spicy = {}  # 组名 -> 输出列表
    retain_of: dict[str, list[dict]] = {}
    if need_model:
        torch, tokenizer, model, device = _load_model(args)
        print(f"基座 {args.model}（{device}）", flush=True)
        from train_preference_lora import _prompt_of, load_samples

        example_cache: dict[str, list[tuple[str, str]]] = {}

        def examples_for(group: str) -> list[tuple[str, str]]:
            """`fewshot` = `clean` 那 3 条（历史口径）；`fewshot4` = `--fewshot-events` 那几条。

            ★ 为什么需要 `fewshot4`：这一轮要判的是"4 条样本的三种用法"，而历史口径的
            `fewshot` 只塞了 3 条。少了第 4 条（方向与前三相反的那条），"少样本提示"
            与"微调"就不是同一批信息，两列的差里混了样本数。`fewshot4` 补上这一列。
            """
            if group not in example_cache:
                if group == "fewshot4":
                    if not fewshot_ids:
                        raise SystemExit("fewshot4 需要 --fewshot-events 指定样本")
                    rows = load_samples(args.data, samples="all", only_events=fewshot_ids)
                else:
                    rows = load_samples(args.data, samples="clean")
                example_cache[group] = [_prompt_of(record) for record in rows]
            return example_cache[group]
        for group in groups:
            if group == "rule":
                continue
            adapter = None
            if group.startswith("lora-"):
                adapter = pathlib.Path(args.adapters) / group.split("-", 1)[1] / "adapter.pt"
                if not adapter.exists():
                    print(f"跳过 {group}：{adapter} 不存在")
                    continue
                # 每组都从干净基座重开：adapter 叠加会污染下一组
                torch, tokenizer, model, device = _load_model(args)
                name = group.split("-", 1)[1]
                log_path = (pathlib.Path(args.adapters).parent / "runs" / name
                            / "train_log.json")
                meta = {}
                if log_path.exists():
                    try:
                        meta = json.loads(log_path.read_text(encoding="utf-8"))
                    except ValueError:
                        meta = {}
                _inject(torch, model, adapter, meta.get("rank", 8), meta.get("alpha", 16.0))
            prompts = []
            for item in items:
                user = USER_PROMPT.format(**{k: item[k] for k in
                                             ("map_title", "parent", "siblings", "label")})
                if group.startswith("fewshot"):
                    messages = _fewshot_messages(examples_for(group), user)
                else:
                    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                                {"role": "user", "content": user}]
                prompts.append(_chat(torch, tokenizer, messages))
            spicy[group] = _generate(torch, tokenizer, model, device, prompts,
                                     args.batch, args.max_new_tokens)
            print(f"  {group}: {len(spicy[group])} 条输出", flush=True)
            if retain_rows:
                # 复述探针必须在**同一个已加载的 adapter** 上跑：换一次模型就换了变量。
                retain_of[group] = retain_probe(torch, tokenizer, model, device, retain_rows,
                                                batch=args.batch,
                                                max_new_tokens=args.max_new_tokens)
                kept = sum(1 for row in retain_of[group] if row["exact"])
                print(f"  {group}: 复述命中 {kept}/{len(retain_rows)}", flush=True)

    results: dict[str, dict] = {}
    pairs_of: dict[str, list[dict]] = {}
    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for group in groups:
        if group == "identity":
            after = [item["label"] for item in items]
        elif group == "rule":
            after = [rule_rewrite(item["label"]) for item in items]
        else:
            if group not in spicy:
                continue
            after = spicy[group]
        pairs = [{"sample": item["sample"], "before": item["label"], "after": out}
                 for item, out in zip(items, after)]
        pairs_of[group] = pairs
        results[group] = score(pairs, musts)
        (out_dir / f"{group}.json").write_text(
            json.dumps({"group": group, "limit": args.limit,
                        "pairs": pairs, "score": results[group],
                        "by_len": score_by_bucket(pairs, musts, label_bucket),
                        "by_paren": score_by_bucket(pairs, musts, paren_bucket)},
                       ensure_ascii=False, indent=2), encoding="utf-8")

    for group, readings in retain_of.items():
        (out_dir / f"{group}.retain.json").write_text(
            json.dumps({"group": group, "readings": readings},
                       ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n组            单元  压缩率  新二字组  must保留  噪声  空  括号(前→后)  超16(前→后)")
    for group, row in results.items():
        print(f"{group:<13} {row['labels']:>5} {row['compression']:>7.3f} "
              f"{(row['novel_bigram'] if row['novel_bigram'] is not None else float('nan')):>9.3f} "
              f"{(row['must_kept'] if row['must_kept'] is not None else float('nan')):>8.3f} "
              f"{row['noise_rate']:>6.3f} {row['empty_rate']:>4.3f} "
              f"{row['paren_rate_before']:.3f}→{row['paren_rate_after']:.3f} "
              f"{row['over16_rate_before']:.3f}→{row['over16_rate_after']:.3f}")

    if "identity" in pairs_of and len(pairs_of) > 1:
        trees_of = {group: per_tree(pairs, musts) for group, pairs in pairs_of.items()}
        print("\n树级配对差（对 identity，n=20 棵树；min_delta = 95% 下能分辨的最小差）")
        print("组            指标           均值差     sd    min_delta")
        for group in pairs_of:
            if group == "identity":
                continue
            for metric in ("compression", "must_kept", "novel_bigram"):
                delta = paired_delta(trees_of[group], trees_of["identity"], metric)
                if delta is None:
                    continue
                print(f"{group:<13} {metric:<14} {delta['mean']:>8.3f} "
                      f"{delta['sd']:>6.3f} {delta['min_delta']:>10.3f}")
        paired_path = out_dir / "paired.json"
        paired_path.write_text(json.dumps({
            group: {metric: paired_delta(trees_of[group], trees_of["identity"], metric)
                    for metric in ("compression", "must_kept", "novel_bigram")}
            for group in pairs_of if group != "identity"},
            ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n树级配对差已存 {paired_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
