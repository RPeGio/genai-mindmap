#!/usr/bin/env python
"""在偏好样本上**真训**一版 LoRA，并留下能复算的读数。

## 这个脚本回答的那一问

`docs/SCOPE.md` §3.3 与 `docs/TRAINING-SAMPLES.md` 把「模型微调」判成"本期不交付"，
理由是"可配对且值得学的改动量不够 + 评测集分辨力不够"。那两条都是**判定**。这个脚本
把其中一条从"判定"变成"测过"：

    loss 到底会不会降？降了能不能泛化到训练样本之外的 label 上？
    而一份带噪声的样本（5 条）比一份去掉噪声的样本（3 条）训出来的东西，差在哪？

## 它训的是什么任务

偏好样本的形态是**节点级三元组** `(context, rejected, chosen)`，而真库里那 3 条干净
样本的规律是同一个方向：**删掉修饰性成分，保留核心名词短语**（13→8、15→7、13→6 字）。
所以这里把微调的任务定成"**label 压缩改写**"：

    输入：图标题 / 父节点标题 / 同级标题 / 待改写的原标题
    输出：改写后的短标题

这与产品里"生成一棵树"不是同一个任务——本脚本不假装它是。它量的是**这一批偏好数据
本身能教出什么**，而那是"要不要继续攒这类数据"这个决策真正需要的那条读数。

## 为什么是 SFT 而不是 DPO

5 条偏好对做 DPO 需要同时跑 policy 与 reference 两个前向、且对比信号来自同一个
上下文的两个近义短句——3 条有效样本上 DPO 的 loss 会被长度差主导（短的那个文本上
的 logprob 天然更高）。所以这里做 **SFT on `chosen`**，并把 `rejected` 留在提示里
当"不要保留这些修饰词"的对照。`--objective dpo` 只是留了一个可跑的口子，默认不走。

## 为什么不用 peft / trl

`backend/scripts/check_script_hygiene.py` 的 `deps` 一档要求第三方 import 在
`requirements.txt` 里声明或落在 `_DEPS_ALLOWED`（torch / transformers 在，peft / trl 不在）。
一个只为一轮实验存在的训练依赖不该进 `requirements.txt`——那会让部署面为一个不跑的
功能多背两个包。所以 LoRA 在这里是**手写的 40 行**：注入 `Linear` 旁路、只训 A/B
两个矩阵。它比 peft 少的功能（adapter 合并、多 adapter 切换）这一轮用不上。

`torch` / `transformers` 的 import **在函数体里**，不在文件顶层：`--gate` 的 `load`
一档会用 `runpy` 在干净 checkout 里加载每个脚本，顶层 import 一个装有 2.9GB 权重的
框架会把它拖进 20 秒超时。

## 跑法

```bash
cd backend

# 导出样本（管道，不训）
python scripts/export_training_samples.py --eval-samples 20

# 只用干净样本（3 条）训一版
python scripts/train_preference_lora.py --data data/training/preferences.jsonl \\
    --model data/../data/finetune/models/Qwen2.5-1.5B-Instruct \\
    --out data/finetune/adapters/clean --samples clean --epochs 30

# 连噪声一起训（5 条），作为对照
python scripts/train_preference_lora.py --samples all --out data/finetune/adapters/all
```

权重与 adapter 都落在 `data/` 下，`gitignore` 的 `data/` 已经盖住——**模型文件不进
版本库**是本仓库的硬约束（2.9GB 的 safetensors 进一次就再也清不掉）。

## 两档样本：`clean` 与 `all`

`--samples clean` 走 `NOISE_SHAPED` 这条判据（见 `app/memory/training.py`），只留
"有语义的改动"；`--samples all` 全留。真库上这是 **3 比 5**——差的 2 条是验收脚本
留下的痕迹（`新节点 → 验收改动-15-21-34`）。训完在 `measure_finetune_ab.py` 上量
"多喂 2 条噪声会不会让输出变差"，比在文档里断言"合成数据危险"要有用。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import pathlib
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: 输出里出现这些形状就算"退化成标记"，与 `app/memory/training.py::NOISE_SHAPED`
#: 是同一件事的两个时刻：那边在入口拦，这边在出口量。两处都写是因为它们拦的不是
#: 同一个东西——入口拦"这条样本该不该进"，出口拦"这个模型学到了它"。
ADAPTER_TARGETS = ("q_proj", "k_proj", "v_proj", "o_proj")

#: 训练用的固定提示。**评测脚本里有一份同源的**（`measure_finetune_ab.py::SYSTEM_PROMPT`），
#: 两份必须逐字相同，否则"训的是这个任务、量的是另一个任务"，读数就没有意义。
#: 这条约束由 `backend/tests/test_training_finetune.py` 钉住。
SYSTEM_PROMPT = (
    "你是中文思维导图的节点标题编辑器。用户会把模型生成的标题改短：删掉修饰性成分"
    "（如「是……的子领域」「以……界定」「与……、……交叉」），保留核心名词短语。"
    "只输出改写后的标题本身，不要引号、不要解释、不要序号。"
)

USER_PROMPT = "图标题：{map_title}\n父节点：{parent}\n同级：{siblings}\n原标题：{label}"


def load_samples(path: str, *, samples: str) -> list[dict]:
    """读 JSONL。两档的分界不是"我觉得哪条干净"，而是管道自己已经记下的两件事：

      - `clean`：**只留 `rejected_source == "run_candidate"`** 的那几条。理由不是
        "这档更干净"，而是它是唯一能证明"`rejected` 是模型当时写的那句话"的一档
        ——`event_before` 靠的是 `before` 列就是模型输出的假设（真库上 6/6 成立，
        但那是校验，不是保证）。训一个"模型该怎么写"的任务，输入端的来源必须确定。
      - `all`：非噪声的全部。多出来的那条是 `event_before`。

    两档**都**先过 `training.is_noise_change`：占位符/标记形的改动不是"另一个方向的
    偏好"，它压根不是一次编辑（`新节点 → 验收改动-15-21-34`）。把它放在任何一档里
    都只会让对照实验多一个说不清来源的变量。
    """
    from app.memory import training

    rows: list[dict] = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            if training.is_noise_change(record.get("rejected", ""), record.get("chosen", "")):
                continue
            if samples == "clean" and record.get("rejected_source") != "run_candidate":
                continue
            rows.append(record)
    if not rows:
        raise SystemExit(f"没有样本：{path}（--samples {samples}）")
    return rows


def _prompt_of(record: dict) -> tuple[str, str]:
    """一条样本 → (user 文本, 监督目标)。`context` 缺字段时用空串，不编一个。"""
    context = record.get("context") or {}
    siblings = context.get("siblings") or []
    user = USER_PROMPT.format(
        map_title=context.get("map_title") or "（未记录）",
        parent=context.get("parent_label") or "（根节点）",
        siblings="、".join(siblings) if siblings else "（无）",
        label=record.get("rejected") or "",
    )
    return user, record.get("chosen") or ""


class LoRALinear:
    """把一个 `nn.Linear` 包成"冻结的原权重 + 可训的低秩旁路"。

    为什么不用 `nn.Module` 子类：这个类在 `inject_lora()` 里被构造时，`torch` 已经
    在函数作用域里了（见文件头"为什么不用 peft"）。写成普通类、在里面持有 `module`
    属性，比在模块顶层 `import torch.nn as nn` 更省一次顶层 import。
    """

    @staticmethod
    def build(torch, module, rank: int, alpha: float):
        nn = torch.nn

        class _Wrapped(nn.Module):
            def __init__(self) -> None:
                super().__init__()
                self.base = module
                for parameter in self.base.parameters():
                    parameter.requires_grad = False
                # adapter **故意用 fp32**，不跟随基座的 bf16：LoRA 的学习率是 2e-3 量级，
                # 这条路要跑的是"几十步能不能把 loss 压下去"，而 bf16 下 AdamW 的二阶矩
                # 会被小梯度冲掉。代价是每次前向多两次 cast，在 4060 上量不出来。
                # `device=` 必须显式给：注入发生在 `model.to(device)` **之后**，
                # 新参数不会跟着搬（第一版就是这么炸的）。
                device = module.weight.device
                self.lora_a = nn.Parameter(torch.zeros(rank, module.in_features,
                                                       device=device))
                self.lora_b = nn.Parameter(torch.zeros(module.out_features, rank,
                                                       device=device))
                nn.init.kaiming_uniform_(self.lora_a, a=math.sqrt(5))
                self.scaling = alpha / rank
                # 全零起步会让梯度从 0 长出来（也能训），但第一步的 loss 会抖；
                # 给一个极小的正态初始化让它直接从"接近恒等"开始。
                self.lora_b.data.normal_(0.0, 0.01)

            def forward(self, x):
                out = self.base(x)
                delta = (x.to(self.lora_a.dtype) @ self.lora_a.t()) @ self.lora_b.t()
                return out + delta.to(out.dtype) * self.scaling

        return _Wrapped()


def inject_lora(torch, model, *, rank: int, alpha: float, targets=ADAPTER_TARGETS) -> int:
    """把 `targets` 里列到的线性层全部换掉，返回被换掉的层数。

    只在 `q/k/v/o` 四个注意力投影上挂旁路：MLP 上的 LoRA 在 3 条样本上只会更快
    过拟合，而这一轮要的是"能不能学到压缩方向"，不是容量。
    """
    replaced = 0
    for name, child in list(model.named_modules()):
        if not name.endswith(targets):
            continue
        # 名到对象：用父模块 + 末段属性名替换
        parent_name, _, attr = name.rpartition(".")
        parent = model.get_submodule(parent_name) if parent_name else model
        setattr(parent, attr, LoRALinear.build(torch, child, rank, alpha))
        replaced += 1
    return replaced


def _encode(torch, tokenizer, user: str, target: str | None, max_len: int):
    """(input_ids, labels)。`target=None` 时只编码提示（推理用）。

    labels 只对 assistant 那一段生效；prompt 段置 -100。定位方式是用
    `add_generation_prompt=True` 编一次前缀——两份文本严格前缀关系由 Qwen 的模板
    保证，`startswith` 只是**校验**它，不成立就抛，不静默退回"整段都算 loss"
    （那会让 loss 看着很漂亮而实际在训复述提示）。
    """
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user}]
    if target is None:
        text = tokenizer.apply_chat_template(messages, tokenize=False,
                                            add_generation_prompt=True)
        ids = tokenizer(text, return_tensors="pt", truncation=True,
                        max_length=max_len).input_ids[0]
        return ids, None, text

    prefix = tokenizer.apply_chat_template(messages, tokenize=False,
                                          add_generation_prompt=True)
    full = tokenizer.apply_chat_template(messages + [{"role": "assistant", "content": target}],
                                        tokenize=False, add_generation_prompt=False)
    if not full.startswith(prefix):
        raise SystemExit("chat 模板不再是前缀关系，损失掩码会算错：拒绝继续")
    head = tokenizer(prefix, return_tensors="pt").input_ids[0]
    ids = tokenizer(full, return_tensors="pt", truncation=True,
                    max_length=max_len).input_ids[0]
    labels = ids.clone()
    labels[: len(head)] = -100
    return ids, labels, full


def _load_causal(torch, model_dir: str):
    """按本地权重加载基座，兼容 `dtype=` / `torch_dtype=` 两代参数名。

    为什么要两代：这个脚本要求跑在一个**独立 venv** 里（CUDA 版 torch 不能升级到
    主环境，那会把 docling 的依赖树一起动），而那个 venv 里 `transformers` 是 pip
    装的最新版；主环境的那一份未必同版本。一个关键字在两代里换了名字，不该让整轮
    训练白跑。
    """
    from transformers import AutoModelForCausalLM

    try:
        return AutoModelForCausalLM.from_pretrained(model_dir, dtype=torch.bfloat16)
    except TypeError:
        return AutoModelForCausalLM.from_pretrained(model_dir, torch_dtype=torch.bfloat16)


def train(args) -> dict:
    """跑一次训练，返回落盘用的日志（含逐步 loss）。"""
    import torch
    from transformers import AutoTokenizer

    random.seed(args.seed)
    torch.manual_seed(args.seed)

    device = "cuda" if torch.cuda.is_available() else "cpu"
    rows = load_samples(args.data, samples=args.samples)
    tokenizer = AutoTokenizer.from_pretrained(args.model, trust_remote_code=False)
    model = _load_causal(torch, args.model).to(device)
    model.config.use_cache = False
    for parameter in model.parameters():
        parameter.requires_grad = False

    replaced = inject_lora(torch, model, rank=args.rank, alpha=args.alpha)
    if replaced == 0:
        raise SystemExit("一层 LoRA 都没挂上：targets 与模型结构对不上")

    trainable = [p for p in model.parameters() if p.requires_grad]
    parameters = sum(p.numel() for p in trainable)
    total = sum(p.numel() for p in model.parameters())
    optimizer = torch.optim.AdamW(trainable, lr=args.lr, weight_decay=0.0)

    examples = [_encode(torch, tokenizer, *_prompt_of(row), args.max_len) for row in rows]
    started = time.time()
    history: list[dict] = []
    model.train()
    for epoch in range(1, args.epochs + 1):
        random.shuffle(examples)
        losses = []
        for ids, labels, _ in examples:
            input_ids = ids.unsqueeze(0).to(device)
            label_ids = labels.unsqueeze(0).to(device)
            out = model(input_ids=input_ids, labels=label_ids)
            loss = out.loss
            loss.backward()
            optimizer.step()
            optimizer.zero_grad(set_to_none=True)
            losses.append(float(loss.detach().cpu()))
        mean = sum(losses) / len(losses)
        history.append({"epoch": epoch, "loss": round(mean, 6),
                        "tokens": int(sum(int((labels != -100).sum()) for _, labels, _ in examples))})
        if epoch == 1 or epoch % args.log_every == 0 or epoch == args.epochs:
            print(f"epoch {epoch:>3}/{args.epochs}  loss {mean:.6f}  "
                  f"({time.time() - started:.1f}s)", flush=True)

    # 落盘：只存 A/B 两个矩阵，不存整模型（2.9GB → 几个 MB）
    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    state = {name: tensor.detach().cpu() for name, tensor in model.named_parameters()
             if tensor.requires_grad}
    torch.save({"targets": list(ADAPTER_TARGETS), "rank": args.rank,
                "alpha": args.alpha, "state": state}, out_dir / "adapter.pt")
    tokenizer.save_pretrained(out_dir)

    log = {
        "schema": "mindmap-lora-run/1",
        "model": args.model,
        "samples_mode": args.samples,
        "samples": len(rows),
        "sample_event_ids": [row.get("event_id") for row in rows],
        "rank": args.rank,
        "alpha": args.alpha,
        "epochs": args.epochs,
        "lr": args.lr,
        "seed": args.seed,
        "device": device,
        "gpu": torch.cuda.get_device_name(0) if device == "cuda" else None,
        "layers_replaced": replaced,
        "trainable_params": parameters,
        "total_params": total,
        "trainable_ratio": parameters / total,
        "seconds": round(time.time() - started, 1),
        "first_loss": history[0]["loss"] if history else None,
        "last_loss": history[-1]["loss"] if history else None,
        "history": history,
        "adapter": str(out_dir / "adapter.pt"),
    }
    return log


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在偏好样本上真训一版 LoRA（手写旁路）")
    parser.add_argument("--data", default="data/training/preferences.jsonl",
                        help="导出的偏好对 JSONL（export_training_samples.py 的产物）")
    parser.add_argument("--model", default="data/finetune/models/Qwen2.5-1.5B-Instruct",
                        help="本地基座权重目录（放 data/ 下，不进仓库）")
    parser.add_argument("--out", default="data/finetune/adapters/run",
                        help="adapter 输出目录")
    parser.add_argument("--samples", choices=("clean", "all"), default="clean",
                        help="clean=丢掉占位符/标记形改动；all=全留（对照组）")
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--lr", type=float, default=2e-3)
    parser.add_argument("--rank", type=int, default=8)
    parser.add_argument("--alpha", type=float, default=16.0)
    parser.add_argument("--max-len", type=int, default=512)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--log-every", type=int, default=5)
    parser.add_argument("--log-json", default="data/finetune/train_log.json",
                        help="训练日志落盘路径（含逐步 loss，训完贴进文档）")
    args = parser.parse_args(argv)

    log = train(args)
    target = pathlib.Path(args.log_json)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n样本 {log['samples']} 条（{log['samples_mode']}）  "
          f"LoRA 层 {log['layers_replaced']}  trainable "
          f"{log['trainable_params']:,} / {log['total_params']:,}")
    print(f"loss {log['first_loss']} → {log['last_loss']}（{log['epochs']} epochs，"
          f"{log['seconds']}s，{log['gpu']}）")
    print(f"adapter 已存 {log['adapter']}；日志 {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
