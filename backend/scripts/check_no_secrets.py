#!/usr/bin/env python
r"""密钥闸：把"真密钥写进仓库"变成一道会红的检查，而不是靠 `git add` 前想起来。

## 为什么需要它

2026-11-28：**五个脚本**把真实 API key 写成了 `os.environ.get` 的默认值

    MODEL_KEY = os.environ.get("MINDMAP_LLM_API_KEY", "sk-…真的…")

从 2026-11-23 起它们在**公开**仓库的历史里，其中三处被 `docs/` 当作复算入口引用。
而仓库当时已经有十六道闸——`ruff`、`check_script_hygiene`、`check_doc_claims`、
`check_doc_map`、`find_unwired`（前后端各一）、`check_route_coverage`、
`check_reachability`、`check_diagnostic_sides`、用例成本……**一道都没抓到它**。
发现它的人是用户，问的是"不会意外上传了吧"。

十六道闸的共同点：它们判的都是"代码与说法/接线/覆盖"对不对。**没有一道判"这串
字符本身是不是凭据"**——那是另一类命题，需要另一套判据。

## 三档判据

判据按"命中之后有多确定"分三档，处置不同：

**① `credential` · 高置信度凭据形状（命中即红，除非白名单带理由）**

| 规则 | 形状 |
|---|---|
| `sk_key` | `sk-` 后接 30+ 个 `[A-Za-z0-9_-]`（DeepSeek / OpenAI / Anthropic 都在这类） |
| `aws_akid` | `AKIA` + 16 位大写字母数字 |
| `github_token` | `ghp_` / `gho_` / `ghu_` / `ghs_` / `ghr_` + 20+ |
| `slack_token` | `xox[baprs]-` |
| `private_key` | `-----BEGIN … PRIVATE KEY-----` |

这一类**不设"看起来像不像"的第二道判别**：形状本身就是凭据。误报的处置是往
白名单里加一条**带理由**的记录，不是放松正则——放松之后它就抓不到真的了。

**② `assigned` · 常见变量名 = 真值形状**

    (API_KEY|SECRET|PASSWORD|PASSWD|TOKEN|DSN)\s*[:=]\s*["']?[A-Za-z0-9_-]{16,}

名字与形状都对才红。排除三种**结构上不是密钥**的写法：

- `os.environ` / `getenv` / `environ[`：那是"从环境读"，读不到才是密钥缺失。
  它的默认值另有 `env_default` 一档管（见下）。
- 占位符：`xxx` / `your-xxx` / `<口令>` / `***` / `…` / `CHANGEME` / `${VAR}` /
  `%VAR%` / 全同一个字符 / 模板串。判据在 `is_placeholder()`，`backend/.env.example`
  与 `deploy/install.sh` 里那些正确的示例全靠它排除。
- 测试夹具：**不按目录自动排除**。`sk-live-abcdefghijklmnop-1234` 这种"长得像真的
  假货"必须有人在白名单里写下"这是设置面板掩码用例的夹具"，因为"这是夹具"是一个
  **判断**，不是文件路径的属性。按 `tests/` 整目录豁免等于给未来真泄漏发通行证。

**③ `env_default` · 环境变量的字面量默认值（今天这次事故的原始形状）**

    os.environ.get("MINDMAP_LLM_API_KEY", "sk-…")        ← 位置参数
    os.getenv("MINDMAP_LLM_API_KEY", default="sk-…")     ← 关键字参数

这一档单列，是因为 ① 只在默认值**自带前缀**（`sk-`）时命中。一个不带前缀的真密钥
（内部网关的裸 hex、口令、DSN）藏在默认值里时，只有这一档看得见。命中即红。

**但它是这条闸唯一需要收窄的一档**：`default="data/x.json"`、
`getenv("MINDMAP_LLM_BASE_URL", "https://api.deepseek.com/v1")` 同样是 16 个字
以上的字面量默认值，而它们不是凭据。实测全仓 11 处"字面量默认值"里只有 0 处是
凭据——所以判据改成**两个条件满足其一**才红：

- 变量名像凭据：`KEY` / `TOKEN` / `SECRET` / `PASSWORD` / `PASSWD` / `DSN` /
  `CREDENTIAL` / `AUTH`（`MINDMAP_LLM_API_KEY` ✓，`MINDMAP_LLM_BASE_URL` ✗）；
- 默认值自带凭据形状（`sk-` / `AKIA` / `ghp_` / `xox`）——即便变量名毫无线索。

这条收窄是有代价的：一个**既不带前缀、变量名也不像凭据**的真密钥仍会漏。这个洞
由 ② 档兜（`PASSWORD=` 这类赋值仍命中），剩下的空白写在 `docs/SCRIPT-HYGIENE.md`
同族的"边界"一节里——每条判据都有边界，写下来比假装没有好。

**④ `dsn_password` · 连接串里带口令**

    postgresql://user:<口令>@host/db

（这条判据自身的示例也写成占位符形状——**这道闸的文件里不许出现凭据形状的字面量**，
否则它会被自己抓到。这不是洁癖：别人拿任何别的密钥扫描器扫这个仓库，同样会红。）

命中即红，因为一条能用的连接串就是一整套凭据。两种情况排除：

- 口令位置是变量引用或占位符（`${MINDMAP_PG_PASSWORD}` / `%VAR%` / `<口令>` /
  `口令` 两个字）：那是"配置模板"，不是值。
- `postgres:postgres@127.0.0.1`（或 `localhost`）：这是本仓的本地开发约定，
  `run-backend.bat` 与 `ci.yml` 的测试库都用它。**它必须显式进白名单**——
  不是正则里开一个后门，而是让"这里有一条默认口令"在基线上可数、可解释。

## 扫什么、历史放哪（一个判断）

**`--gate` 只扫当前文件**：`git ls-files` 的全部文本文件（二进制按前 8KB 里有没有
NUL 判，不按扩展名猜）。判据是工作树的字节 + `git ls-files` 的清单，不读运行时、
不读数据库、不发请求——所以本地与 CI 干净 checkout 上读数一致。

**历史扫描单列 `--history`，但它也进 CI。** 理由分两半，两半都成立才这么定：

- **为什么不塞进 `--gate`**：处置不同。当前文件里的密钥能**改掉**（改成延迟读、
  改成从环境取），历史里的只能 **revoke + 换钥**——写完就走不了回头路。把两种
  处置塞进一条命令，一条红灯会同时说两件事，人就分不清该做哪件。而且 `--gate`
  要在每次 push 的几十秒里跑完，一个要有 `fetch-depth: 0` 的判据不该拖住它。
- **为什么又必须进 CI**：今天那五处**就是从历史里翻出来的**。只扫当前文件，等于
  在"密钥已经被删掉了"之后宣布安全——删掉不等于没泄漏过，它已经进了别人的 clone。
  历史扫描的闸门形态因此不是"零泄漏"（历史上那五处永远在，除非重写历史），
  而是**棘轮**：基线里冻结已知的那几枚指纹，**再出现新的就红**。它抓的正是
  "密钥进来又删掉"这种两头都不在的形态——当前文件扫描永远看不见它。

实测（918 个提交 / 4053 个文本 blob）：全量历史扫描 **4.9 秒**。它不是慢问题。
（第一版 53 秒，因为八条规则各自对 120 万行跑了一遍 `finditer`；加一条 C 层的
廉价预筛 `_TRIGGER` 之后就回到秒级。这一步不做，它进不了 CI。）

## 白名单：`no_secrets_baseline.json`，每条都要理由

与 `scripts/acc3/find_unwired.py --gate` **同一套棘轮语义**：

1. 命中不在基线里 → **红**（新增即红）；
2. 基线条目没被任何命中匹配 → **红**（基线失效也红：理由还在、事实变了）；
3. 条目里 `evidence` 指的文件不存在 → **红**（凭据被删掉而豁免还在）；
4. 条目缺 `reason` → **红**。没有理由的白名单就是"关掉这条检查"的另一种写法。

条目键是 `路径::规则::指纹`，指纹 = `sha256(规则 + NUL + 命中值)` 前 16 位。
**基线文件里没有任何原文片段**——否则白名单自己就成了泄漏源，而它偏偏是要进
版本库的那个文件。

历史那一段（`history.entries`）的棘轮方向不同：**新增红，消失不红**（只提示）。
历史不可改写，条目消失的唯一途径是有人重写了历史——那说明 revoke 已经做完了，
此时把闸门判红等于惩罚"已经修好"。它的状态有三种，其中 `pending-rotation` 是
故意留的中间态：闸门可以是绿的，但每次运行都会把"这枚钥还没换"打印出来。
把"未处置"也判红，第一天就会被关掉；把它写成 `revoked` 则是撒谎。两种都不如
一个会一直叫的提示。

## 它现在在这个仓库里抓到了什么（建闸当天的读数）

当前文件 4 处，历史 10 处（3 个不同值）：

    docs/NEO4J-LOCAL.md        真口令（与 gitignore 的 run-backend.bat 里那行相同）
    两个设置面板用例            sk-live-… 夹具（长得像真的假货）
    ci.yml 的测试库 DSN         postgres:postgres@localhost（本地开发约定）
    历史里的 5 个脚本           同一枚 sk-… 真的模型密钥，2026-11-23 起在公开历史里

最后一行是重点：**当前文件里一处都不剩了**（`a7f2dac` 那一轮改成了延迟读），
只扫当前文件的闸门会说"干净"。历史扫描说的是另一件事——它进过别人的 clone。

## 一条硬要求：不打印明文

**这道闸的任何输出都不含命中值本身**，一律打码成 `前5 + ****** + 后4`（短值更狠，
见 `mask()`）。因为 CI 日志、终端回滚、issue 里贴的截图都会留档——一道为了防泄漏
而建的闸，自己不能变成泄漏渠道。这条有单测钉着（`tests/test_no_secrets.py`）。

## 跑法

    cd backend
    python scripts/check_no_secrets.py                 # 当前文件，汇总
    python scripts/check_no_secrets.py --gate          # 闸门：非 0 退出
    python scripts/check_no_secrets.py --history       # 历史（全部分支与提交）
    python scripts/check_no_secrets.py --history --gate
    python scripts/check_no_secrets.py --emit-baseline  # 打印待填理由的基线条目
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).resolve().parent / "no_secrets_baseline.json"

#: 二进制判据：前这么多字节里有 NUL 就跳过。不按扩展名猜——`.log` / `.json` /
#: 无扩展名的产物里同样会出现真密钥，而按扩展名列的排除表永远是"上次漏的那个"。
_BINARY_PROBE = 8192

#: 历史扫描里跳过的路径后缀。只用于 `--history`：那里要过 4053 个 blob，
#: 而图片/压缩包/字体在历史上不可能藏文本密钥，逐个解码纯属浪费。
_HISTORY_SKIP_EXT = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".pdf",
    ".docx", ".pptx", ".xlsx", ".wav", ".mp3", ".mp4", ".zip", ".gz",
    ".pyc", ".woff", ".woff2", ".ttf", ".otf", ".lock",
)

#: 占位符判据。**这是这条闸最容易变成噪声的地方**，所以规则写死在一处、
#: 由 `is_placeholder()` 单点判定，三档共用。
_PLACEHOLDER_EXACT = {
    "xxx", "xxxx", "xxxxx", "xxxxxx", "***", "****", "*****", "…", "...",
    "none", "null", "nil", "todo", "tbd", "placeholder", "redacted", "changeme",
    "change_me", "change-me", "your-key", "your_key", "yourkey", "your-token",
    "your_token", "your-token-here", "example", "example-key", "dummy", "fake",
    "password", "口令", "密码", "not-a-real-password", "not_a_real_password",
}
_PLACEHOLDER_PREFIX = (
    "your", "xxx", "***", "<", "${", "%", "changeme", "change_me", "placeholder",
    "example", "dummy", "fake", "todo",
)
#: 形如 `<口令>` / `<your-token>` 的尖括号模板。
_ANGLE = re.compile(r"^<[^>]*>$")
#: 整段都是花括号占位，中间只允许连接符：`{user}:{password}@{host}:{port}`。
#: 这是 `dsn_password` 在 f-string 里的形状——渲染出来是变量名，不是口令。
#: 判据是"括号占位之外**没有一个字母或数字**"，所以 `{user}xx` 与 `p@ss{word}`
#: 都不算，不会给真口令开后门。
_BRACED_GROUP = re.compile(r"\{[^{}]*\}")
_NON_TEMPLATE_CHAR = re.compile(r"[A-Za-z0-9]")


def is_placeholder(value: str) -> bool:
    """这串字符是"给人照着填的模板"而不是一个值吗。

    判据只认**形状**，不认上下文：一个真密钥不会全是同一个字符、不会带尖括号、
    不会以 `your` 开头、不会含 `${`。反过来说，凡命中这些形状的一律当模板——
    宁可让人在白名单里补一条理由，也不要让闸门在模板上天天误报（误报是这条闸
    唯一的死法：一旦人们学会无视它，它就等于不存在）。
    """
    v = value.strip().strip("\"'").strip()
    if not v:
        return True
    low = v.lower()
    if low in _PLACEHOLDER_EXACT:
        return True
    if _ANGLE.match(v):
        return True
    if "${" in v or "%(" in v:
        return True
    # `%VAR%` 形态（Windows 批处理的变量引用）
    if len(v) > 2 and v.startswith("%") and v.endswith("%"):
        return True
    if any(low.startswith(p) for p in _PLACEHOLDER_PREFIX):
        return True
    # 全同一个字符（`xxxxxxxx` / `0000000000` / `aaaaaaaaaa`）
    if len(set(low)) <= 1:
        return True
    # 只有两种字符且很短（`abababab`）
    if len(set(low)) <= 2 and len(low) <= 8:
        return True
    # 整段都是 f-string / shell 变量占位：`{user}:{password}@{host}`、
    # `$(DB_PASSWORD)`。本仓的连接串被写成 f-string（
    # `postgresql://{user}:{password}@{host}:{port}/{db}`），拼装之前那段文本
    # 形状上像"用户名:口令"，但它渲染出来是变量名，不是口令。
    # 判据是**括号占位之外没有任何字母数字**——所以 `{user}xx`、`p@ss{word}`
    # 都不算占位，不会给真口令开后门。
    if _BRACED_GROUP.search(v) and not _NON_TEMPLATE_CHAR.search(
            _BRACED_GROUP.sub("", v)):
        return True
    # 中文占位（`口令` / `密码` / `请填你的密钥`）
    if any(w in v for w in ("口令", "密码", "密钥", "占位", "…")):
        return True
    return False


def mask(value: str) -> str:
    """打码：前 5 + 星号 + 后 4。**这道闸唯一的输出形态。**

    短值更狠：`前 5 后 4` 对 12 个字符的值等于把 9 个字符印出来，所以
    ≤8 只留首尾各 1、9–12 只留首尾各 2。星号个数固定 6，不泄露长度。
    """
    v = value
    n = len(v)
    if n <= 4:
        return "*" * 6
    if n <= 8:
        return f"{v[0]}{'*' * 6}{v[-1]}"
    if n <= 12:
        return f"{v[:2]}{'*' * 6}{v[-2:]}"
    return f"{v[:5]}{'*' * 6}{v[-4:]}"


@dataclass(frozen=True)
class Rule:
    """一条判据。`group` 指向"哪个捕获组是命中值"——打码只码那一段。"""

    id: str
    tier: str
    label: str
    patterns: tuple[re.Pattern[str], ...]
    group: int = 0
    #: 只在 `--history` 里用：这一档把值算进历史基线吗。
    in_history: bool = True


def _r(id_: str, tier: str, label: str, *pats: str, group: int = 0,
       in_history: bool = True) -> Rule:
    return Rule(id_, tier, label,
                tuple(re.compile(p) for p in pats), group, in_history)


RULES: tuple[Rule, ...] = (
    _r("sk_key", "credential", "sk- 前缀的模型密钥",
       r"\bsk-[A-Za-z0-9_\-]{30,}"),
    _r("aws_akid", "credential", "AWS access key id",
       r"\bAKIA[0-9A-Z]{16}\b"),
    _r("github_token", "credential", "GitHub token",
       r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    _r("slack_token", "credential", "Slack token",
       r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),
    _r("private_key", "credential", "私钥 PEM 头",
       r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    _r("assigned", "assigned", "变量名 = 真值形状",
       # 名字前**不加 `\b`**：仓库里的主流形态是 `MINDMAP_LLM_API_KEY=`、
       # `MINDMAP_NEO4J_PASSWORD=` 这种"前缀 + 名字"的复合变量名，而 `_` 与
       # `P` 都是词字符，`\b` 在那里不成立。加 `\b` 的那个版本实测漏掉了
       # `docs/NEO4J-LOCAL.md` 里一处**真口令**——漏报比误报危险得多。
       r"(?:API_KEY|SECRET|PASSWORD|PASSWD|TOKEN|DSN)\b\s*[:=]\s*[\"']?"
       r"(?P<v>[A-Za-z0-9_\-]{16,})",
       group=1, in_history=True),
    _r("env_default", "env_default", "环境变量的字面量默认值",
       in_history=True),
    _r("dsn_password", "dsn_password", "连接串里带口令",
       r"(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqp|amqps|mssql)"
       r"://(?P<v>[^:@/\s\"']+:[^@/\s\"']+@[^/\s\"'?#]+)",
       group=1),
)
_BY_ID = {r.id: r for r in RULES}
#: 进历史扫描的档。现在**八条全进**，因为实测过了：`assigned` 这一档在整个历史
#: （4053 个 blob）里只有 26 处命中、**2 个不同值**——一处是设置面板的测试夹具，
#: 一处是真的本机 Neo4j 口令。噪声这么小还把它排除在外，等于主动放弃"历史里的
#: 口令"这一类。它不是靠猜的，是量出来的。
_HISTORY_RULES = tuple(r for r in RULES if r.in_history)

#: `assigned` 档的结构性排除：这些写法里出现的"值"不是密钥字面量。
_INDIRECTION = ("os.environ", "environ.get", "getenv", "environ[", "os.getenv")

#: `env_default` 档的两个收窄条件。**这一档最容易变成噪声**：`default="data/x.json"`、
#: `getenv("..._BASE_URL", "https://api.deepseek.com/v1")` 都是 16 个字符以上的字面量
#: 默认值，而它们不是凭据。所以只在**变量名像凭据**、或**默认值自带凭据形状**时才红。
_SECRETISH_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|DSN|CREDENTIAL|AUTH)")
_CRED_SHAPE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{20,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-)")
#: `os.environ.get("NAME", "literal")` / `getenv("NAME", default="literal")`。
_ENV_DEFAULT_CALL = re.compile(
    r"(?:getenv|environ\.get)\(\s*[\"'](?P<name>[A-Za-z0-9_]+)[\"']\s*,\s*"
    r"(?:default\s*=\s*)?[\"'](?P<v>[^\"']{16,})[\"']")


@dataclass(frozen=True)
class Hit:
    rule: str
    path: str
    line: int
    value: str

    @property
    def digest(self) -> str:
        """命中值的单向指纹。基线用它对账，**不存原文**。"""
        raw = f"{self.rule}\x00{self.value}".encode("utf-8", "surrogatepass")
        return hashlib.sha256(raw).hexdigest()[:16]

    def key(self) -> str:
        return f"{self.path}::{self.rule}::{self.digest}"

    def history_key(self) -> str:
        """历史里同一枚密钥会以多个路径出现，键只认规则 + 指纹。"""
        return f"{self.rule}::{self.digest}"

    def as_row(self) -> dict[str, object]:
        return {
            "path": self.path, "line": self.line,
            "rule": self.rule, "masked": mask(self.value),
            "digest": self.digest,
        }


# --------------------------------------------------------------------------- 扫描


def _env_default_hits(path: str, lineno: int, line: str) -> list[Hit]:
    """`os.environ.get("KEY", "sk-…")` —— 今天那五处事故的原始形状。

    收窄条件见 `_SECRETISH_NAME` / `_CRED_SHAPE` 的注释：名字像凭据，或者默认值
    自带凭据形状。两条都不满足的（基址、路径、端口、逗号分隔的参数表）不算命中。
    """
    out: list[Hit] = []
    for m in _ENV_DEFAULT_CALL.finditer(line):
        value = m.group("v")
        if is_placeholder(value):
            continue
        if not (_SECRETISH_NAME.search(m.group("name")) or _CRED_SHAPE.search(value)):
            continue
        out.append(Hit("env_default", path, lineno, value))
    return out


def _iter_rule_hits(rule: Rule, path: str, lineno: int, line: str) -> list[Hit]:
    if rule.id == "env_default":
        return _env_default_hits(path, lineno, line)
    out: list[Hit] = []
    if rule.id == "assigned" and any(tok in line for tok in _INDIRECTION):
        return out
    for pat in rule.patterns:
        for m in pat.finditer(line):
            try:
                value = m.group(rule.group)
            except IndexError:  # 只有一个捕获组的规则
                value = m.group(0)
            if value is None:
                continue
            if is_placeholder(value):
                continue
            out.append(Hit(rule.id, path, lineno, value))
    return out


#: 每行先过一次**廉价预筛**：这行里连一个触发词都没有，就跳过全部规则。
#: 8 条规则各自 `finditer` 一遍 1.2M 行是 53 秒；一条 C 层的 `search` 预筛之后
#: 只剩几百行进规则，全量历史扫描回到秒级。这是这条闸能被放进 CI 的前提。
_TRIGGER = re.compile(
    r"sk-|AKIA|gh[pousr]_|xox|PRIVATE KEY|API_KEY|SECRET|PASSWORD|PASSWD"
    r"|TOKEN|DSN|://|getenv|environ")


def _scan_lines(path: str, lines: list[str],
                rules: tuple[Rule, ...] = RULES) -> list[Hit]:
    hits: list[Hit] = []
    for lineno, line in enumerate(lines, 1):
        if _TRIGGER.search(line) is None:
            continue
        for rule in rules:
            hits.extend(_iter_rule_hits(rule, path, lineno, line))
    return hits


def scan_text(path: str, text: str,
              rules: tuple[Rule, ...] = RULES) -> list[Hit]:
    """扫一段文本。逐行扫：命中要能指出行号，而 `finditer` 跨行会把口径搅乱。"""
    return _scan_lines(path, text.splitlines(), rules)


def _git(root: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    proc = subprocess.run(["git", "-C", str(root), *args], input=input_bytes,
                          capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败："
                           f"{proc.stderr.decode('utf-8', 'replace')[:400]}")
    return proc.stdout


def scan_tree(root: Path = ROOT) -> list[Hit]:
    """扫当前提交里的全部文本文件（`git ls-files`）。

    用 `git ls-files` 而不是遍历目录：它天然带上了 `.gitignore` 的口径，于是
    `run-backend.bat`（里面有真钥、被忽略）与 `backend/.env` 不会被扫——那两者
    的处置是"别进仓库"，不是"改掉"，而这道闸判的是"进了仓库的东西"。
    """
    raw = _git(root, "ls-files", "-z")
    paths = [p for p in raw.decode("utf-8", "replace").split("\0") if p]
    hits: list[Hit] = []
    for rel in paths:
        full = root / rel
        try:
            blob = full.read_bytes()
        except OSError:
            continue
        if b"\0" in blob[:_BINARY_PROBE]:
            continue
        hits.extend(scan_text(rel, blob.decode("utf-8", "replace")))
    return hits


def scan_history(root: Path = ROOT) -> list[Hit]:
    """扫全部分支与提交里的每一个文本 blob。

    形态是"blob 去重后一次性 `cat-file --batch`"，不是"每个提交 `git grep` 一遍"：
    918 个提交 × 864 个文件那个量级下前者 1.5 秒、后者要分钟级。`--batch` 的
    规模是**字节数**，所以这里按字节切、逐个 blob 再解码（按字符切会错位，
    错位之后每一行都可能被当成头部，报出来的错会离真因很远）。
    """
    out = _git(root, "rev-list", "--objects", "--all").decode("utf-8", "replace")
    paths_by_sha: dict[str, list[str]] = {}
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split(" ", 1)
        if len(parts) != 2 or parts[1].lower().endswith(_HISTORY_SKIP_EXT):
            continue
        paths_by_sha.setdefault(parts[0], []).append(parts[1])
    if not paths_by_sha:
        return []
    shas = list(paths_by_sha)
    check = _git(root, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                 input_bytes=("\n".join(shas) + "\n").encode())
    blobs = [ln.split()[0].encode() for ln in check.decode("utf-8", "replace").splitlines()
             if ln.endswith(" blob")]
    if not blobs:
        return []

    buf = _git(root, "cat-file", "--batch", input_bytes=b"\n".join(blobs) + b"\n")
    hits: list[Hit] = []
    pos = 0
    while pos < len(buf):
        nl = buf.find(b"\n", pos)
        if nl < 0:
            break
        header = buf[pos:nl].decode("utf-8", "replace").split(" ")
        if len(header) < 3 or not header[2].isdigit():
            pos = nl + 1
            continue
        sha, size = header[0], int(header[2])
        body = buf[nl + 1: nl + 1 + size]
        pos = nl + 1 + size + 1
        if b"\0" in body[:_BINARY_PROBE]:
            continue
        path = paths_by_sha.get(sha, ["<unknown>"])[0]
        text = body.decode("utf-8", "replace")
        hits.extend(_scan_lines(path, text.splitlines(), _HISTORY_RULES))
    return hits


# --------------------------------------------------------------------------- 基线


@dataclass
class Baseline:
    tree: dict[str, dict] = field(default_factory=dict)
    history: dict[str, dict] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path = BASELINE) -> "Baseline":
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(tree=dict(data.get("entries") or {}),
                   history=dict((data.get("history") or {}).get("entries") or {}))


@dataclass
class Problem:
    where: str
    why: str


def check_tree(hits: list[Hit], baseline: Baseline, root: Path = ROOT) -> list[Problem]:
    """当前文件这一段的棘轮。三条反向检查，见模块 docstring。"""
    problems: list[Problem] = []
    seen: dict[str, Hit] = {h.key(): h for h in hits}
    for key, hit in sorted(seen.items()):
        entry = baseline.tree.get(key)
        if entry is None:
            problems.append(Problem(
                f"{hit.path}:{hit.line}",
                f"[{hit.rule}] 命中 {mask(hit.value)}，不在白名单里。"
                f"真密钥就改掉（改成延迟读 / 从环境取）并 revoke；"
                f"确认安全就往 no_secrets_baseline.json 加一条带 reason 的记录"
                f"（键 {key}）。"))
            continue
        if not str(entry.get("reason") or "").strip():
            problems.append(Problem(key, "[baseline] 条目没有 reason。"))
    for key, entry in sorted(baseline.tree.items()):
        if key not in seen:
            problems.append(Problem(
                key, "[baseline] 这条豁免已经匹配不到任何命中——事实变了，"
                     "理由也就失效了。删掉它（或修好它指的那处）。"))
            continue
        for ev in entry.get("evidence") or []:
            if not (root / ev).exists():
                problems.append(Problem(
                    key, f"[baseline] evidence 指的 {ev} 不存在——"
                         f"凭据被删掉了，豁免还在。"))
        if entry.get("status") not in ("accepted", "todo"):
            problems.append(Problem(
                key, "[baseline] status 只能是 accepted（有理由）或 todo（还没判）。"))
    return problems


def check_history(hits: list[Hit], baseline: Baseline) -> tuple[list[Problem], list[str]]:
    """历史这一段的棘轮：**新增红，消失只提示**。

    历史不可改写。条目消失的唯一途径是有人重写了历史（revoke 做完了），
    把它判红等于惩罚"已经修好"。
    """
    problems: list[Problem] = []
    notes: list[str] = []
    seen: dict[str, Hit] = {}
    for h in hits:
        seen.setdefault(h.history_key(), h)
    for key, hit in sorted(seen.items()):
        entry = baseline.history.get(key)
        if entry is None:
            problems.append(Problem(
                key, f"[history] 历史里有一枚还没登记的凭据：{hit.path} 的 "
                     f"[{hit.rule}] {mask(hit.value)}。它只能 revoke（改掉当前文件"
                     f"不够，历史里的还在别人的 clone 里）。处置完再把指纹写进"
                     f"基线的 history.entries。"))
            continue
        if not str(entry.get("reason") or "").strip():
            problems.append(Problem(key, "[history] 条目没有 reason。"))
        status = entry.get("status")
        if status not in _HISTORY_STATUS:
            problems.append(Problem(
                key, f"[history] status 只能是 {' / '.join(_HISTORY_STATUS)}。"))
        elif status == "pending-rotation":
            notes.append(f"[history] {hit.rule} {mask(hit.value)} 还没换钥"
                         f"（{entry.get('where', '?')}）——它可能现在仍是活的。")
    for key in sorted(baseline.history):
        if key not in seen:
            notes.append(f"[history] {key} 已不在历史里（大概是重写过了）——"
                         f"可以把这条基线删掉。")
    return problems, notes


#: 历史基线的三种状态。`pending-rotation` 是**故意留的中间态**：它让闸门可以是绿的，
#: 但每次运行都会把"这枚钥还没换"打印出来。把"未处置"也判红，第一天就会被关掉；
#: 把"未处置"写成 revoked 则是撒谎——两种都不如一个会一直叫的提示。
_HISTORY_STATUS = ("revoked", "pending-rotation", "risk-accepted")


# --------------------------------------------------------------------------- CLI


def _emit_baseline(hits: list[Hit], history_hits: list[Hit]) -> str:
    tree: dict[str, dict] = {}
    for h in hits:
        tree[h.key()] = {"status": "todo", "reason": "", "evidence": []}
    hist: dict[str, dict] = {}
    for h in history_hits:
        hist[h.history_key()] = {"status": "risk-accepted", "reason": "",
                                 "where": f"{h.path}:{h.line}",
                                 "masked": mask(h.value)}
    return json.dumps({"entries": tree, "history": {"entries": hist}},
                      ensure_ascii=False, indent=2, sort_keys=True)


def run(argv: list[str] | None = None, root: Path = ROOT,
        baseline_path: Path | None = None) -> int:
    ap = argparse.ArgumentParser(description="密钥闸：凭据形状的静态判据")
    ap.add_argument("--gate", action="store_true", help="闸门模式：有问题就非 0 退出")
    ap.add_argument("--history", action="store_true", help="连历史一起扫（慢，但也就几秒）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--emit-baseline", action="store_true",
                    help="按当前命中打印待填理由的基线条目（不会自己接受）")
    args = ap.parse_args(argv)

    # 基线路径可注入：用例要在一个临时 git 仓库里造"新增/失效"两向，不能去改
    # 仓库里那份真基线。
    baseline = Baseline.load(baseline_path or BASELINE)
    hits = scan_tree(root)
    history_hits: list[Hit] = []
    if args.history or args.emit_baseline:
        history_hits = scan_history(root)

    if args.emit_baseline:
        print(_emit_baseline(hits, history_hits))
        return 0

    problems = check_tree(hits, baseline, root)
    notes: list[str] = []
    if args.history:
        hist_problems, notes = check_history(history_hits, baseline)
        problems.extend(hist_problems)

    if args.json:
        print(json.dumps({
            "tree_hits": [h.as_row() for h in hits],
            "history_hits": [h.as_row() for h in history_hits] if args.history else None,
            "problems": [{"where": p.where, "why": p.why} for p in problems],
            "notes": notes,
        }, ensure_ascii=False, indent=2))
    else:
        print(f"当前文件：{len(hits)} 处命中（{len(baseline.tree)} 条基线）")
        if args.history:
            print(f"历史：{len(history_hits)} 处命中（{len(baseline.history)} 条基线）")
        for h in hits:
            print(f"  {h.path}:{h.line}  [{h.rule}]  {mask(h.value)}")
        for p in problems:
            print(f"[红] {p.where}\n     {p.why}")
        for n in notes:
            print(f"[提示] {n}")
        if not problems:
            print("没有未登记的凭据。")

    if problems and args.gate:
        return 1
    return 0


def main() -> int:
    try:
        return run()
    except RuntimeError as exc:  # git 不可用 / 不是仓库
        print(f"[错误] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
