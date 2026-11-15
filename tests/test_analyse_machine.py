import json
import subprocess
from pathlib import Path

import pytest

from errpath.analyse import analyse_path, analyse_source
from errpath.diagram import render_function
from errpath.ir import Branch, Fail, Panic, Step, Succeed, to_dict
from errpath.machine import function_to_machine
from errpath.review import compare, compare_paths, run

ROOT = Path(__file__).resolve().parents[1]
CHECKOUT = ROOT / "examples" / "checkout.py"


def test_analyse_checkout_place_order() -> None:
    report = analyse_path(CHECKOUT)
    names = {f.name for f in report.functions}
    assert "place_order" in names
    assert "price" in names

    place = next(f for f in report.functions if f.name == "place_order")
    step_names = [n.name for n in place.nodes if isinstance(n, Step)]
    assert step_names == ["price", "charge", "save_order", "send_confirmation"]

    # Coupon check is under a branch
    branch = next(n for n in place.nodes if isinstance(n, Branch))
    assert [n.name for n in branch.arms[0].body] == ["validate_coupon"]
    assert isinstance(place.nodes[-1], Succeed)

    price = next(f for f in report.functions if f.name == "price")
    assert price.returns.error == "PriceError"


def test_machine_json_checkout() -> None:
    report = analyse_path(CHECKOUT)
    place = next(f for f in report.functions if f.name == "place_order")
    machine = function_to_machine(place)

    assert machine["id"] == "place_order"
    assert "states" in machine
    assert machine["initial"] in machine["states"]

    finals = {
        name: state for name, state in machine["states"].items() if state.get("type") == "final"
    }
    assert "Success" in finals
    error_finals = [s for s in finals.values() if "error" in s.get("tags", [])]
    assert error_finals, "expected tagged error finals for autovisualizer"

    # Round-trip JSON
    json.loads(json.dumps(machine))


def test_diagram_contains_steps() -> None:
    report = analyse_path(CHECKOUT)
    place = next(f for f in report.functions if f.name == "place_order")
    mermaid = render_function(place)
    assert mermaid.startswith("flowchart LR")
    assert "price" in mermaid
    assert "Done" in mermaid


def test_panic_and_swallow_findings() -> None:
    src = """
from errpath import Ok, Result

def inner() -> Result[int, ValueError]:
    return Ok(1)

def bad() -> Result[int, ValueError]:
    x = inner().unwrap()
    _ = inner()
    return Ok(x)
"""
    report = analyse_source(src, file="bad.py", module="bad")
    assert [f.rule for f in report.findings] == ["no-panic", "no-swallow"]


def test_early_return_err() -> None:
    src = """
from errpath import Err, Ok, Result

def check(n: int) -> Result[int, ValueError]:
    if n < 0:
        return Err(ValueError("neg"))
    return Ok(n)
"""
    report = analyse_source(src, file="check.py", module="check")
    fn = report.functions[0]
    branch, done = fn.nodes
    assert isinstance(branch, Branch)
    assert branch.arms[0].body == [Fail(error="ValueError", line=6)]
    assert isinstance(done, Succeed)


def test_ir_schema_keys() -> None:
    report = analyse_path(CHECKOUT)
    data = to_dict(report)
    assert data["schema_version"] == 1
    assert "coverage" in data
    assert "functions" in data
    assert "findings" in data


def test_review_compare_paths(tmp_path: Path) -> None:
    base = tmp_path / "base"
    head = tmp_path / "head"
    base.mkdir()
    head.mkdir()
    base_src = """
from errpath import Ok, Result, safe

def step() -> Result[int, ValueError]:
    return Ok(1)

@safe
def flow() -> int:
    return step().unwrap()
"""
    head_src = """
from errpath import Ok, Result, safe

def step() -> Result[int, ValueError]:
    return Ok(1)

@safe
def flow() -> int:
    _ = step()
    return step().unwrap()
"""
    (base / "m.py").write_text(base_src)
    (head / "m.py").write_text(head_src)
    review = compare_paths(base, head)
    assert review.changed
    assert [nf.finding.rule for nf in review.new_findings] == ["no-swallow"]


UNWRAP_SRC = """
from errpath import Ok, Result

def a() -> Result[int, ValueError]:
    return Ok(1)

def b() -> Result[int, KeyError]:
    return Ok(1)

def f() -> Result[int, ValueError]:
    x = a().unwrap()
    y = b()
    return Ok(x)
"""


def test_moved_finding_is_not_new() -> None:
    head = UNWRAP_SRC.replace("def f()", "# a comment\ndef f()")
    review = compare(analyse_source(UNWRAP_SRC, file="m.py"), analyse_source(head, file="m.py"))
    assert review.new_findings == []
    assert review.risk.value == "low"


def test_second_identical_unwrap_is_new() -> None:
    head = UNWRAP_SRC.replace("    y = b()", "    y = b()\n    z = a().unwrap()")
    review = compare(analyse_source(UNWRAP_SRC, file="m.py"), analyse_source(head, file="m.py"))
    assert [nf.finding.rule for nf in review.new_findings] == ["no-panic"]


def test_return_unwrap_outside_safe_is_a_panic() -> None:
    src = """
from errpath import Ok, Result
def inner() -> Result[int, ValueError]:
    return Ok(1)
def f() -> Result[int, ValueError]:
    return inner().unwrap()
"""
    report = analyse_source(src)
    assert [x.rule for x in report.findings] == ["no-panic"]
    step, panic, done = report.functions[1].nodes
    assert (step.name, step.error) == ("inner", "ValueError")
    assert isinstance(panic, Panic)
    assert isinstance(done, Succeed)


def test_path_continues_after_panic() -> None:
    fn = analyse_source(UNWRAP_SRC).functions[-1]
    mermaid = render_function(fn)
    assert '["b"]' in mermaid
    assert "--> Done" in mermaid or "-->|ok| Done" in mermaid

    machine = function_to_machine(fn)
    assert machine["states"]["a_unwrap"]["on"]["ok"]["target"] == "b"
    assert machine["states"]["b"]["on"]["ok"]["target"] == "Success"


def test_no_false_swallow_for_unrelated_calls() -> None:
    src = """
from errpath import Ok, Result
import orders

def update() -> Result[int, ValueError]:
    return Ok(1)

def f(d: dict) -> Result[int, ValueError]:
    d.update({"a": 1})
    _ = print("hi")
    orders.update()
    return Ok(1)
"""
    findings = analyse_source(src).findings
    # Only the module call counts; dict.update and print are not Results.
    assert [(x.rule, x.line) for x in findings] == [("no-swallow", 11)]


def test_method_result_is_tracked() -> None:
    src = """
from errpath import Ok, Result

class Repo:
    def save(self) -> Result[int, IOError]:
        return Ok(1)

    def run(self) -> Result[int, IOError]:
        _ = self.save()
        return Ok(1)
"""
    assert [x.rule for x in analyse_source(src).findings] == ["no-swallow"]


def test_async_steps_are_seen() -> None:
    src = """
from errpath import Ok, Result, safe_async

async def fetch() -> Result[int, TimeoutError]:
    return Ok(1)

@safe_async
async def flow(lock) -> int:
    async with lock:
        x = (await fetch()).unwrap()
    y = await fetch()
    return x
"""
    fn = analyse_source(src).functions[1]
    assert [(n.name, n.error) for n in fn.nodes if isinstance(n, Step)] == [
        ("fetch", "TimeoutError"),
        ("fetch", "TimeoutError"),
    ]


def test_try_else_comes_before_finally() -> None:
    src = """
from errpath import Ok, Result
def a() -> Result[int, ValueError]:
    return Ok(1)
def b() -> Result[int, KeyError]:
    return Ok(1)
def f() -> Result[int, ValueError]:
    try:
        pass
    except OSError:
        pass
    else:
        x = a()
    finally:
        y = b()
    return Ok(1)
"""
    fn = analyse_source(src).functions[-1]
    branch, finally_step, done = fn.nodes
    assert isinstance(branch, Branch)
    assert [arm.label for arm in branch.arms] == ["ok", "except OSError"]
    assert [n.name for n in branch.arms[0].body] == ["a"]  # else runs on the ok path
    assert (finally_step.name, isinstance(done, Succeed)) == ("b", True)


def test_tree_skips_virtualenv(tmp_path: Path) -> None:
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "dep.py").write_text(
        "from errpath import Result\ndef update() -> Result[int, int]: ...\n"
    )
    (tmp_path / "app.py").write_text(
        "from errpath import Ok, Result\n"
        "def f(d: dict) -> Result[int, int]:\n"
        "    update()\n"
        "    return Ok(1)\n"
    )
    report = analyse_path(tmp_path)
    assert report.support_files_skipped == 1
    assert report.findings == []


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def test_run_against_git_refs(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "m.py").write_text(UNWRAP_SRC)
    (tmp_path / "README.md").write_text("x")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    (tmp_path / "src" / "m.py").write_text(UNWRAP_SRC.replace("    y = b()", "    _ = b()"))
    _git(tmp_path, "commit", "-qam", "head")

    review = run(repo=tmp_path, base="HEAD~1", head="HEAD", paths=["src"], diagrams="open")
    assert [nf.finding.file for nf in review.new_findings] == ["src/m.py"]
    assert "<details open>" in review.markdown

    with pytest.raises(subprocess.CalledProcessError):
        run(repo=tmp_path, base="no-such-ref")


BASE_SRC = """
from errpath import Err, Ok, Result

def a() -> Result[int, KeyError]:
    return Ok(1)
"""


def test_except_handler_is_not_the_happy_path() -> None:
    src = (
        BASE_SRC
        + """
def f() -> Result[int, ValueError]:
    try:
        x = a()
    except OSError:
        return Err(ValueError())
    return Ok(1)
"""
    )
    machine = function_to_machine(analyse_source(src).functions[-1])
    states = machine["states"]
    assert states["a"]["on"]["ok"]["target"] == "Success"
    branch = states[machine["initial"]]
    assert branch["on"]["except_OSError"]["target"] == "recover_try"
    assert states["recover_try"]["on"]["ok"]["target"] == "ValueError"


def test_added_and_removed_functions_are_reported() -> None:
    extra = (
        BASE_SRC
        + """
def g() -> Result[int, ValueError]:
    return Err(ValueError())
"""
    )
    added = compare(analyse_source(BASE_SRC, file="m.py"), analyse_source(extra, file="m.py"))
    assert added.changed
    assert added.risk.value == "moderate"
    assert [(c.id, c.status.value) for c in added.functions] == [("g", "added")]
    assert "(added)" in added.markdown

    removed = compare(analyse_source(extra, file="m.py"), analyse_source(BASE_SRC, file="m.py"))
    assert [(c.id, c.status.value, c.diagram) for c in removed.functions] == [
        ("g", "removed", None)
    ]
    assert [i.label for i in removed.functions[0].removed] == ["ValueError"]


def test_repeated_step_is_a_change() -> None:
    base = BASE_SRC + "def f() -> Result[int, KeyError]:\n    x = a()\n    return Ok(x)\n"
    head = base.replace("    x = a()\n", "    x = a()\n    y = a()\n")
    review = compare(analyse_source(base, file="m.py"), analyse_source(head, file="m.py"))
    assert [(c.id, [i.label for i in c.added]) for c in review.functions] == [("f", ["a"])]
    reverse = compare(analyse_source(head, file="m.py"), analyse_source(base, file="m.py"))
    assert [i.label for i in reverse.functions[0].removed] == ["a"]


def test_finally_return_overrides_try_return() -> None:
    src = """
from errpath import Err, Ok, Result
def f() -> Result[int, ValueError]:
    try:
        return Ok(1)
    finally:
        return Err(ValueError())
"""
    machine = function_to_machine(analyse_source(src).functions[0])
    branch = machine["states"][machine["initial"]]
    assert branch["on"]["ok"]["target"] == "ValueError"
    targets = {t["target"] for st in machine["states"].values() for t in st.get("on", {}).values()}
    assert "Success" not in targets


def test_finally_runs_before_return_and_break() -> None:
    src = (
        BASE_SRC
        + """
def f(items: list) -> Result[int, KeyError]:
    for item in items:
        try:
            if item:
                break
            for inner in item:
                continue
            return Ok(1)
        finally:
            done = a()
    return Ok(0)
"""
    )
    loop = analyse_source(src).functions[-1].nodes[0]
    try_branch = loop.body[0]
    ok_arm = try_branch.arms[0].body
    if_branch, inner_loop, cleanup, ret = ok_arm[0], ok_arm[1], ok_arm[2], ok_arm[3]
    # break leaves the try, so finally runs first
    assert [type(n).__name__ for n in if_branch.arms[0].body] == ["Step", "Jump"]
    # continue in the nested loop stays inside the try, so no finally there
    assert [type(n).__name__ for n in inner_loop.body] == ["Jump"]
    # return runs finally first
    assert (cleanup.name, isinstance(ret, Succeed)) == ("a", True)


def test_reordered_steps_are_a_change() -> None:
    src = (
        BASE_SRC
        + """
def b() -> Result[int, OSError]:
    return Ok(1)
def f() -> Result[int, KeyError]:
    x = a()
    y = b()
    return Ok(1)
"""
    )
    head = src.replace("    x = a()\n    y = b()\n", "    y = b()\n    x = a()\n")
    review = compare(analyse_source(src, file="m.py"), analyse_source(head, file="m.py"))
    assert review.changed
    (change,) = review.functions
    assert [i.label for i in change.added] == [i.label for i in change.removed]
    assert len(change.added) == 1


def _targets(machine: dict) -> set[str]:
    return {t["target"] for st in machine["states"].values() for t in st.get("on", {}).values()}


def test_error_exit_runs_finally() -> None:
    src = """
from errpath import Ok, Result, safe
def a() -> Result[int, ValueError]:
    return Ok(1)
@safe
def f() -> int:
    try:
        return a().unwrap()
    finally:
        return 0
"""
    fn = analyse_source(src).functions[-1]
    machine = function_to_machine(fn)
    # finally returns, so a failing a() still ends in Ok(0): no ValueError exit
    assert machine["states"]["a"]["on"]["err"]["target"] == "Success"
    assert "ValueError" not in _targets(machine)
    assert "ValueError" not in render_function(fn)


def test_error_exit_runs_cleanup_then_errors() -> None:
    src = """
from errpath import Ok, Result
def a() -> Result[int, ValueError]:
    return Ok(1)
def close() -> Result[None, OSError]:
    return Ok(None)
def f() -> Result[int, ValueError]:
    try:
        x = a().unwrap()
    finally:
        done = close()
    return Ok(x)
"""
    machine = function_to_machine(analyse_source(src).functions[-1])
    states = machine["states"]
    # a's error and the panic both run close() before reaching their error state
    cleanup_from_err = states[states["a"]["on"]["err"]["target"]]
    assert cleanup_from_err["on"]["ok"]["target"] == "ValueError"
    cleanup_from_panic = states[states["a_unwrap"]["on"]["err"]["target"]]
    assert cleanup_from_panic["on"]["ok"]["target"] == "Panic"


def test_nested_finally_runs_inner_then_outer() -> None:
    src = """
from errpath import Ok, Result
def a() -> Result[int, ValueError]:
    return Ok(1)
def inner_close() -> Result[None, OSError]:
    return Ok(None)
def outer_close() -> Result[None, KeyError]:
    return Ok(None)
def f() -> Result[int, ValueError]:
    try:
        try:
            x = a()
        finally:
            i = inner_close()
    finally:
        o = outer_close()
    return Ok(1)
"""
    outer = analyse_source(src).functions[-1].nodes[0]
    inner = outer.arms[0].body[0]
    step = inner.arms[0].body[0]
    assert [n.name for n in step.cleanup] == ["inner_close", "outer_close"]


CATCH_SRC = """
from errpath import Ok, Result, safe

class AppError(Exception):
    pass

class PriceError(AppError):
    pass

def a() -> Result[int, ValueError]:
    return Ok(1)

def k() -> Result[int, KeyError]:
    return Ok(1)

def p() -> Result[int, PriceError]:
    return Ok(1)

def close() -> Result[None, OSError]:
    return Ok(None)
"""


def _fn(body: str, name: str = "f"):
    return next(f for f in analyse_source(CATCH_SRC + body).functions if f.name == name)


def test_matching_except_catches_step_error() -> None:
    fn = _fn("""
@safe
def f() -> int:
    try:
        x = a().unwrap()
    except KeyError:
        return 1
    except ValueError:
        return 2
    return x
""")
    machine = function_to_machine(fn)
    states = machine["states"]
    assert "err" not in states["a"]["on"]  # nothing escapes
    handler = states["a"]["on"]["err_ValueError"]["target"]
    # first matching handler wins: ValueError, not KeyError
    assert handler == states[machine["initial"]]["on"]["except_ValueError"]["target"]
    assert states[handler]["description"] == "except ValueError"
    assert "ValueError" not in _targets(machine)
    mermaid = render_function(fn)
    assert '["recover except ValueError"]' in mermaid
    assert '[/"ValueError"/]' not in mermaid


def test_handler_matches_by_inheritance() -> None:
    user = _fn("""
@safe
def f() -> int:
    try:
        x = p().unwrap()
    except AppError:
        return 0
    return x
""")
    assert user.nodes[0].arms[0].body[0].caught_by["PriceError"].how == "except AppError"
    builtin = _fn("""
@safe
def f() -> int:
    try:
        x = k().unwrap()
    except LookupError:
        return 0
    return x
""")
    assert builtin.nodes[0].arms[0].body[0].caught_by["KeyError"].how == "except LookupError"


def test_non_matching_or_non_raising_errors_are_not_caught() -> None:
    wrong_type = _fn("""
@safe
def f() -> int:
    try:
        x = a().unwrap()
    except KeyError:
        return 0
    return x
""")
    assert wrong_type.nodes[0].arms[0].body[0].caught_by == {}
    assert function_to_machine(wrong_type)["states"]["a"]["on"]["err"]["target"] == "ValueError"

    # a() returns Err as a value without raising, so except never sees it
    no_raise = _fn("""
def f() -> Result[int, ValueError]:
    try:
        x = a()
    except ValueError:
        return Ok(0)
    return Ok(1)
""")
    assert no_raise.nodes[0].arms[0].body[0].caught_by == {}

    # errors raised in else are not caught by the same try
    in_else = _fn("""
@safe
def f() -> int:
    try:
        pass
    except ValueError:
        return 0
    else:
        x = a().unwrap()
    return 1
""")
    assert in_else.nodes[0].arms[0].body[0].caught_by == {}


def test_panic_outside_safe_is_caught() -> None:
    fn = _fn("""
def f() -> Result[int, ValueError]:
    try:
        x = a().unwrap()
    except ValueError:
        return Ok(0)
    return Ok(x)
""")
    step, panic = fn.nodes[0].arms[0].body[:2]
    assert step.caught_by["ValueError"].handler == "try1#1"
    assert panic.caught_by["ValueError"].handler == "try1#1"
    assert panic.error == "ValueError"
    assert [f.rule for f in analyse_source(CATCH_SRC).findings] == []


def test_caught_by_outer_try_runs_inner_finally_first() -> None:
    fn = _fn("""
@safe
def f() -> int:
    try:
        try:
            x = a().unwrap()
        except KeyError:
            return 1
        finally:
            c = close()
    except ValueError:
        return 2
    return x
""")
    outer = fn.nodes[0]
    inner = outer.arms[0].body[0]
    step = inner.arms[0].body[0]
    catch = step.caught_by["ValueError"]
    assert catch.handler == "try1#1"
    assert [n.name for n in catch.cleanup] == ["close"]

    machine = function_to_machine(fn)
    states = machine["states"]
    cleanup_state = states[states["a"]["on"]["err_ValueError"]["target"]]
    handler = states[machine["initial"]]["on"]["except_ValueError"]["target"]
    assert cleanup_state["on"]["ok"]["target"] == handler


def test_union_members_route_to_their_own_handlers() -> None:
    src = (
        CATCH_SRC
        + """
def u() -> Result[int, ValueError | KeyError]:
    return Ok(1)

@safe
def f() -> int:
    try:
        x = u().unwrap()
    except ValueError:
        return 0
    except KeyError:
        return 1
    return x
"""
    )
    machine = function_to_machine(analyse_source(src).functions[-1])
    on = machine["states"]["u"]["on"]
    branch = machine["states"][machine["initial"]]["on"]
    assert on["err_ValueError"]["target"] == branch["except_ValueError"]["target"]
    assert on["err_KeyError"]["target"] == branch["except_KeyError"]["target"]
    assert "err" not in on  # nothing escapes

    partial = function_to_machine(
        analyse_source(src.replace("    except KeyError:\n        return 1\n", "")).functions[-1]
    )
    on = partial["states"]["u"]["on"]
    assert "err_ValueError" in on
    assert on["err"]["target"] == "KeyError"  # only the uncaught member escapes


def test_unknown_error_may_hit_any_handler() -> None:
    typed = _fn("""
@safe
def f(r) -> int:
    try:
        x = r.unwrap()
    except KeyError:
        return 0
    return x
""")
    step = typed.nodes[0].arms[0].body[0]
    assert step.error is None
    assert set(step.caught_by) == {"KeyError"}
    on = function_to_machine(typed)["states"]["r"]["on"]
    assert {"err_KeyError", "err"} <= set(on)  # may be caught, may escape

    catch_all = _fn("""
@safe
def f(r) -> int:
    try:
        x = r.unwrap()
    except KeyError:
        return 0
    except Exception:
        return 1
    return x
""")
    on = function_to_machine(catch_all)["states"]["r"]["on"]
    assert {"err_KeyError", "err_any"} <= set(on)
    assert "err" not in on


def test_review_sees_call_leaving_try_protection() -> None:
    base = (
        CATCH_SRC
        + """
@safe
def f() -> int:
    try:
        x = a().unwrap()
    except ValueError:
        return 0
    else:
        pass
    return 1
"""
    )
    head = base.replace("        x = a().unwrap()\n", "        pass\n").replace(
        "    else:\n        pass\n", "    else:\n        x = a().unwrap()\n"
    )
    review = compare(analyse_source(base, file="m.py"), analyse_source(head, file="m.py"))
    assert review.changed
    (change,) = review.functions
    assert [i.label for i in change.removed] == ["a (caught: ValueError -> except ValueError)"]
    assert [i.label for i in change.added] == ["a"]


def test_diagram_loop_body_returns_to_loop() -> None:
    fn = _fn("""
def f(items: list) -> Result[int, ValueError]:
    for item in items:
        x = a()
    return Ok(1)
""")
    mermaid = render_function(fn)
    ids = {
        label: line.split("[")[0].strip()
        for line in mermaid.splitlines()
        if "[" in line
        for label in [line.split('"')[1]]
        if '"' in line
    }
    step, loop = ids["a"], ids["for item in items"]
    assert f"{step} -->|ok| {loop}" in mermaid
    assert f"{loop} -->|done| Done" in mermaid


def test_review_sees_move_between_same_named_nested_handlers() -> None:
    base = (
        CATCH_SRC
        + """
@safe
def f() -> int:
    try:
        try:
            x = a().unwrap()
        except ValueError:
            return 0
        else:
            pass
    except ValueError:
        raise KeyError()
    return 1
"""
    )
    head = base.replace("            x = a().unwrap()\n", "            pass\n").replace(
        "        else:\n            pass\n", "        else:\n            x = a().unwrap()\n"
    )
    review = compare(analyse_source(base, file="m.py"), analyse_source(head, file="m.py"))
    assert review.changed
    (change,) = review.functions
    assert [i.label for i in change.removed] == ["a (caught: ValueError -> except ValueError)"]
    assert [i.label for i in change.added] == [
        "a (caught: ValueError -> except ValueError (1 try out))"
    ]


def test_typing_union_routes_each_member() -> None:
    src = (
        CATCH_SRC
        + """
from typing import Union
import errors

def u() -> Result[int, Union[ValueError, errors.KeyError]]:
    return Ok(1)

@safe
def f() -> int:
    try:
        x = u().unwrap()
    except ValueError:
        return 0
    except KeyError:
        return 1
    return x
"""
    )
    fns = analyse_source(src).functions
    assert next(f for f in fns if f.name == "u").returns.error == "ValueError | KeyError"
    on = function_to_machine(fns[-1])["states"]["u"]["on"]
    assert {"err_ValueError", "err_KeyError"} <= set(on)
    assert "err" not in on


def test_except_exception_does_not_catch_base_exceptions() -> None:
    src = (
        CATCH_SRC
        + """
class Stop(KeyboardInterrupt):
    pass

def kb() -> Result[int, KeyboardInterrupt]:
    return Ok(1)

def stop() -> Result[int, Stop]:
    return Ok(1)

def lib() -> Result[int, LibError]:
    return Ok(1)

@safe
def f() -> int:
    try:
        x = kb().unwrap()
        y = stop().unwrap()
        z = lib().unwrap()
        w = p().unwrap()
    except Exception:
        return 0
    except BaseException:
        return 1
    return x
"""
    )
    body = analyse_source(src).functions[-1].nodes[0].arms[0].body
    how = {n.name: {k: c.how for k, c in n.caught_by.items()} for n in body}
    assert how["kb"] == {"KeyboardInterrupt": "except BaseException"}
    assert how["stop"] == {"Stop": "except BaseException"}  # user class from KeyboardInterrupt
    assert how["lib"] == {"LibError": "except Exception"}  # unknown hierarchy: assumed Exception
    assert how["p"] == {"PriceError": "except Exception"}


def test_diagram_joins_after_a_fork() -> None:
    report = analyse_path(CHECKOUT)
    place = next(f for f in report.functions if f.name == "place_order")
    mermaid = render_function(place)
    # charge, save_order, send_confirmation drawn once; both coupon arms lead to charge
    assert mermaid.count('["charge"]') == 1
    assert mermaid.count('["save_order"]') == 1
    assert mermaid.count('[/"CardDeclined"/]') == 1
    charge = next(
        line.split("[")[0].strip() for line in mermaid.splitlines() if '["charge"]' in line
    )
    assert sum(line.endswith(f"| {charge}") for line in mermaid.splitlines()) == 2


GAPS_SRC = """
from errpath import Err, Ok, Result, ok, safe_with

class Taken(Exception): ...
class Invalid(Exception): ...

def check(email: str) -> Result[str, Taken]:
    return Ok(email)

@safe_with(Invalid, Taken)
def parse(raw: str) -> str:
    return raw
"""


def _gap_fn(body: str, name: str = "f"):
    report = analyse_source(GAPS_SRC + body, file="gaps.py")
    return report, next(f for f in report.functions if f.name == name)


def test_raise_is_an_exit_with_its_type() -> None:
    _, fn = _gap_fn("""
def f(email: str) -> Result[str, Taken]:
    if not email:
        raise ValueError("empty")
    return Ok(email)
""")
    machine = function_to_machine(fn)
    finals = {k for k, v in machine["states"].items() if v.get("type") == "final"}
    assert finals == {"Success", "ValueError"}
    assert '[/"ValueError"/]' in render_function(fn)


def test_raise_can_be_caught_and_runs_finally() -> None:
    _, fn = _gap_fn("""
def f(email: str) -> Result[str, Taken]:
    try:
        raise KeyError(email)
    except LookupError:
        return Err(Taken())
    finally:
        x = check(email)
""")
    raise_node = fn.nodes[0].arms[0].body[0]
    assert isinstance(raise_node, Panic) and raise_node.terminal
    assert raise_node.caught_by["KeyError"].how == "except LookupError"


def test_ternary_return_keeps_both_arms() -> None:
    _, fn = _gap_fn("""
def f(email: str) -> Result[str, Taken]:
    return Ok(email) if email else Err(Taken())
""")
    (branch,) = fn.nodes
    assert isinstance(branch, Branch)
    assert isinstance(branch.arms[0].body[0], Succeed)
    assert branch.arms[1].body == [Fail(error="Taken", line=15)]


def test_safe_with_function_is_a_result_callee() -> None:
    report, fn = _gap_fn("""
def f(raw: str) -> Result[str, Invalid | Taken]:
    return parse(raw)
""")
    step = fn.nodes[0]
    assert (step.name, step.error) == ("parse", "Invalid | Taken")
    parse = next(f for f in report.functions if f.name == "parse")
    assert parse.returns.error == "Invalid | Taken"
    assert report.unanalysed == []


def test_results_inside_expressions_are_reported_not_dropped() -> None:
    report, _ = _gap_fn("""
def f(emails: list[str]) -> Result[str, Taken]:
    if ok(check(emails[0])):
        return Ok("first")
    names = [check(e).unwrap() for e in emails]
    return Ok(names[0])
""")
    assert [(u.line, u.code) for u in report.unanalysed] == [
        (15, "check(emails[0])"),
        (17, "check(e).unwrap()"),  # one note, not one for check(e) and one for .unwrap()
    ]
    # an unwrap outside @safe is still a crash point, even where it isn't drawn
    assert [(x.rule, x.line) for x in report.findings] == [("no-panic", 17)]
    assert report.coverage.unanalysed == 2


def test_cli_prints_unanalysed_notes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from errpath.cli import main

    source = tmp_path / "gaps.py"
    source.write_text(
        GAPS_SRC
        + """
def f(email: str) -> Result[str, Taken]:
    if ok(check(email)):
        return Ok(email)
    return Err(Taken())
"""
    )
    with pytest.raises(SystemExit) as exit_:
        main(["diagram", str(source), "f"])
    assert exit_.value.code == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("flowchart LR")
    assert "errpath: note: gaps.py:15: Result used inside an expression" in captured.err


def test_review_lists_unanalysed_in_changed_functions() -> None:
    base = GAPS_SRC + "def f(e: str) -> Result[str, Taken]:\n    return Ok(e)\n"
    head = GAPS_SRC + (
        "def f(e: str) -> Result[str, Taken]:\n"
        "    if ok(check(e)):\n"
        "        return Ok(e)\n"
        "    return Err(Taken())\n"
    )
    review = compare(analyse_source(base, file="m.py"), analyse_source(head, file="m.py"))
    assert [u.code for u in review.unanalysed] == ["check(e)"]
    assert "### Not analysed" in review.markdown
    assert "`m.py:14` `check(e)`" in review.markdown


def test_unwrap_of_a_non_exception_error_is_drawn_as_runtime_error() -> None:
    """Python can't raise a str or a model: .unwrap() raises RuntimeError instead."""
    src = """
from dataclasses import dataclass
from enum import Enum
from errpath import Ok, Result, safe
from somewhere import LibError

@dataclass
class Problem:
    code: str

class Kind(Enum):
    MISSING = 1

class NotFound(LookupError): ...

def a() -> Result[int, str]: return Ok(1)
def b() -> Result[int, Problem]: return Ok(1)
def c() -> Result[int, Kind | NotFound]: return Ok(1)
def d() -> Result[int, LibError]: return Ok(1)

@safe
def f() -> int:
    w = a().unwrap()
    x = b().unwrap()
    y = c().unwrap()
    z = d().unwrap()
    return w
"""
    fn = next(f for f in analyse_source(src).functions if f.name == "f")
    assert [(n.name, n.error) for n in fn.nodes if isinstance(n, Step)] == [
        ("a", "RuntimeError"),
        ("b", "RuntimeError"),
        ("c", "RuntimeError | NotFound"),
        ("d", "LibError"),  # imported, hierarchy unknown: assumed to be an exception
    ]
    assert '[/"RuntimeError"/]' in render_function(fn)


def test_nested_helper_calls_belong_to_the_helper() -> None:
    """A nested @safe helper's unwrap must not be blamed on the enclosing function."""
    src = (
        GAPS_SRC
        + """
def parent(email: str) -> Result[str, Taken]:
    @safe_with(Taken)
    def helper() -> str:
        return check(email).unwrap()

    class Inner:
        def method(self) -> str:
            return check(email).unwrap()

    return Ok(email)
"""
    )
    report = analyse_source(src, file="gaps.py")
    # Neither unwrap is pinned on `parent`; the @safe helper is analysed on its own.
    assert report.findings == []
    assert report.unanalysed == []
    assert "helper" in {f.name for f in report.functions}


def test_nested_definitions_still_run_their_header_in_the_parent() -> None:
    """Defaults, decorators and class bases run with the parent; a lambda's body doesn't."""
    src = (
        GAPS_SRC
        + """
def parent(email: str) -> Result[str, Taken]:
    def helper(x=check(email).unwrap(), *, y=check(email).unwrap(), cb=lambda: check(email).unwrap()) -> str:
        return x

    @register(check(email).unwrap())
    class Inner(base(check(email).unwrap())):
        pass

    return Ok(email)
"""
    )
    report = analyse_source(src, file="gaps.py")
    assert [(f.function, f.line) for f in report.findings] == [
        ("parent", 15),
        ("parent", 15),
        ("parent", 18),
        ("parent", 19),
    ]
    # The lambda's body may never run: a note, not a panic.
    lambda_notes = [u for u in report.unanalysed if "lambda" in u.reason]
    assert [u.code for u in lambda_notes] == ["check(email).unwrap()"]


def test_lambda_body_is_a_note_not_a_panic() -> None:
    src = (
        GAPS_SRC
        + "def f(xs: list[str]) -> Result[list[str], Taken]:\n"
        + "    return Ok(sorted(xs, key=lambda x: check(x).unwrap()))\n"
    )
    report = analyse_source(src, file="gaps.py")
    assert report.findings == []
    assert [(u.function, u.code) for u in report.unanalysed] == [("f", "check(x).unwrap()")]


def test_review_reports_a_new_gap_even_without_other_changes() -> None:
    base = GAPS_SRC + "def f(e: str) -> Result[str, Taken]:\n    return Ok(e)\n"
    head = (
        GAPS_SRC + "def f(e: str) -> Result[str, Taken]:\n    print(check(e))\n    return Ok(e)\n"
    )
    review = compare(analyse_source(base, file="m.py"), analyse_source(head, file="m.py"))
    assert review.changed
    assert review.risk.value == "moderate"
    assert [u.code for u in review.new_unanalysed] == ["check(e)"]
    assert "`check(e)` (new)" in review.markdown

    # The same gap, only moved down a line, is not new.
    moved = head.replace("def f(", "\n\ndef f(")
    assert not compare(
        analyse_source(head, file="m.py"), analyse_source(moved, file="m.py")
    ).changed
