"""`scripts/acc3/find_unwired.py --gate` 的 rejects 用例。

这道闸的判据是棘轮：基线之外的**新增**零引用公开函数 → 红。反例就是那件事本身——
喂一个不在基线里的名字进去，`--gate` 必须非零退出。

它上一轮也没被这一层钉住：`test_wiring_gaps_baseline.py` 判的是"三处缺口是接线问题
而不是逻辑问题"，与这道脚本的退出码没有关系。

## 后面两条钉的是判据本身的脆性（不是闸，是"它认不认得出真路由"）

原来的"路由"判据是**装饰器文本的前缀**（`router.` / `app.`）。那不是在问"这条路由
存在吗"，是在问"它是不是写成了 `router.xxx` 这一种样子"：`r = APIRouter(); @r.get`、
`@api_router.get`、`app.add_api_route("/x", handler)` 三种**真注册**全部漏 → 真路由被
算成零引用公开函数（假红）。假红会被加进基线换安宁，加进去之后就再也不会报警了。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

_ACC3 = Path(__file__).resolve().parents[1] / "scripts" / "acc3"
if str(_ACC3) not in sys.path:
    sys.path.insert(0, str(_ACC3))

import find_unwired  # noqa: E402


def _entry(name: str) -> find_unwired.Entry:
    return find_unwired.Entry(name=name, path="app/nowhere.py", line=1)


def test_the_gate_rejects_a_new_unwired_function(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(find_unwired, "scan", lambda: [_entry("brand_new_helper")])
    assert find_unwired.main(["--gate"]) == 1


def test_the_gate_rejects_a_baseline_entry_whose_evidence_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """基线条目指向的证据文件没了 → 也红（豁免理由不成立就不算豁免）。"""
    monkeypatch.setattr(find_unwired, "scan", lambda: [])
    monkeypatch.setattr(find_unwired, "_load_baseline",
                        lambda: {"some_helper": {"status": "accepted", "reason": "r",
                                                 "evidence": ["docs/NEVER-EXISTED.md"]}})
    assert find_unwired.main(["--gate"]) == 1


def test_the_gate_passes_on_the_real_checkout() -> None:
    """正例：真仓库是绿的（基线覆盖了现存零引用）。"""
    assert find_unwired.main(["--gate"]) == 0


# ---------------------------------------------------------------- 判据自己的脆性


def _old_route_tagged(path: Path) -> set[str]:
    """**换之前**的判据：装饰器文本以 `router.` / `app.` 开头才算"这条有路由"。

    留在这里不是为了用它，是为了让"换之前会假红"有可执行的证据。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    tagged: set[str] = set()
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if ast.unparse(decorator).startswith(("router.", "app.")):
                tagged.add(node.name)
    return tagged


_FIXTURE = '''\
from fastapi import APIRouter


router = APIRouter()
r = APIRouter()
api_router = APIRouter()


@router.get("/known")
def handler_plain():
    return 1


@r.get("/short-name")
def handler_short():
    return 2


@api_router.post("/prefixed")
def handler_prefixed():
    return 3


def handler_registered():
    return 4
'''

_MAIN_FIXTURE = '''\
from fastapi import FastAPI

from app.mod import handler_registered

app = FastAPI()
app.add_api_route("/by-call", handler_registered)
'''


def _fake_app(tmp_path: Path) -> Path:
    app = tmp_path / "app"
    app.mkdir()
    (app / "mod.py").write_text(_FIXTURE, encoding="utf-8")
    (app / "main.py").write_text(_MAIN_FIXTURE, encoding="utf-8")
    return app


def test_a_router_bound_to_another_name_is_still_a_route(tmp_path: Path) -> None:
    """`r = APIRouter(); @r.get` 与 `@api_router.get` 是真路由，不许被算成零引用。"""
    app = _fake_app(tmp_path)
    routers = find_unwired._router_names(app)
    assert {"router", "r", "api_router", "app"} <= routers

    tags = {name: tags for name, _line, tags in
            find_unwired._public_defs(app / "mod.py", routers, set())}
    for name in ("handler_plain", "handler_short", "handler_prefixed"):
        assert "route" in tags[name], f"{name} 是真路由，却没有 route 标记：{tags[name]}"

    #: 换之前的读数：三个真路由里它只认得出 `router.` 那一个。
    assert _old_route_tagged(app / "mod.py") == {"handler_plain"}


def test_a_function_registered_by_add_api_route_is_a_route(tmp_path: Path) -> None:
    """`app.add_api_route("/x", handler)` 不是装饰器，所以只看 `decorator_list` 永远看不见。"""
    app = _fake_app(tmp_path)
    endpoints = find_unwired._registered_endpoints(app)
    assert endpoints == {"handler_registered"}

    tags = {name: tags for name, _line, tags in
            find_unwired._public_defs(app / "mod.py", find_unwired._router_names(app),
                                      endpoints)}
    assert "route" in tags["handler_registered"]

    #: 换之前的读数：它连"被这样注册过"这件事都无从知道。
    assert "handler_registered" not in _old_route_tagged(app / "mod.py")


def test_the_real_app_tree_reports_only_router_instances() -> None:
    """真仓库的路由容器全是 `X = APIRouter(...)`，判据在真树上与旧前缀给同一批结果。

    这条挡住"换法把整棵树的路由标记改了一遍"这种静默回归：读数必须与旧判据一致
    （真树里没有 `r = APIRouter()` 这种写法，所以两条判据此刻应当同解）。
    """
    routers = find_unwired._router_names(find_unwired.APP)
    assert "router" in routers and "app" in routers
    for path in sorted(find_unwired.APP.rglob("*.py")):
        old = _old_route_tagged(path)
        now = {name for name, _line, tags in
               find_unwired._public_defs(path, routers, set()) if "route" in tags}
        assert old <= now, f"{path} 里这些路由丢了：{sorted(old - now)}"
