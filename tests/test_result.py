import asyncio

import pytest

from errpath import (
    Err,
    Ok,
    err_type,
    ok,
    safe,
    safe_async,
    safe_async_with,
    safe_with,
    traceback_of,
)


def test_ok_unwrap_map() -> None:
    assert Ok(21).map(lambda x: x * 2) == Ok(42)
    assert Ok(1).unwrap() == 1
    assert Ok(1).unwrap_or(0) == 1


def test_err_unwrap_or_and_map() -> None:
    err = Err(ValueError("x"))
    assert err.unwrap_or(7) == 7
    assert err.map(lambda x: x) is err
    with pytest.raises(ValueError):
        err.unwrap()


def test_and_then_flatten() -> None:
    def positive(n: int):
        return Ok(n) if n > 0 else Err("no")

    assert Ok(5).and_then(positive) == Ok(5)
    assert Ok(-1).and_then(positive) == Err("no")
    assert Ok(Ok(3)).flatten() == Ok(3)
    assert Ok(Err("e")).flatten() == Err("e")


def test_ok_err_type_guards() -> None:
    good = Ok(1)
    bad = Err(ValueError("v"))
    assert ok(good)
    assert not ok(bad)
    assert err_type(bad, ValueError)
    assert not err_type(bad, TypeError)


def test_safe_decorator() -> None:
    @safe
    def parse(s: str) -> int:
        return int(s)

    assert parse("3") == Ok(3)
    assert isinstance(parse("x").error, ValueError)  # type: ignore[union-attr]


def test_safe_with() -> None:
    @safe_with(ValueError)
    def only_value(s: str) -> int:
        if not s:
            raise TypeError("empty")
        return int(s)

    assert only_value("2") == Ok(2)
    assert err_type(only_value("a"), ValueError)
    with pytest.raises(TypeError):
        only_value("")


@pytest.mark.asyncio
async def test_safe_async() -> None:
    @safe_async
    async def boom(fail: bool) -> str:
        await asyncio.sleep(0)
        if fail:
            raise RuntimeError("no")
        return "ok"

    assert await boom(False) == Ok("ok")
    assert isinstance((await boom(True)).error, RuntimeError)  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_safe_async_with_and_map_async() -> None:
    @safe_async_with(ValueError)
    async def parse(s: str) -> int:
        await asyncio.sleep(0)
        return int(s)

    assert await parse("9") == Ok(9)

    async def double(x: int) -> int:
        return x * 2

    assert await Ok(3).map_async(double) == Ok(6)


def test_traceback_of() -> None:
    @safe
    def fail() -> int:
        return 1 // 0

    result = fail()
    tb = traceback_of(result)
    assert "ZeroDivisionError" in tb
    assert traceback_of(Ok(1)) == ""


def test_pattern_match() -> None:
    match Ok(10):
        case Ok(v):
            assert v == 10
        case _:
            raise AssertionError
    match Err("e"):
        case Err(e):
            assert e == "e"
        case _:
            raise AssertionError


def test_map_err_changes_only_the_error() -> None:
    class OrderError(Exception):
        pass

    assert Err(KeyError("sku")).map_err(lambda e: OrderError(f"bad item: {e}")).error.args == (
        "bad item: 'sku'",
    )
    assert Ok(1).map_err(lambda e: OrderError(str(e))) == Ok(1)


def test_map_err_in_a_chain() -> None:
    def parse(s: str):
        return Ok(int(s)) if s.isdigit() else Err(ValueError(s))

    assert parse("4").map(lambda n: n * 2).map_err(str) == Ok(8)
    assert parse("x").map(lambda n: n * 2).map_err(str) == Err("x")


def test_unwrap_on_non_exception_error_explains_what_to_do() -> None:
    with pytest.raises(
        RuntimeError, match=r"unwrap\(\) was called on Err\('no'\), whose error isn't"
    ):
        Err("no").unwrap()


def test_results_cannot_be_changed() -> None:
    good, bad = Ok(1), Err("e")
    with pytest.raises(AttributeError, match=r"Ok can't be changed; make a new one"):
        good.value = 2  # type: ignore[misc]
    with pytest.raises(AttributeError, match="Err can't be changed"):
        bad.error = "other"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        del good.value
    assert {good: "ok"}[Ok(1)] == "ok"  # hash stays valid


def test_copy_and_pickle_still_work() -> None:
    import copy
    import pickle

    for result in (Ok([1, 2]), Err("e")):
        assert copy.copy(result) == result
        assert copy.deepcopy(result) == result
        assert pickle.loads(pickle.dumps(result)) == result
    deep = copy.deepcopy(Ok([1]))
    assert deep.value is not Ok([1]).value


def _ty_check(tmp_path, code: str) -> str:
    """Type-check ``code`` with ty (what errpath's CI uses); return its concise output."""
    import subprocess
    import sys

    snippet = tmp_path / "snippet.py"
    snippet.write_text("from typing_extensions import reveal_type\n" + code)
    command = [sys.executable, "-m", "ty", "check", "--output-format", "concise"]
    command += ["--python", sys.prefix, "--python-version", "3.11", str(snippet)]
    return subprocess.run(command, capture_output=True, text=True, cwd=tmp_path).stdout


def _ty_revealed(tmp_path, code: str) -> list[str]:
    """Each revealed type in ``code``. Fails on any ty error: a red squiggle in user code."""
    out = _ty_check(tmp_path, code)
    assert "error[" not in out, out
    return [
        line.split("Revealed type: ")[1].strip("`")
        for line in out.splitlines()
        if "Revealed type: " in line
    ]


def test_ok_narrows_to_real_types(tmp_path) -> None:
    """The README's main pattern must keep its types, or users lose autocomplete."""
    revealed = _ty_revealed(
        tmp_path,
        "from errpath import Err, Ok, Result, err_type, ok\n"
        "def divide(a: int, b: int) -> Result[float, ZeroDivisionError]:\n"
        "    return Err(ZeroDivisionError()) if b == 0 else Ok(a / b)\n"
        "foo = divide(10, 2)\n"
        "if ok(foo):\n"
        "    reveal_type(foo.value)\n"
        "else:\n"
        "    reveal_type(foo.error)\n"
        "if err_type(foo, ArithmeticError):\n"
        "    reveal_type(foo.error)\n"
        "def step(v: float) -> Result[int, KeyError]: return Ok(int(v))\n"
        "class OrderError(Exception): ...\n"
        "chained = divide(1, 2).map(lambda v: v * 2).and_then(step)"
        ".map_err(lambda e: OrderError(*e.args))\n"
        "reveal_type(chained)\n"
        # Early return of a narrower Err must type-check (Ok/Err are covariant).
        "def two(n: int) -> Result[int, ZeroDivisionError | KeyError]:\n"
        "    first = divide(n, 1)\n"
        "    if not ok(first):\n"
        "        return first\n"
        "    return Ok(1)\n",
    )
    assert revealed == [
        "float",
        "ZeroDivisionError",
        "ArithmeticError",
        "Ok[int] | Err[OrderError]",
    ]


def test_safe_with_keeps_exact_error_types(tmp_path) -> None:
    revealed = _ty_revealed(
        tmp_path,
        "from errpath import ok, safe_async_with, safe_with\n"
        "@safe_with(ValueError)\n"
        "def one(s: str) -> int: return int(s)\n"
        "@safe_with(ValueError, KeyError)\n"
        "def two(s: str) -> int: return int(s)\n"
        "@safe_with(ValueError, KeyError, OSError, TypeError)\n"
        "def four(s: str) -> int: return int(s)\n"
        "@safe_async_with(ValueError, KeyError)\n"
        "async def fetch(s: str) -> int: return int(s)\n"
        "r = two('1')\n"
        "if not ok(r):\n"
        "    reveal_type(r.error)\n"
        "reveal_type(one('1'))\n"
        "reveal_type(four('1'))\n"
        "async def main() -> None:\n"
        "    reveal_type(await fetch('1'))\n",
    )
    assert revealed == [
        "ValueError | KeyError",
        "Ok[int] | Err[ValueError]",
        "Ok[int] | Err[BaseException]",
        "Ok[int] | Err[ValueError | KeyError]",
    ]


def test_type_hints_resolve_at_runtime() -> None:
    import typing

    from errpath import err_type

    assert set(typing.get_type_hints(ok)) == {"result", "return"}
    assert set(typing.get_type_hints(err_type)) == {"result", "exc_type", "return"}


def test_deepcopy_keeps_cycles() -> None:
    import copy

    for make in (Ok, Err):
        box: list = []
        result = make(box)
        box.append(result)
        clone = copy.deepcopy(result)
        payload = clone.value if make is Ok else clone.error
        assert payload is not box
        assert payload[0] is clone


def test_unwrap_on_a_non_exception_error_is_a_type_error(tmp_path) -> None:
    """Python can't raise a str, so checkers must reject Err[str].unwrap() up front."""
    out = _ty_check(
        tmp_path,
        "from errpath import Err, Result\n"
        "class NotFound(Exception): ...\n"
        "def find(sku: str) -> Result[int, str]:\n"
        "    return Err('not found')\n"
        "bad = find('x').unwrap()\n"  # line 6 (after the reveal_type import)
        "fixed = find('x').map_err(NotFound).unwrap()\n"
        "fine = find('x').unwrap_or(0)\n",
    )
    errors = [line for line in out.splitlines() if "error[" in line]
    assert len(errors) == 1, out
    assert ":6:" in errors[0] and "Err[str]" in errors[0]
