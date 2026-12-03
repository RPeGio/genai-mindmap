#!/usr/bin/env python
"""导出训练样本：`edit_events` → 节点级偏好对 JSONL，外加"够不够"的读数。

## 它回答的那个问题

`docs/SCOPE.md` §3.3 把「模型微调」判成"缺的是分母不是样本"。要对这句话交账，得先
把"现在到底有多少条能训的料"变成一个**能被第三方重跑的数**。这个脚本就是那个入口：

```
cd backend
python scripts/export_training_samples.py                 # 读数 + 导出到 data/training/
python scripts/export_training_samples.py --dry-run       # 只读数，不落文件
python scripts/export_training_samples.py --out x.jsonl --target 300
```

## 它读的是**真库**，不建临时库

与 `measure_profile_ab.py` 同一个姿态：这里量的是"这个库里真实发生过什么"，换个空库
就永远是 0 条。库由 `MINDMAP_PG_DSN` 指定（没配落 `app/db/pool.py` 的 `DEFAULT_DSN`）。
**它不写库**——`app/memory/training.py` 的整条路径只有 `SELECT`。

## 产物落在 `data/` 下，不进仓库

样本是数据，不是代码：`.gitignore` 的 `data/` 已经盖住 `backend/data/`。默认路径
`data/training/preferences.jsonl` 就是按这个口径选的。`--out` 指到仓库里任何地方都
可以，但**别提交它**（真要归档就传 `--out` 指到仓库外）。

## 三个读数分别对应哪一问

  - `样本 N 条`：管道通不通。0 条 = 断了，不是"这个库最近没人改"。
  - `按来源`：`run_candidate` 是真回溯到"那次生成的原文"，`event_before` 只是借
    `before` 列——**后者的比例就是"关联断在哪"的读数**。
  - `够不够`：到 `TARGET_PAIRS` 的倍数与按实际速度还要多少天；外加评测侧的分辨力。

## 不做的两件事

**不训练。** 这个脚本产出的是文件，不是模型。训练需要一个 GPU、一次成本核算和一次
评测，而这三件都不在这里。

**不猜样本。** `before` / `after` 拿不出能用的一对（摘要形、没变化、改回原值）时
直接丢，并在漏斗里单独计数。宁可报"只有 4 条"，不把 574 条说成 574 条。
"""
from __future__ import annotations

import argparse
import logging
import os
import pathlib
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.memory import training  # noqa: E402


def _close_pool() -> None:
    """退出前关池。理由与 `measure_profile_ab.py::_close_pool` 完全相同：不关的话
    psycopg_pool 的工作线程会拖几秒并打出看着像错误的 `couldn't stop thread`。"""
    from app.db import pool as pool_module

    pool_module.close_pool()


def write_jsonl(result: training.ExportResult, path: str) -> int:
    """写一行一条的 JSONL，返回字节数。目录不存在就建。

    **写盘这件事只出现在这里**，不在 `app/memory/training.py`：应用里没有任何一条
    路径需要"把训练样本落成文件"，而把这种函数放进 `app/` 会让"零引用公开函数"那道
    闸门一直有一笔要豁免的账。
    """
    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = result.jsonl()
    target.write_text(text, encoding="utf-8", newline="\n")
    return len(text.encode("utf-8"))


def _default_out() -> str:
    """默认产物路径：`data/training/` 下，`data/` 已在 `.gitignore` 里。"""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "data", "training", "preferences.jsonl")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出训练样本（只读真库）")
    parser.add_argument("--out", default=_default_out(),
                        help="JSONL 输出路径（缺省 data/training/preferences.jsonl）")
    parser.add_argument("--dry-run", action="store_true", help="只打印读数，不写文件")
    parser.add_argument("--target", type=int, default=training.TARGET_PAIRS,
                        help=f"最小可判阈值（缺省 {training.TARGET_PAIRS}）")
    parser.add_argument("--stable", type=int, default=training.STABLE_PAIRS,
                        help=f"可判稳阈值（缺省 {training.STABLE_PAIRS}）")
    parser.add_argument("--eval-samples", type=int, default=0,
                        help="固定评测集条数（给 0 就不报评测侧分辨力）")
    parser.add_argument("--eval-sd", type=float, default=None,
                        help="连续评测指标的实测标准差（给了就同时报连续口径的分辨力）")
    parser.add_argument("--bulk-batch-min", type=int, default=training.BULK_BATCH_MIN,
                        help=f"判为批量灌入的批大小（缺省 {training.BULK_BATCH_MIN}）")
    parser.add_argument("--json", action="store_true", help="漏斗另打一份 JSON")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(message)s")

    result = training.build(bulk_batch_min=args.bulk_batch_min, target=args.target,
                            stable=args.stable, eval_samples=args.eval_samples,
                            eval_sd=args.eval_sd)
    for line in training.report(result):
        print(line)
    if args.json:
        import json

        print(json.dumps(result.funnel.as_dict(), ensure_ascii=False, indent=2))
    if args.dry_run:
        print("（--dry-run：没有写文件）")
        _close_pool()
        return 0

    written = write_jsonl(result, args.out)
    print(f"已写入 {args.out}（{len(result.samples)} 条 / {written} 字节）")
    _close_pool()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
