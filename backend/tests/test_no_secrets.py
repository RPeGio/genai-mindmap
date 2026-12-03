"""密钥闸（`scripts/check_no_secrets.py`）的用例。

这一组用例只判一件事：**闸门的判据是不是它自己说的那样**。四条都在这里钉着：

1. 各档命中真的会红，而占位符 / 间接读（`os.environ`）真的不红；
2. 白名单是**棘轮**：新增即红、基线失效也红、缺理由也红、evidence 丢了也红；
3. 历史扫描能抓到"密钥进来又删掉"——当前文件扫描永远看不见的那一档；
4. **输出里不含明文**（前 5 + 星号 + 后 4），因为 CI 日志与终端回滚都会留档。

第 3 条的历史夹具走真 git：`git init` + 两次提交（先加后删）。这是整个文件里
唯一"重"的地方，也是这道闸唯一无法用纯文本模拟的地方——它判的正是历史。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import check_no_secrets as gate  # noqa: E402  （要在 sys.path 之后才能导入）

#: 造形状用的假密钥。**必须够长到跨过 `sk_key` 的 30 字符线**，且全是同一个
#: 字符——这样它在真实仓库里出现也不会是任何服务的钥（`A` 重复 40 次没有任何熵）。
FAKE = "sk-" + "A" * 40

#: 本文件里**没有一个完整的凭据形状字面量**，全部在运行时拼。这不只是为了让
#: 这道闸自己不红：别人拿任何别的密钥扫描器扫这个仓库时，同样不该在测试里
#: 扫出五个形状命中。用例要的是"形状"，而那可以拼出来。
SHAPES = [
    ('aws = "' + "AKIA" + 'IOSFODNN7EXAMPLE"', "aws_akid"),
    ('t = "' + "ghp_" + "b" * 30 + '"', "github_token"),
    ('s = "' + "xoxb-" + '1234567890-abcdef' + '"', "slack_token"),
    ('h = "' + "-----BEGIN " + 'RSA PRIVATE KEY-----"', "private_key"),
]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True)


def _commit(repo: Path, msg: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", msg, "--allow-empty")


@pytest.fixture
def repo(tmp_path):
    """一个真 git 仓库。密钥闸读 `git ls-files` 与 `rev-list`，假目录糊不过去。"""
    _git(tmp_path, "init", "-q")
    return tmp_path


def _baseline(repo: Path, entries: dict | None = None,
              history: dict | None = None) -> Path:
    path = repo / "_baseline.json"
    path.write_text(json.dumps({"entries": entries or {},
                                "history": {"entries": history or {}}},
                               ensure_ascii=False), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- 判据


def test_credential_shape_hits():
    hits = gate.scan_text("a.py", f'K = "{FAKE}"\n')
    assert [h.rule for h in hits] == ["sk_key"]
    assert hits[0].value == FAKE


@pytest.mark.parametrize("line, rule", SHAPES)
def test_other_credential_shapes(line, rule):
    assert [h.rule for h in gate.scan_text("a.py", line + "\n")] == [rule]


def test_assigned_hit_and_indirection_excluded():
    # 值必须跨过 16 字符线；名字是"前缀 + PASSWORD"的复合形态，`\b` 在那里不成立
    line = "MINDMAP_NEO4J_PASSWORD=" + "RealPassw0rd2026x\n"
    assert [h.rule for h in gate.scan_text("a.py", line)] == ["assigned"]
    # 从环境读：这里没有值，读不到才是"密钥缺失"，由 env_default 那一档管
    assert gate.scan_text("a.py", 'K = os.environ["MINDMAP_LLM_API_KEY"]\n') == []


def test_env_default_narrowing():
    """今天事故的形态要红；同样是"字面量默认值"的基址/路径不要红。"""
    blobby = "2f9c1b7ae4d8c05f6a3b9e2d7c1f8a04"  # 不带前缀的真密钥形状
    hit = gate.scan_text("a.py", 'K = os.environ.get("MINDMAP_LLM_API_KEY", "%s")\n' % blobby)
    assert [h.rule for h in hit] == ["env_default"]
    # 名字不像凭据，但默认值自带凭据形状 → 也红（两条收窄条件满足其一即可）
    assert "env_default" in {h.rule for h in gate.scan_text(
        "a.py", 'K = os.environ.get("SOMETHING_ELSE", "%s")\n' % FAKE)}
    assert gate.scan_text("a.py", 'U = os.getenv("MINDMAP_LLM_BASE_URL", "https://api.deepseek.com/v1")\n') == []
    assert gate.scan_text("a.py", 'P = os.getenv("MINDMAP_BACKEND_PORT", "http://127.0.0.1:8000")\n') == []


def test_dsn_password_and_template_excluded():
    leak = "dsn: postgresql://" + "postgres:postgres@localhost:5432/t\n"
    assert [h.rule for h in gate.scan_text("c.yml", leak)] == ["dsn_password"]
    # 模板：口令位是变量引用或中文占位，不是值
    assert gate.scan_text("c.yml", "dsn: postgresql://u:${MINDMAP_PG_PASSWORD}@h:5432/d\n") == []
    assert gate.scan_text("d.md", "postgresql://mindmap:口令@127.0.0.1:5432/mindmaps\n") == []
    # f-string 拼装之前的那段文本：花括号里是变量名，渲染出来不是口令。
    # 这条是真出现过的形状——`backend/scripts/start_dev.py` 手拼连接串，
    # 闸门把 `{user}:{password}` 读成了"用户名:口令"。
    assert gate.scan_text(
        "e.py",
        'dsn = f"postgresql://{user}:{password}@{host}:{port}/{db}"\n',
    ) == []
    # 半截字面量不算占位：花括号外面还有字母数字，就可能是真口令。
    # 拼起来写而不是写成字面量——这道闸会扫它自己的用例文件。
    mixed = "dsn = f\"postgresql://postgres:p" + "@ss{word}@h:5432/d\"\n"
    assert [h.rule for h in gate.scan_text("f.py", mixed)] == ["dsn_password"]


@pytest.mark.parametrize("value", [
    "xxxxxxxxxxxxxxxxxxxx", "your-api-key-here-xx", "<口令>", "***",
    "${VAR}", "%MINDMAP_KEY%", "aaaaaaaaaaaa", "CHANGEME-changeme-1",
    "口令口令口令口令", "placeholder-token",
    # f-string 占位：整段只有花括号，没有字面字符
    "{password}", "{user}:{password}", "{user}:{password}@{host}:{port}",
])
def test_placeholders_are_not_hits(value):
    assert gate.is_placeholder(value)
    assert gate.scan_text("a.py", f'SECRET = "{value}"\n') == []


def test_mask_never_reveals_the_value():
    """打码是 `前5 + ****** + 后4`；短值更狠。**明文一个字符都不能多给。**

    判据不是"看起来够模糊"，而是：可见字符必须**恰好**是首尾那几段，
    中间那段既不出现也不泄露长度（星号恒为 6）。
    """
    for value in ("aaaa", "abcdefgh", "abcdefghijkl", "abcdefghijklmnop", FAKE):
        masked = gate.mask(value)
        assert "*" * 6 in masked
        assert value not in masked
        kept = [ch for ch in masked if ch != "*"]
        n = len(value)
        if n <= 4:
            assert kept == []
        elif n <= 8:
            assert kept == [value[0], value[-1]]
        elif n <= 12:
            assert kept == list(value[:2] + value[-2:])
        else:
            assert kept == list(value[:5] + value[-4:])
        # 至少丢掉三分之一的字符（含长度已换不出来的部分）
        assert len(kept) < n


# --------------------------------------------------------------------------- 棘轮


def test_gate_red_for_new_hit(repo, capsys):
    (repo / "leak.py").write_text(f'K = os.environ.get("MINDMAP_LLM_API_KEY", "{FAKE}")\n',
                                  encoding="utf-8")
    _commit(repo, "add")
    baseline_path = _baseline(repo)
    assert gate.run(["--gate"], root=repo, baseline_path=baseline_path) == 1
    out = capsys.readouterr().out
    assert "不在白名单里" in out
    assert FAKE not in out  # 硬要求：不打印明文
    assert gate.mask(FAKE) in out


def test_gate_green_with_baseline(repo):
    (repo / "leak.py").write_text(f'K = "{FAKE}"\n', encoding="utf-8")
    _commit(repo, "add")
    hit = gate.scan_tree(repo)[0]
    baseline_path = _baseline(repo, entries={
        hit.key(): {"status": "accepted", "reason": "用例造的假货",
                    "evidence": ["leak.py"]}})
    assert gate.run(["--gate"], root=repo, baseline_path=baseline_path) == 0


def test_baseline_stale_reds(repo, capsys):
    """基线失效也红：理由还在、事实变了。"""
    (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
    _commit(repo, "add")
    baseline_path = _baseline(repo, entries={
        "clean.py::sk_key::deadbeefdeadbeef": {
            "status": "accepted", "reason": "它已经不在了", "evidence": ["clean.py"]}})
    assert gate.run(["--gate"], root=repo, baseline_path=baseline_path) == 1
    assert "匹配不到任何命中" in capsys.readouterr().out


def test_baseline_without_reason_reds(repo):
    (repo / "leak.py").write_text(f'K = "{FAKE}"\n', encoding="utf-8")
    _commit(repo, "add")
    hit = gate.scan_tree(repo)[0]
    baseline_path = _baseline(repo, entries={hit.key(): {"status": "accepted", "reason": "  "}})
    assert gate.run(["--gate"], root=repo, baseline_path=baseline_path) == 1


def test_baseline_evidence_missing_reds(repo):
    (repo / "leak.py").write_text(f'K = "{FAKE}"\n', encoding="utf-8")
    _commit(repo, "add")
    hit = gate.scan_tree(repo)[0]
    baseline_path = _baseline(repo, entries={
        hit.key(): {"status": "accepted", "reason": "有理由",
                    "evidence": ["gone.py"]}})
    assert gate.run(["--gate"], root=repo, baseline_path=baseline_path) == 1


# --------------------------------------------------------------------------- 历史


def test_history_catches_added_then_deleted(repo):
    """**删掉不等于没泄漏过。** 当前文件一处不剩，历史里还在。

    这一条是整道闸存在的理由：2026-11-28 那五个脚本当前文件全干净，
    只扫当前文件的闸门会说"干净"，而它在公开历史里待了五天。
    """
    (repo / "leak.py").write_text(f'K = os.environ.get("MINDMAP_LLM_API_KEY", "{FAKE}")\n',
                                  encoding="utf-8")
    _commit(repo, "add")
    (repo / "leak.py").write_text('K = os.environ.get("MINDMAP_LLM_API_KEY")\n',
                                  encoding="utf-8")
    _commit(repo, "remove")

    assert gate.scan_tree(repo) == []          # 当前文件：干净
    history = gate.scan_history(repo)          # 历史：还在
    assert {h.rule for h in history} == {"sk_key", "env_default"}

    baseline_path = _baseline(repo)
    assert gate.run(["--history", "--gate"], root=repo, baseline_path=baseline_path) == 1

    # 登记之后转绿，且指纹对同一个值是稳定的
    hist = {h.history_key(): {"status": "pending-rotation",
                              "reason": "用例造的", "where": "leak.py:1"}
            for h in history}
    baseline_path = _baseline(repo, history=hist)
    assert gate.run(["--history", "--gate"], root=repo, baseline_path=baseline_path) == 0


def test_history_baseline_disappearing_only_notes(repo, capsys):
    """历史基线消失只提示不判红：那说明历史被重写过，也就是修好了。"""
    (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
    _commit(repo, "add")
    baseline_path = _baseline(repo, history={
        "sk_key::deadbeefdeadbeef": {"status": "revoked", "reason": "已换钥"}})
    assert gate.run(["--history", "--gate"], root=repo, baseline_path=baseline_path) == 0
    assert "已不在历史里" in capsys.readouterr().out


# --------------------------------------------------------------------------- 本仓


def test_repository_is_clean():
    """本仓当前树必须是干净的（这条同时是"基线没过期"的自检）。"""
    hits = gate.scan_tree()
    baseline = gate.Baseline.load()
    problems = gate.check_tree(hits, baseline)
    assert problems == [], "\n".join(f"{p.where}: {p.why}" for p in problems)
