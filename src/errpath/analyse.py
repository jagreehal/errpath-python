"""AST walker: Python Result railways → Report IR."""

from __future__ import annotations

import ast
import builtins
from collections.abc import Iterable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import TypeGuard

from errpath.ir import (
    CATCH_ANY,
    NO_PANIC,
    NO_SWALLOW,
    SCHEMA_VERSION,
    UNHANDLED_ERROR,
    Arm,
    Block,
    Branch,
    Catch,
    Confidence,
    Coverage,
    ErrorSource,
    Fail,
    Finding,
    Function,
    Jump,
    Loop,
    Node,
    Panic,
    ParseFailure,
    Recover,
    Report,
    Returns,
    ReturnsOther,
    ReturnsResult,
    Scope,
    Step,
    Succeed,
    Swallow,
    Unanalysed,
    error_members,
    escaping,
)

_TryNode = ast.Try | ast.TryStar  # try/except* has the same fields as try/except


def _ann_name(node: ast.expr | None) -> str | None:
    if node is None:
        return None
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _subscript_args(node: ast.expr) -> list[ast.expr]:
    if not isinstance(node, ast.Subscript):
        return []
    sl = node.slice
    if isinstance(sl, ast.Tuple):
        return list(sl.elts)
    return [sl]


def _error_name(node: ast.expr) -> str:
    """Error type annotation as ``A | B``: also for ``Union[A, B]`` and ``mod.A | mod.B``."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return f"{_error_name(node.left)} | {_error_name(node.right)}"
    if isinstance(node, ast.Subscript) and _ann_name(node.value) == "Union":
        return " | ".join(_error_name(arg) for arg in _subscript_args(node))
    return _ann_name(node) or ast.unparse(node)


def parse_returns(annotation: ast.expr | None) -> Returns:
    if annotation is None:
        return ReturnsOther()
    # Result[T, E] or errpath.Result[T, E]
    if isinstance(annotation, ast.Subscript):
        base = _ann_name(annotation.value)
        if base == "Result":
            args = _subscript_args(annotation)
            if len(args) >= 2:
                err = _error_name(args[1])
                return ReturnsResult(error=err)
            return ReturnsResult(error="Exception")
    name = _ann_name(annotation)
    if name == "Result":
        return ReturnsResult(error="Exception")
    return ReturnsOther()


def _call_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _call_name(node.func)
    return None


def _unawait(node: ast.expr) -> ast.expr:
    return node.value if isinstance(node, ast.Await) else node


def _attr_root(node: ast.expr) -> ast.expr:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node


def _imported_names(tree: ast.AST) -> set[str]:
    """Names bound by imports; ``mod.f()`` is only a Result call when ``mod`` is one of them."""
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.asname or a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            out.update(a.asname or a.name for a in node.names)
    return out


def _is_unwrap_call(node: ast.expr) -> TypeGuard[ast.Call]:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "unwrap"
        and not node.args
        and not node.keywords
    )


def _unwrap_receiver(node: ast.Call) -> ast.expr | None:
    if isinstance(node.func, ast.Attribute):
        return node.func.value
    return None


def _is_ok_call(node: ast.expr) -> bool:
    return isinstance(node, ast.Call) and _call_name(node) == "Ok"


def _is_err_call(node: ast.expr) -> bool:
    return isinstance(node, ast.Call) and _call_name(node) == "Err"


def _err_ctor_name(node: ast.expr) -> str:
    """Best-effort error type name from ``Err(...)`` or ``Err(Foo(...))``."""
    if not isinstance(node, ast.Call) or not node.args:
        return "Error"
    arg = node.args[0]
    name = _call_name(arg) if isinstance(arg, ast.Call) else _ann_name(arg)
    return name or "Error"


class _SignatureCollector(ast.NodeVisitor):
    """First pass: map callee name → error type from Result return.

    Functions are keyed by bare name, methods by ``.name``, so ``d.update()``
    only matches a Result-returning method, never a function called ``update``.
    """

    def __init__(self) -> None:
        self.signatures: dict[str, str] = {}
        self.bases: dict[str, list[str]] = {}
        self._in_class = False

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.bases[node.name] = [n for n in map(_ann_name, node.bases) if n]
        prev = self._in_class
        self._in_class = True
        self.generic_visit(node)
        self._in_class = prev

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._record(node)
        self._visit_body(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._record(node)
        self._visit_body(node)

    def _visit_body(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        prev = self._in_class
        self._in_class = False  # functions nested in a method are plain functions
        self.generic_visit(node)
        self._in_class = prev

    def _record(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        returns = parse_returns(node.returns)
        # @safe_with(A, B) makes any function return Result[..., A | B]
        error = returns.error if isinstance(returns, ReturnsResult) else _safe_error(node)
        if error is not None:
            key = f".{node.name}" if self._in_class else node.name
            self.signatures[key] = error


def _collect(tree: ast.AST) -> _SignatureCollector:
    collector = _SignatureCollector()
    collector.visit(tree)
    return collector


_CATCH_ALL = {"BaseException"}  # `except Exception` misses KeyboardInterrupt, SystemExit, ...


def _is_subclass(error: str, target: str, bases: dict[str, list[str]]) -> bool:
    """``error`` is ``target`` or inherits from it, via user classes or builtin exceptions."""
    target_cls = getattr(builtins, target, None)
    todo, seen = [error], set()
    while todo:
        name = todo.pop()
        if name == target:
            return True
        if name in seen:
            continue
        seen.add(name)
        cls = getattr(builtins, name, None)
        if isinstance(cls, type) and isinstance(target_cls, type) and issubclass(cls, target_cls):
            return True
        todo.extend(bases.get(name, []))
    return False


def _outside_exception(error: str, bases: dict[str, list[str]]) -> bool:
    """Known to derive from BaseException but not Exception (KeyboardInterrupt, SystemExit, ...)."""
    todo, seen = [error], set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        cls = getattr(builtins, name, None)
        if isinstance(cls, type) and issubclass(cls, BaseException):
            if not issubclass(cls, Exception):
                return True
            continue
        todo.extend(bases.get(name, []))
    return False


# Base classes that make a class data, not an exception.
_DATA_BASES = {"BaseModel", "Enum", "StrEnum", "IntEnum", "TypedDict", "NamedTuple", "Protocol"}


def _is_exception(name: str, bases: dict[str, list[str]]) -> bool | None:
    """Whether ``name`` is an exception class: True, False, or None when it can't tell.

    False means sure: a builtin like ``str``, a class here with no base, or one built on
    BaseModel/Enum/TypedDict. An imported class with an unknown hierarchy gives None.
    """
    cls = getattr(builtins, name, None)
    if isinstance(cls, type):
        return issubclass(cls, BaseException)
    if name in _DATA_BASES:
        return False
    if name not in bases:
        return None
    parents = [_is_exception(base, bases) for base in bases[name] if base != name]
    if any(p is True for p in parents):
        return True
    if all(p is False for p in parents):  # also true for a class with no bases
        return False
    return None


def _raised_by_unwrap(error: str | None, bases: dict[str, list[str]]) -> str | None:
    """What ``.unwrap()`` raises for ``error``: itself, or RuntimeError for non-exceptions."""
    members = error_members(error)
    if not members:
        return error
    raised = ["RuntimeError" if _is_exception(m, bases) is False else m for m in members]
    return " | ".join(dict.fromkeys(raised))  # dedupe, keep order


def _handler_catches(names: list[str], error: str, bases: dict[str, list[str]]) -> bool:
    """``except <names>`` catches ``error``.

    A type whose hierarchy is unknown (say, imported from a library) is assumed
    to be an ``Exception``, as Result errors almost always are.
    """
    if "Exception" in names and not _outside_exception(error, bases):
        return True
    return any(_is_subclass(error, n, bases) for n in names)


def _handler_label(handler: ast.ExceptHandler) -> str:
    return f"except {ast.unparse(handler.type)}" if handler.type is not None else "except"


def _handler_types(handler: ast.ExceptHandler) -> tuple[list[str], bool]:
    """(type names in ``except <types>``, whether it catches everything)."""
    if handler.type is None:
        return [], True
    elts = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    names = [n for n in map(_ann_name, elts) if n]
    return names, bool(set(names) & _CATCH_ALL)


def _callee_error(call: ast.Call, signatures: dict[str, str], modules: set[str]) -> str | None:
    """Error type when ``call`` is a known Result-returning callee, else None."""
    func = call.func
    if isinstance(func, ast.Name):
        return signatures.get(func.id)
    if isinstance(func, ast.Attribute):
        if f".{func.attr}" in signatures:
            return signatures[f".{func.attr}"]
        root = _attr_root(func.value)
        if isinstance(root, ast.Name) and root.id in modules:
            return signatures.get(func.attr)
    return None


def _own_nodes(fn: _Scope) -> Iterator[ast.AST]:
    """Every node in ``fn``'s body, not descending into nested functions, classes or lambdas,
    except for what they evaluate here when defined: decorators, defaults, bases."""
    todo: list[ast.AST] = list(fn.body)
    while todo:
        node = todo.pop()
        yield node
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            todo.extend(_header_exprs(node))
        elif isinstance(node, ast.Lambda):
            todo.extend(d for d in [*node.args.defaults, *node.args.kw_defaults] if d)
        else:
            todo.extend(ast.iter_child_nodes(node))


def _combine(parts: Iterable[tuple[list[str], bool]]) -> tuple[list[str], bool]:
    names: list[str] = []
    any_err = False
    for n, a in parts:
        names += n
        any_err |= a
    return names, any_err


def _err_arg(pattern: ast.MatchClass) -> tuple[bool, ast.pattern | None]:
    """(whether an ``Err(...)`` pattern can match every Err, the pattern on its error).

    ``Err`` has one field, ``error``: any other keyword, or a second argument, can't match an
    ordinary Err.
    """
    kwds = dict(zip(pattern.kwd_attrs, pattern.kwd_patterns, strict=True))
    inner = [*pattern.patterns, *kwds.values()]
    if set(kwds) - {"error"} or len(inner) > 1 or (pattern.patterns and kwds):
        return False, None
    return True, inner[0] if inner else None


def _err_aliases(tree: ast.AST) -> set[str]:
    """Names ``Err`` goes by in a module: ``Err``, and ``E`` after ``from errpath import Err as E``."""
    return {"Err"} | {
        a.asname
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "errpath"
        for a in node.names
        if a.name == "Err" and a.asname
    }


def _case_errors(pattern: ast.pattern, errs: set[str]) -> tuple[list[str], bool]:
    """(error classes a top-level ``case`` pattern names, whether it takes any error)."""
    if isinstance(pattern, ast.MatchOr):
        return _combine(_case_errors(p, errs) for p in pattern.patterns)
    if isinstance(pattern, ast.MatchAs):  # `case _`, `case r`, `case Err(...) as r`
        return ([], True) if pattern.pattern is None else _case_errors(pattern.pattern, errs)
    if isinstance(pattern, ast.MatchClass) and _ann_name(pattern.cls) in errs:
        whole, inner = _err_arg(pattern)
        if not whole:
            return [], False
        return _inner_errors(inner) if inner else ([], True)
    return [], False  # `case Ok(...)`


def _inner_errors(pattern: ast.pattern) -> tuple[list[str], bool]:
    """The same, for the pattern inside ``Err(...)``."""
    if isinstance(pattern, ast.MatchOr):
        return _combine(map(_inner_errors, pattern.patterns))
    if isinstance(pattern, ast.MatchAs):  # `Err(e)`, `Err(_)`, `Err(X() as e)`
        return ([], True) if pattern.pattern is None else _inner_errors(pattern.pattern)
    # Only a bare `X()` handles every X: `X(args=('a',))` constrains it, and even `X(code=_)` or
    # `X(_)` fails on an X without that attribute or __match_args__.
    if (
        isinstance(pattern, ast.MatchClass)
        and (cls := _ann_name(pattern.cls))
        and not pattern.patterns
        and not pattern.kwd_patterns
    ):
        return [cls], False
    return [], False  # a literal, value or constrained pattern handles only some errors


def _names_error(pattern: ast.pattern, errs: set[str]) -> bool:
    """An ``Err(...)`` in the pattern mentions an error class, so its ``match`` enumerates errors."""
    return any(
        isinstance(q, ast.MatchClass) and _ann_name(q.cls) not in {"Ok", *errs}
        for p in ast.walk(pattern)
        if isinstance(p, ast.MatchClass) and _ann_name(p.cls) in errs
        for sub in [*p.patterns, *p.kwd_patterns]
        for q in ast.walk(sub)
    )


_Scope = ast.FunctionDef | ast.AsyncFunctionDef | ast.Module | ast.ClassDef


def _params(fn: _Scope) -> set[str]:
    if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
        return set()
    a = fn.args
    every = [*a.posonlyargs, *a.args, *a.kwonlyargs, *filter(None, [a.vararg, a.kwarg])]
    return {arg.arg for arg in every}


def _binds(scope: _Scope, name: str) -> bool:
    """``scope`` binds ``name`` somewhere, so a nested function's ``name`` is this scope's."""
    if name in _params(scope):
        return True
    for node in _own_nodes(scope):
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            hit = any(name in _bound_names(t) for t in targets)
        elif isinstance(node, ast.For | ast.AsyncFor):
            hit = name in _bound_names(node.target)
        elif isinstance(node, ast.withitem):
            hit = node.optional_vars is not None and name in _bound_names(node.optional_vars)
        elif isinstance(node, ast.ExceptHandler):
            hit = node.name == name
        elif isinstance(node, ast.match_case):
            hit = name in _pattern_names(node.pattern)
        elif isinstance(node, ast.NamedExpr):
            hit = node.target.id == name
        else:
            hit = isinstance(node, ast.stmt) and name in _simple_binds(node)
        if hit:
            return True
    return False


def _defining_stmt(scope: _Scope, inner: _Scope) -> ast.stmt | None:
    """The ``def``/``class`` statement in ``scope`` that creates ``inner`` (or holds it)."""
    for node in _own_nodes(scope):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) and any(
            n is inner for n in ast.walk(node)
        ):
            return node
    return None


def _closure_values(scope: _Scope, inner: _Scope, name: str) -> list[ast.expr]:
    """Values of ``name`` in ``scope`` a closure created there may see when it runs: what
    reaches its ``def``, and what is assigned after it, since the closure may run later."""
    stmt = _defining_stmt(scope, inner)
    if stmt is None:
        return []
    values, _ = _reaching_values(scope, stmt, name, after_header=True)
    end = stmt.end_lineno or stmt.lineno
    for node in _own_nodes(scope):
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if node.lineno > end and any(isinstance(t, ast.Name) and t.id == name for t in targets):
                values.append(node.value)
        elif isinstance(node, ast.NamedExpr) and node.target.id == name and node.lineno > end:
            values.append(node.value)
    return values


def _match_subject_calls(stmt: ast.Match, fn: _Scope, enclosing: list[_Scope]) -> list[ast.Call]:
    """The calls whose Result a ``match`` may inspect: ``match f(x)``, or each
    ``r = f(x)`` that can reach ``match r``, here or, for a variable this function reads
    from an enclosing function or the module, there."""
    subject = _unawait(stmt.subject)
    if isinstance(subject, ast.NamedExpr):  # `match (r := f(x))`
        subject = _unawait(subject.value)
    if isinstance(subject, ast.Call):
        return [subject]
    if not isinstance(subject, ast.Name):
        return []
    values, unbound = _reaching_values(fn, stmt, subject.id)
    declared = any(
        isinstance(n, ast.Global | ast.Nonlocal) and subject.id in n.names for n in _own_nodes(fn)
    )
    local = (bool(values) or subject.id in _params(fn)) and not declared
    if unbound and not local:  # a free variable: the innermost enclosing scope that binds it
        inner = fn
        for scope in reversed(enclosing):
            if _binds(scope, subject.id):
                values += _closure_values(scope, inner, subject.id)
                break
            inner = scope
    calls = [v for v in map(_unawait, values) if isinstance(v, ast.Call)]
    return sorted(calls, key=lambda c: (c.lineno, c.col_offset))


def _suppresses(expr: ast.expr) -> bool:
    """``suppress(...)`` / ``contextlib.suppress(...)``: a with-block that can swallow a raise."""
    if not isinstance(expr, ast.Call):
        return False
    f = expr.func
    return (isinstance(f, ast.Name) and f.id == "suppress") or (
        isinstance(f, ast.Attribute) and f.attr == "suppress"
    )


def _suppressed(items: list[ast.withitem]) -> list[str] | None:
    """Exception names the ``suppress(...)`` items swallow; None when one isn't a plain name."""
    names: list[str] = []
    for item in items:
        expr = item.context_expr
        if isinstance(expr, ast.Call) and _suppresses(expr):
            for a in expr.args:
                if not isinstance(a, ast.Name):
                    return None
                names.append(a.id)
    return names


def _may_raise_into(s: ast.stmt, caught: list[str] | None) -> bool:
    """Whether ``s`` can raise an exception that a handler catching ``caught`` takes
    (None: catches anything). Bare jumps and ``return x`` can't raise; a ``raise`` of a builtin
    exception reaches only a handler for it or a base of it."""
    if isinstance(s, ast.Pass | ast.Break | ast.Continue | ast.Global | ast.Nonlocal):
        return False
    if isinstance(s, ast.Return):
        return not (s.value is None or isinstance(s.value, ast.Constant | ast.Name))
    if isinstance(s, ast.Raise) and caught is not None and s.exc is not None:
        exc = s.exc.func if isinstance(s.exc, ast.Call) else s.exc
        raised = getattr(builtins, exc.id, None) if isinstance(exc, ast.Name) else None
        bases = [b for c in caught if isinstance(b := getattr(builtins, c, None), type)]
        if isinstance(raised, type) and len(bases) == len(caught):
            return issubclass(raised, tuple(bases))
    return True


def _bound_names(target: ast.expr) -> list[str]:
    """Names an assignment target rebinds: ``r``, ``r, x``, ``*r``; not ``d[r]`` or ``r.x``."""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, ast.Tuple | ast.List):
        return [n for elt in target.elts for n in _bound_names(elt)]
    if isinstance(target, ast.Starred):
        return _bound_names(target.value)
    return []


# Builtins that run a generator argument (to the end, or until any/all decide) before returning.
# Any other callee, like ``iter()``, may keep the generator for later.
_CONSUMERS = {
    "any",
    "all",
    "list",
    "tuple",
    "set",
    "frozenset",
    "dict",
    "sum",
    "min",
    "max",
    "sorted",
}


def _walruses(node: ast.AST, maybe: bool = False) -> Iterator[tuple[ast.NamedExpr, bool]]:
    """Each ``:=`` evaluated with ``node``, in evaluation order, and whether it may not run.

    A lambda's body runs later, if ever, so its walruses are skipped; its defaults run now.
    """
    if isinstance(node, ast.Lambda):
        for d in [*node.args.defaults, *node.args.kw_defaults]:
            if d is not None:
                yield from _walruses(d, maybe)
        return
    if isinstance(node, ast.AugAssign):  # `d[k] += v`: the target's parts run first
        yield from _walruses(node.target, maybe)
        yield from _walruses(node.value, maybe)
        return
    if isinstance(node, ast.Assign | ast.AnnAssign):  # the value runs first
        if node.value is not None:
            yield from _walruses(node.value, maybe)
        for t in node.targets if isinstance(node, ast.Assign) else [node.target]:
            yield from _walruses(t, maybe)
        return
    if isinstance(node, ast.Dict):  # k1, v1, k2, v2
        for k, v in zip(node.keys, node.values, strict=True):
            if k is not None:
                yield from _walruses(k, maybe)
            yield from _walruses(v, maybe)
        return
    if isinstance(node, ast.NamedExpr):
        yield from _walruses(node.value, maybe)
        yield node, maybe
        return
    if isinstance(node, ast.BoolOp):  # only the first operand surely runs
        yield from _walruses(node.values[0], maybe)
        for v in node.values[1:]:
            yield from _walruses(v, True)
        return
    if isinstance(node, ast.IfExp):
        yield from _walruses(node.test, maybe)
        yield from _walruses(node.body, True)
        yield from _walruses(node.orelse, True)
        return
    if isinstance(node, ast.Call):  # `any(... for ...)`: a known consumer runs it now
        yield from _walruses(node.func, maybe)
        f = node.func
        consumes = (isinstance(f, ast.Name) and f.id in _CONSUMERS) or (
            isinstance(f, ast.Attribute) and f.attr == "join"
        )
        for a in [*node.args, *(k.value for k in node.keywords)]:
            yield from _iterated(a, maybe) if consumes else _walruses(a, maybe)
        return
    # iterating runs a generator now: `for x in g`, `*g`, `yield from g`, `[y for y in g]`
    if isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
        yield from _iterated(node.iter, maybe)
        yield from _walruses(node.target, maybe)
        for cond in node.ifs if isinstance(node, ast.comprehension) else []:
            yield from _walruses(cond, maybe)
        return
    if isinstance(node, ast.Starred | ast.YieldFrom):
        yield from _iterated(node.value, maybe)
        return
    if isinstance(node, ast.GeneratorExp):  # not consumed yet: only its first iterable runs now
        yield from _walruses(node.generators[0].iter, maybe)
        return
    if isinstance(node, ast.ListComp | ast.SetComp | ast.DictComp):  # may run zero times
        for child in ast.iter_child_nodes(node):
            yield from _walruses(child, True)
        return
    if isinstance(node, ast.Assert):  # python -O skips the whole statement
        yield from _walruses(node.test, True)
        if node.msg:
            yield from _walruses(node.msg, True)
        return
    if isinstance(node, ast.Compare):  # `a < b < c` stops at the first false comparison
        yield from _walruses(node.left, maybe)
        yield from _walruses(node.comparators[0], maybe)
        for c in node.comparators[1:]:
            yield from _walruses(c, True)
        return
    for child in ast.iter_child_nodes(node):
        yield from _walruses(child, maybe)


def _iterated(node: ast.expr, maybe: bool) -> Iterator[tuple[ast.NamedExpr, bool]]:
    """Walruses run when ``node`` is iterated to the end: a generator's body, zero or more times."""
    if isinstance(node, ast.GeneratorExp):
        for child in ast.iter_child_nodes(node):
            yield from _walruses(child, True)
    else:
        yield from _walruses(node, maybe)


def _header_exprs(s: ast.stmt) -> list[ast.AST]:
    """What a statement evaluates before (or instead of) its body: a simple statement whole."""
    if isinstance(s, ast.If | ast.While):
        return [s.test]
    if isinstance(s, ast.For | ast.AsyncFor):  # _walruses reads only its iter and target
        return [s]
    if isinstance(s, ast.Match):
        return [s.subject]
    if isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef):  # run at `def` time, body later
        return [*s.decorator_list, *s.args.defaults, *filter(None, s.args.kw_defaults)]
    if isinstance(s, ast.ClassDef):  # the class body is its own scope
        return [*s.decorator_list, *s.bases, *s.keywords]
    if isinstance(s, ast.Try | ast.TryStar | ast.With | ast.AsyncWith):
        return []  # `with` items are bound one at a time in run()
    return [s]


def _simple_binds(s: ast.stmt) -> list[str]:
    """Names a statement rebinds to a value errpath can't follow."""
    if isinstance(s, ast.Delete):
        return [n for t in s.targets for n in _bound_names(t)]
    if isinstance(s, ast.AugAssign):
        return _bound_names(s.target)
    if isinstance(s, ast.Import | ast.ImportFrom):
        return [a.asname or a.name.split(".")[0] for a in s.names]
    if isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return [s.name]
    return []


def _pattern_names(pattern: ast.pattern) -> list[str]:
    """Names a ``case`` pattern captures: ``x``, ``... as x``, ``*x``, ``**x``."""
    out: list[str] = []
    for p in ast.walk(pattern):
        if isinstance(p, ast.MatchAs | ast.MatchStar) and p.name:
            out.append(p.name)
        elif isinstance(p, ast.MatchMapping) and p.rest:
            out.append(p.rest)
    return out


def _catches_everything(pattern: ast.pattern) -> bool:
    """``case _``, ``case x``, or an or-pattern holding one: matches any subject."""
    if isinstance(pattern, ast.MatchAs):
        return pattern.pattern is None or _catches_everything(pattern.pattern)
    return isinstance(pattern, ast.MatchOr) and any(map(_catches_everything, pattern.patterns))


def _reaching_values(
    fn: _Scope, target: ast.stmt, name: str, *, after_header: bool = False
) -> tuple[list[ast.expr], bool]:
    """Values assigned to ``name`` that can still be its value when ``target`` runs, and
    whether it can be unassigned there (so, in a nested function, read from outside).

    A small reaching-definitions pass over the statements: a later assignment replaces an
    earlier one, branches and loops merge, and return/raise/break/continue end a path. Any
    statement in a try may raise, so its handlers and finally start from every state seen
    inside it, and finally also runs for paths that return, raise, break or continue.
    Every other rebinding (walrus, ``for r in``, ``with ... as r``, ``except ... as r``, a
    ``case`` capture, ``del``, ``+=``, import, def, class) replaces the value with an unknown one,
    unless it's a walrus, whose value is known.
    """
    values: dict[int, ast.expr | None] = {}  # id(assignment) -> value; None: not a plain call
    found: set[int] = set()
    # Enclosing loops and try/finally blocks, innermost last, each collecting the states that
    # leave it by each kind of jump. An exception leaving a try is tracked in `tries` instead.
    control: list[tuple[str, dict[str, set[int]]]] = []
    tries: list[
        set[int]
    ] = []  # states seen inside each enclosing try, where an exception may leave

    catches: dict[int, list[str] | None] = {}  # id(tries entry) -> what it catches; absent: all

    def record(s: ast.stmt, state: set[int]) -> None:
        """``s`` may raise here: every enclosing try that can catch it sees ``state``."""
        for seen in tries:
            if _may_raise_into(s, catches.get(id(seen))):
                seen.update(state)

    def leave(kind: str, state: set[int]) -> None:
        """Send a break/continue/return/raise to the nearest frame that handles it."""
        for frame, exits in reversed(control):
            if frame == "finally" or kind in exits:
                exits[kind] |= state
                return
        # a return or raise outside every finally just ends the path

    def bind(node: ast.AST, value: ast.expr | None) -> set[int]:
        values[id(node)] = value
        return {id(node)}

    def walrus(exprs: list[ast.AST], state: set[int]) -> set[int]:
        """Apply ``(r := f())`` bindings in ``exprs``, in evaluation order. One that may not run
        (after ``and``/``or``, in a branch of ``x if c else y``, in a comprehension) adds its
        value to the old ones instead of replacing them."""
        for e in exprs:
            for n, maybe in _walruses(e):  # yielded in evaluation order
                if n.target.id == name:
                    state = (state | bind(n, n.value)) if maybe else bind(n, n.value)
        return state

    def run(stmts: list[ast.stmt], state: set[int]) -> set[int]:
        for s in stmts:
            if not state:
                return state  # this path already ended
            if s is target and not after_header:
                found.update(state)
            record(s, state)
            state = walrus(_header_exprs(s), state)
            if (
                s is target and after_header
            ):  # a def's decorators and defaults ran: the closure exists
                found.update(state)
            record(s, state)  # the statement can still raise after its walrus ran
            if isinstance(s, ast.Assign | ast.AnnAssign) and s.value is not None:
                targets = s.targets if isinstance(s, ast.Assign) else [s.target]
                if any(name in _bound_names(t) for t in targets):  # `r = s = f()`, `r, x = ...`
                    direct = any(isinstance(t, ast.Name) and t.id == name for t in targets)
                    state = bind(s, s.value if direct else None)
            elif name in _simple_binds(s):  # del r, r += 1, import r, def r, class r
                state = bind(s, None)
            elif isinstance(s, ast.If):
                state = run(s.body, state) | run(s.orelse, state)
            elif isinstance(s, ast.For | ast.AsyncFor | ast.While):
                exits: dict[str, set[int]] = {"break": set(), "continue": set()}
                control.append(("loop", exits))
                if isinstance(s, ast.While):
                    entry = lambda st: walrus([s.test], st)  # noqa: E731, B023
                else:  # each iteration rebinds the loop variable first
                    rebinds = name in _bound_names(s.target)
                    entry = (lambda _: bind(s, None)) if rebinds else (lambda st: st)  # noqa: B023
                start = state if isinstance(s, ast.While) else entry(state)  # test ran above
                first = run(s.body, start) | exits["continue"]
                # the back edge; skipped when it brings nothing new, which keeps nested loops linear
                again_in = entry(state | first)
                again = run(s.body, again_in) | exits["continue"] if again_in - start else set()
                forever = (
                    isinstance(s, ast.While)
                    and isinstance(s.test, ast.Constant)
                    and bool(s.test.value)
                )
                if forever:  # `while True` leaves only by break
                    done = set()
                elif isinstance(s, ast.While):
                    done = entry(state | first | again)
                else:
                    done = state | first | again
                control.pop()
                state = run(s.orelse, done) | exits["break"]
            elif isinstance(s, ast.Try | ast.TryStar):
                jumps: dict[str, set[int]] = {
                    k: set() for k in ("break", "continue", "return", "raise")
                }
                if s.finalbody:
                    control.append(("finally", jumps))
                in_body: set[int] = set()
                tries.append(in_body)
                body = run(s.body, state)
                tries.pop()
                in_rest: set[int] = set()  # orelse and handlers can raise too
                tries.append(in_rest)
                out = run(s.orelse, body)
                for handler in s.handlers:
                    # `except E as r` rebinds r, and Python deletes it after the handler
                    start = bind(handler, None) if handler.name == name else in_body
                    out |= run(handler.body, start)
                tries.pop()
                if s.finalbody:
                    control.pop()
                    # finally runs on every way out; what survives it continues that way out
                    raised = run(s.finalbody, in_body | in_rest | jumps.pop("raise"))
                    for seen in tries:
                        seen.update(raised)
                    leave("raise", raised)
                    for kind, states in jumps.items():
                        if states:
                            leave(kind, run(s.finalbody, states))
                    state = run(s.finalbody, out)
                else:
                    state = out
            elif isinstance(s, ast.With | ast.AsyncWith):
                for item in s.items:  # ctx1, as1, ctx2, as2, ...
                    state = walrus([item.context_expr], state)
                    for seen in tries:
                        seen.update(state)
                    if item.optional_vars and name in _bound_names(item.optional_vars):
                        state = bind(item, None)
                # contextlib.suppress swallows the exceptions it names; other context managers pass them on
                if any(_suppresses(item.context_expr) for item in s.items):
                    in_with: set[int] = set()
                    catches[id(in_with)] = _suppressed(s.items)
                    tries.append(in_with)
                    state = run(s.body, state)
                    tries.pop()
                    state |= in_with  # the body raised what it suppresses, then carried on
                else:
                    state = run(s.body, state)
            elif isinstance(s, ast.Match):
                out: set[int] = set()
                falls = set(state)  # reaching the next case: no earlier case took the subject
                for case in s.cases:
                    captures = name in _pattern_names(case.pattern)
                    entry = bind(case, None) if captures else falls
                    if case.guard is not None:  # a guard runs, and binds, before the body
                        entry = walrus([case.guard], entry)
                    out |= run(case.body, entry)
                    if case.guard is None and _catches_everything(case.pattern):
                        falls = set()
                        break
                    if case.guard is not None:  # the guard ran and failed, or never ran
                        always = _catches_everything(case.pattern)
                        falls = entry if always else falls | entry
                state = out | falls
            elif isinstance(s, ast.Raise):
                return set()  # its state reached `tries` above
            elif isinstance(s, ast.Return | ast.Break | ast.Continue):
                leave(type(s).__name__.lower(), state)
                return set()
        return state

    run(fn.body, {-1})
    return [v for k in sorted(found) if (v := values.get(k)) is not None], -1 in found


class _BodyWalker:
    def __init__(
        self,
        *,
        file: str,
        function_id: str,
        enclosing_error: str | None,
        signatures: dict[str, str],
        bases: dict[str, list[str]],
        modules: set[str],
        in_safe: bool,
        findings: list[Finding],
    ) -> None:
        self.file = file
        self.function_id = function_id
        self.enclosing_error = enclosing_error
        self.signatures = signatures
        self.bases = bases
        self.tries = 0
        self.modules = modules
        self.in_safe = in_safe
        self.findings = findings
        self.seen: set[int] = set()  # ids of the Result calls the walker modelled

    def _callee_error(self, call: ast.Call) -> str | None:
        return _callee_error(call, self.signatures, self.modules)

    def walk_stmts(self, stmts: list[ast.stmt]) -> list[Node]:
        nodes: list[Node] = []
        for stmt in stmts:
            nodes.extend(self.walk_stmt(stmt))
        return nodes

    def walk_stmt(self, stmt: ast.stmt) -> list[Node]:
        if isinstance(stmt, ast.Return):
            return self._return(stmt)
        if isinstance(stmt, ast.Assign):
            return self._assign(stmt)
        if isinstance(stmt, ast.AnnAssign):
            return self._ann_assign(stmt)
        if isinstance(stmt, ast.Expr):
            return self._expr_stmt(stmt)
        if isinstance(stmt, (ast.If,)):
            return [self._if(stmt)]
        if isinstance(stmt, ast.Match):
            return [self._match(stmt)]
        if isinstance(stmt, (ast.For, ast.AsyncFor)):
            return [self._for(stmt)]
        if isinstance(stmt, ast.While):
            return [self._while(stmt)]
        if isinstance(stmt, (ast.Break, ast.Continue)):
            name = "break" if isinstance(stmt, ast.Break) else "continue"
            return [Jump(name=name, line=stmt.lineno)]
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            return self.walk_stmts(stmt.body)
        if isinstance(stmt, _TryNode):
            return self._try(stmt)
        if isinstance(stmt, ast.Raise):
            return [self._raise(stmt)]
        return []

    def _raise(self, stmt: ast.Raise) -> Panic:
        """``raise X(...)`` exits with X; ``@safe`` or a matching ``except`` may catch it."""
        exc = stmt.exc
        error: str | None = None
        if isinstance(exc, ast.Call):
            error = _call_name(exc)
        elif exc is not None:
            name = _ann_name(exc)
            error = name if name and name[0].isupper() else None  # `raise e`: type unknown
        return Panic(
            name=f"raise {error}" if error else "raise",
            terminal=True,
            line=stmt.lineno,
            error=error,
        )

    def _return(self, stmt: ast.Return) -> list[Node]:
        if stmt.value is None:
            return [Succeed()]
        return self._returned(stmt.value, stmt.lineno)

    def _returned(self, value: ast.expr, line: int) -> list[Node]:
        value = _unawait(value)
        if isinstance(value, ast.IfExp):  # return Ok(x) if cond else Err(e)
            return [
                Branch(
                    label=f"if {ast.unparse(value.test)}",
                    arms=[
                        Arm(label="yes", body=self._returned(value.body, line)),
                        Arm(label="no", body=self._returned(value.orelse, line)),
                    ],
                )
            ]
        if _is_err_call(value):
            return [Fail(error=_err_ctor_name(value), line=line)]
        # unwrap is itself a Call, so it must be checked before the generic Call case
        if _is_unwrap_call(value):
            return [*self._unwrap_nodes(value, line), Succeed()]
        if isinstance(value, ast.Call) and self._callee_error(value) is not None:
            return [self._step_from_call(value, line), Succeed()]
        return [Succeed()]

    def _assign(self, stmt: ast.Assign) -> list[Node]:
        return self._binding(stmt.value, stmt.targets, stmt.lineno)

    def _ann_assign(self, stmt: ast.AnnAssign) -> list[Node]:
        if stmt.value is None:
            return []
        return self._binding(stmt.value, [stmt.target], stmt.lineno)

    def _binding(self, value: ast.expr, targets: list[ast.expr], line: int) -> list[Node]:
        value = _unawait(value)
        # `_ = fallible()` swallow
        if (
            len(targets) == 1
            and isinstance(targets[0], ast.Name)
            and targets[0].id == "_"
            and isinstance(value, ast.Call)
            and self._callee_error(value) is not None
        ):
            self.seen.add(id(value))
            name = _call_name(value) or "call"
            node = Swallow(
                name=name,
                how="discard",
                confidence=Confidence.LIKELY,
                line=line,
            )
            self._finding(
                NO_SWALLOW,
                line,
                f"`_ =` drops the error from `{name}`",
            )
            return [node]

        if _is_unwrap_call(value):
            return self._unwrap_nodes(value, line)

        # x = f() where f returns Result: a step when f is a known Result callee
        if isinstance(value, ast.Call):
            if self._callee_error(value) is not None:
                return [self._step_from_call(value, line)]
            # chained .and_then(...)
            if isinstance(value.func, ast.Attribute) and value.func.attr in {
                "and_then",
                "map",
                "map_err",
            }:
                return self._chain(value, line)

        return []

    def _expr_stmt(self, stmt: ast.Expr) -> list[Node]:
        value = _unawait(stmt.value)
        if _is_unwrap_call(value):
            return self._unwrap_nodes(value, stmt.lineno)
        if isinstance(value, ast.Call):
            name = _call_name(value)
            if name and self._callee_error(value) is not None:
                self.seen.add(id(value))
                node = Swallow(
                    name=name,
                    how="unused",
                    confidence=Confidence.POSSIBLE,
                    line=stmt.lineno,
                )
                self._finding(
                    NO_SWALLOW,
                    stmt.lineno,
                    f"unused Result from `{name}`",
                    confidence=Confidence.POSSIBLE,
                )
                return [node]
        return []

    def _unwrap_nodes(self, call: ast.Call, line: int) -> list[Node]:
        self.seen.add(id(call))
        recv = _unwrap_receiver(call)
        if recv is not None:
            recv = _unawait(recv)  # (await f()).unwrap()
        name = "unwrap"
        step_call: ast.Call | None = None
        if recv is not None:
            if isinstance(recv, ast.Call):
                step_call = recv
                name = _call_name(recv) or "call"
            elif isinstance(recv, ast.Name):
                name = recv.id

        if not self.in_safe:
            error = self._callee_error(step_call) if step_call is not None else None
            error = _raised_by_unwrap(error, self.bases)
            panic = Panic(name=f"{name}.unwrap", terminal=False, line=line, error=error)
            self._finding(
                NO_PANIC,
                line,
                f"`{name}.unwrap` can raise",
            )
            nodes: list[Node] = []
            if step_call is not None:
                nodes.append(self._raising_step(step_call, line))
            nodes.append(panic)
            return nodes

        if step_call is not None:
            return [self._raising_step(step_call, line)]
        return [
            Step(
                name=name,
                error=_raised_by_unwrap(self.enclosing_error, self.bases),
                source=ErrorSource.ENCLOSING if self.enclosing_error else ErrorSource.UNKNOWN,
                line=line,
                raises=True,
            )
        ]

    def _raising_step(self, call: ast.Call, line: int) -> Step:
        """A step whose error is raised by ``.unwrap()``; a str or model error raises RuntimeError."""
        step = self._step_from_call(call, line)
        return replace(step, raises=True, error=_raised_by_unwrap(step.error, self.bases))

    def _step_from_call(self, call: ast.Call, line: int) -> Step:
        self.seen.add(id(call))
        name = _call_name(call) or "call"
        error = self._callee_error(call)
        source = ErrorSource.UNKNOWN
        if error is not None:
            source = ErrorSource.CALLEE
        elif self.enclosing_error:
            error = self.enclosing_error
            source = ErrorSource.ENCLOSING
        return Step(name=name, error=error, source=source, line=line)

    def _chain(self, call: ast.Call, line: int) -> list[Node]:
        nodes: list[Node] = []
        cur: ast.expr = call
        parts: list[ast.Call] = []
        while isinstance(cur, ast.Call) and isinstance(cur.func, ast.Attribute):
            parts.append(cur)
            cur = _unawait(cur.func.value)
        if isinstance(cur, ast.Call):
            nodes.append(self._step_from_call(cur, line))
        for part in reversed(parts):
            assert isinstance(part.func, ast.Attribute)
            attr = part.func.attr
            if attr == "and_then" and part.args:
                arg = part.args[0]
                name = _call_name(arg) or "and_then"
                err = self.signatures.get(name)
                source = (
                    ErrorSource.CALLEE
                    if err
                    else (ErrorSource.ENCLOSING if self.enclosing_error else ErrorSource.UNKNOWN)
                )
                nodes.append(
                    Step(
                        name=name,
                        error=err or self.enclosing_error,
                        source=source,
                        line=line,
                    )
                )
            elif attr in {"map_err", "map"}:
                nodes.append(
                    Step(
                        name=attr,
                        error=self.enclosing_error,
                        source=ErrorSource.ENCLOSING
                        if self.enclosing_error
                        else ErrorSource.UNKNOWN,
                        conversions=[ast.unparse(part.args[0])] if part.args else [],
                        line=line,
                    )
                )
        return nodes

    def _if(self, stmt: ast.If) -> Branch:
        test = ast.unparse(stmt.test)
        then_arm = Arm(label="yes", body=self.walk_stmts(stmt.body))
        else_body = stmt.orelse
        # elif chain
        if len(else_body) == 1 and isinstance(else_body[0], ast.If):
            else_arm = Arm(label="no", body=[self._if(else_body[0])])
        else:
            else_arm = Arm(label="no", body=self.walk_stmts(else_body))
        return Branch(label=f"if {test}", arms=[then_arm, else_arm])

    def _match(self, stmt: ast.Match) -> Branch:
        arms: list[Arm] = []
        for case in stmt.cases:
            label = ast.unparse(case.pattern)
            arms.append(Arm(label=label, body=self.walk_stmts(case.body)))
        return Branch(label=f"match {ast.unparse(stmt.subject)}", arms=arms)

    def _for(self, stmt: ast.For | ast.AsyncFor) -> Loop:
        target = ast.unparse(stmt.target)
        iter_ = ast.unparse(stmt.iter)
        return Loop(
            label=f"for {target} in {iter_}",
            can_skip=True,
            body=self.walk_stmts(stmt.body),
        )

    def _while(self, stmt: ast.While) -> Loop:
        return Loop(
            label=f"while {ast.unparse(stmt.test)}",
            can_skip=True,
            body=self.walk_stmts(stmt.body),
        )

    def _try(self, stmt: _TryNode) -> list[Node]:
        self.tries += 1
        tag = f"try{self.tries}"
        # Errors raised in the body (not else) go to the first matching handler.
        body = self._catch(self.walk_stmts(stmt.body), stmt.handlers, tag)
        # Handlers are alternatives to the normal path, not steps after it.
        arms = [Arm(label="ok", body=body + self.walk_stmts(stmt.orelse))]
        for handler in stmt.handlers:
            how = _handler_label(handler)
            recover = Recover(name="try", how=how, arms=[how], line=handler.lineno)
            arms.append(Arm(label=how, body=[recover, *self.walk_stmts(handler.body)]))
        finally_nodes = self.walk_stmts(stmt.finalbody)
        if finally_nodes:
            arms = [Arm(arm.label, _before_exits(arm.body, finally_nodes)) for arm in arms]
        return [Branch(label="try", arms=arms, tag=tag), *finally_nodes]

    def _catch(self, nodes: list[Node], handlers: list[ast.ExceptHandler], tag: str) -> list[Node]:
        """Point each raising step not already caught at the first handler that catches it."""
        out: list[Node] = []
        for node in nodes:
            if isinstance(node, (Step, Panic)):
                node = replace(
                    node,
                    cleanup=self._catch(node.cleanup, handlers, tag),
                    caught_by={
                        k: replace(c, cleanup=self._catch(c.cleanup, handlers, tag))
                        for k, c in node.caught_by.items()
                    },
                )
                raises = node.raises if isinstance(node, Step) else True
                if raises and escaping(node.error, node.caught_by) is not None:
                    node = replace(node, caught_by=self._route(node, handlers, tag))
            elif isinstance(node, Branch):
                node = replace(
                    node, arms=[Arm(a.label, self._catch(a.body, handlers, tag)) for a in node.arms]
                )
            elif isinstance(node, Loop):
                node = replace(node, body=self._catch(node.body, handlers, tag))
            out.append(node)
        return out

    def _route(
        self, node: Step | Panic, handlers: list[ast.ExceptHandler], tag: str
    ) -> dict[str, Catch]:
        """Add this try's handlers to ``node``'s routing; the first match per exception type wins."""
        caught = dict(node.caught_by)
        members = error_members(node.error)
        for i, handler in enumerate(handlers, start=1):
            names, catch_all = _handler_types(handler)
            catch = Catch(
                handler=f"{tag}#{i}", how=_handler_label(handler), cleanup=list(node.cleanup)
            )
            if members:
                for m in members:
                    if m not in caught and (catch_all or _handler_catches(names, m, self.bases)):
                        caught[m] = catch
            elif CATCH_ANY not in caught:
                # Unknown type: a catch-all (or Exception: Result errors are Exceptions)
                # surely catches it; a typed handler only might.
                if catch_all or "Exception" in names:
                    caught[CATCH_ANY] = catch
                else:
                    for n in names:
                        caught.setdefault(n, catch)
        return caught

    def _finding(
        self,
        rule: str,
        line: int,
        message: str,
        *,
        confidence: Confidence = Confidence.CERTAIN,
    ) -> None:
        self.findings.append(
            Finding(
                rule=rule,
                file=self.file,
                line=line,
                message=message,
                confidence=confidence,
                function=self.function_id,
            )
        )


def _before_exits(nodes: list[Node], fin: list[Node], *, jumps: bool = True) -> list[Node]:
    """Put ``fin`` before every exit in ``nodes``: Python runs ``finally`` on return,
    break, continue and on errors raised inside the ``try``.

    If ``fin`` itself ends in a return, the emitters stop there, so its exit wins, as in Python.
    """
    out: list[Node] = []
    for node in nodes:
        if isinstance(node, (Succeed, Fail)) or (jumps and isinstance(node, Jump)):
            out.extend(fin)
        elif isinstance(node, (Step, Panic)):
            cleanup = _before_exits(node.cleanup, fin, jumps=False)
            if escaping(node.error, node.caught_by) is not None:
                # Error leaves the try: inner cleanup first, then this finally, then the error.
                cleanup = [*cleanup, *fin]
            caught_by = {
                k: replace(c, cleanup=_before_exits(c.cleanup, fin, jumps=False))
                for k, c in node.caught_by.items()
            }
            node = replace(node, cleanup=cleanup, caught_by=caught_by)
        elif isinstance(node, Branch):
            node = replace(
                node,
                arms=[Arm(a.label, _before_exits(a.body, fin, jumps=jumps)) for a in node.arms],
            )
        elif isinstance(node, Loop):
            # break/continue inside a nested loop stay in that loop, so they skip finally
            node = replace(node, body=_before_exits(node.body, fin, jumps=False))
        out.append(node)
    return out


def _safe_error(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """The error type a @safe-family decorator gives ``node``, or None if it has none."""
    for dec in node.decorator_list:
        if isinstance(dec, ast.Call) and _call_name(dec) in {"safe_with", "safe_async_with"}:
            names = [_ann_name(arg) or ast.unparse(arg) for arg in dec.args]
            return " | ".join(names) if names else "Exception"
        if not isinstance(dec, ast.Call) and _ann_name(dec) in {"safe", "safe_async"}:
            return "Exception"
    return None


def _has_safe_decorator(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return _safe_error(node) is not None


def _calls(node: ast.AST, deferred: bool = False) -> Iterator[tuple[ast.Call, bool]]:
    """Calls in ``node``, outermost first, each with whether it runs later (in a lambda).

    A nested function or class body is its own scope (analysed on its own), so its calls
    never count against the enclosing function; what runs while defining it (decorators,
    defaults, class bases) does. A lambda's body may or may not run here, so its calls
    come back marked deferred.
    """
    children: Iterable[ast.AST]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        args = node.args
        decorators = [] if isinstance(node, ast.Lambda) else node.decorator_list
        children = [*decorators, *args.defaults, *filter(None, args.kw_defaults)]
    elif isinstance(node, ast.ClassDef):
        children = [*node.decorator_list, *node.bases, *(k.value for k in node.keywords)]
    else:
        children = ast.iter_child_nodes(node)
    for child in children:
        if isinstance(child, ast.Call):
            yield child, deferred
        yield from _calls(child, deferred)
    if isinstance(node, ast.Lambda):
        if isinstance(node.body, ast.Call):
            yield node.body, True
        yield from _calls(node.body, True)


def _module_name(path: Path, root: Path) -> str:
    try:
        rel = path.relative_to(root)
    except ValueError:
        return path.stem
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _is_support_path(path: Path) -> bool:
    parts = set(path.parts)
    return bool(parts & {"tests", "test", "benches", "examples", ".venv", "venv"})


class _FunctionExtractor(ast.NodeVisitor):
    def __init__(
        self,
        *,
        file: str,
        module: str,
        signatures: dict[str, str],
        bases: dict[str, list[str]],
        modules: set[str],
        report: Report,
        err_names: set[str] | None = None,
    ) -> None:
        self.err_names = err_names or {"Err"}
        self._scopes: list[_Scope] = []  # the module, then enclosing functions, outermost first
        self.file = file
        self.module = module
        self.signatures = signatures
        self.bases = bases
        self.modules = modules
        self.report = report
        self._class: str | None = None

    def visit_Module(self, node: ast.Module) -> None:
        self._check_matches(node, self.module or "<module>")
        self._scopes.append(node)
        self.generic_visit(node)
        self._scopes.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        prev = self._class
        self._check_matches(node, self._qid(node.name))
        self._class = node.name
        self.generic_visit(node)
        self._class = prev

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._extract(node)
        self._scopes.append(node)
        self.generic_visit(node)
        self._scopes.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._extract(node)
        self._scopes.append(node)
        self.generic_visit(node)
        self._scopes.pop()

    def _qid(self, name: str) -> str:
        if self._class:
            return f"{self.module}.{self._class}.{name}" if self.module else f"{self._class}.{name}"
        return f"{self.module}.{name}" if self.module else name

    def _check_matches(self, node: _Scope, function: str) -> None:
        """Flag errors a ``match`` on a Result doesn't name, so they reach a catch-all or nothing."""
        errs = self.err_names
        for stmt in _own_nodes(node):
            if not isinstance(stmt, ast.Match):
                continue
            sources: dict[str, str] = {}  # error member -> first callee that returns it
            for call in _match_subject_calls(stmt, node, self._scopes):
                error = _callee_error(call, self.signatures, self.modules)
                for member in error_members(error):
                    sources.setdefault(member, _call_name(call) or "?")
            if not sources:
                continue
            named: list[str] = []
            catch_all = False
            for case in stmt.cases:
                if case.guard is not None:
                    continue  # a guarded case may not run, so it handles nothing for sure
                n, a = _case_errors(case.pattern, errs)
                named += n
                catch_all |= a
            if catch_all and not any(_names_error(case.pattern, errs) for case in stmt.cases):
                continue  # one generic error arm is a deliberate choice, not a missed case
            for member, callee in sources.items():
                if (
                    member in _CATCH_ALL | {"Exception"}
                    or _is_exception(member, self.bases) is False
                ):
                    continue
                if any(_is_subclass(member, n, self.bases) for n in named):
                    continue
                where = "falls to the catch-all `case`" if catch_all else "matches no `case`"
                self.report.findings.append(
                    Finding(
                        rule=UNHANDLED_ERROR,
                        file=self.file,
                        line=stmt.lineno,
                        message=f"`{member}` from `{callee}` {where}",
                        function=function,
                    )
                )

    def _extract(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self._check_matches(node, self._qid(node.name))
        returns = parse_returns(node.returns)
        # Only analyse Result-returning or @safe functions
        in_safe = _has_safe_decorator(node)
        if not isinstance(returns, ReturnsResult) and not in_safe:
            return

        enclosing = returns.error if isinstance(returns, ReturnsResult) else None
        if not isinstance(returns, ReturnsResult):
            returns = ReturnsResult(error=_safe_error(node) or "Exception")
        fid = self._qid(node.name)
        walker = _BodyWalker(
            file=self.file,
            function_id=fid,
            enclosing_error=enclosing,
            signatures=self.signatures,
            bases=self.bases,
            modules=self.modules,
            in_safe=in_safe,
            findings=self.report.findings,
        )
        nodes: list[Node] = walker.walk_stmts(node.body)
        if not nodes:
            nodes = [Succeed()]
        self._report_unanalysed(node, walker, fid, in_safe)

        self.report.functions.append(
            Function(
                id=fid,
                name=node.name,
                file=self.file,
                line=node.lineno,
                returns=returns,
                nodes=nodes,
            )
        )

    def _report_unanalysed(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        walker: _BodyWalker,
        fid: str,
        in_safe: bool,
    ) -> None:
        """Say where errpath couldn't follow a Result, instead of silently drawing less."""
        for stmt in node.body:
            for call, deferred in _calls(stmt):
                if id(call) in walker.seen:
                    continue
                is_unwrap = _is_unwrap_call(call)
                if not is_unwrap and walker._callee_error(call) is None:
                    continue
                receiver = _unwrap_receiver(call) if is_unwrap else None
                if isinstance(receiver, ast.Call):
                    walker.seen.add(id(receiver))  # one note for `f().unwrap()`, not two
                code = ast.unparse(call)
                self.report.unanalysed.append(
                    Unanalysed(
                        file=self.file,
                        line=call.lineno,
                        function=fid,
                        code=code if len(code) <= 60 else code[:57] + "...",
                        reason="Result used inside a lambda; errpath can't tell when it runs"
                        if deferred
                        else "Result used inside an expression; its error path isn't drawn",
                    )
                )
                if (
                    is_unwrap and not in_safe and not deferred
                ):  # still a crash point the review must see
                    name = _call_name(receiver) if isinstance(receiver, ast.Call) else "unwrap"
                    walker._finding(NO_PANIC, call.lineno, f"`{name}.unwrap` can raise")


def _count_coverage(report: Report) -> None:
    cov = Coverage(functions=len(report.functions))
    for fn in report.functions:
        for node in _iter_nodes(fn.nodes):
            if isinstance(node, Step):
                cov.steps += 1
                if node.source == ErrorSource.CALLEE:
                    cov.error_from_callee += 1
                elif node.source == ErrorSource.ENCLOSING:
                    cov.error_from_enclosing += 1
                else:
                    cov.error_unknown += 1
    cov.unanalysed = len(report.unanalysed)
    report.coverage = cov


def _iter_nodes(nodes: list[Node]) -> list[Node]:
    out: list[Node] = []
    for n in nodes:
        out.append(n)
        if isinstance(n, Branch):
            for arm in n.arms:
                out.extend(_iter_nodes(arm.body))
        elif isinstance(n, Loop):
            out.extend(_iter_nodes(n.head))
            out.extend(_iter_nodes(n.body))
        elif isinstance(n, (Scope, Block)):
            out.extend(_iter_nodes(n.body))
    return out


def analyse_source(
    source: str,
    *,
    file: str = "<string>",
    module: str = "",
    signatures: dict[str, str] | None = None,
    bases: dict[str, list[str]] | None = None,
) -> Report:
    """Analyse one module. ``signatures`` and class ``bases`` default to those in ``source``."""
    report = Report(schema_version=SCHEMA_VERSION)
    try:
        tree = ast.parse(source, filename=file)
    except SyntaxError as e:
        report.parse_failures.append(ParseFailure(file=file, message=str(e)))
        return report

    extractor = _FunctionExtractor(
        file=file,
        module=module,
        signatures=_collect(tree).signatures if signatures is None else signatures,
        bases=_collect(tree).bases if bases is None else bases,
        modules=_imported_names(tree),
        report=report,
        err_names=_err_aliases(tree),
    )
    extractor.visit(tree)
    _count_coverage(report)
    return report


def _rel(path: Path, root: Path) -> str:
    return str(path.relative_to(root)) if path.is_relative_to(root) else str(path)


def analyse_file(path: Path, *, root: Path | None = None) -> Report:
    root = root or path.parent
    text = path.read_text(encoding="utf-8")
    return analyse_source(text, file=_rel(path, root), module=_module_name(path, root))


def analyse_path(root: Path) -> Report:
    """Analyse a file or directory of ``.py`` sources."""
    root = root.resolve()
    merged = Report(schema_version=SCHEMA_VERSION)
    if root.is_file():
        files = [root]
        base = root.parent
    else:
        # Skip tests, examples and virtualenvs when walking a tree; a single file is always analysed.
        files = []
        for p in sorted(root.rglob("*.py")):
            if not p.is_file():
                continue
            if _is_support_path(p.relative_to(root)):
                merged.support_files_skipped += 1
            else:
                files.append(p)
        base = root

    sources: dict[Path, str] = {}
    for path in files:
        try:
            sources[path] = path.read_text(encoding="utf-8")
        except OSError as e:
            merged.parse_failures.append(ParseFailure(file=_rel(path, base), message=str(e)))

    # Collect signatures across the tree first, so calls into other modules resolve
    all_sigs: dict[str, str] = {}
    all_bases: dict[str, list[str]] = {}
    for path, text in sources.items():
        try:
            collected = _collect(ast.parse(text, filename=str(path)))
            all_sigs.update(collected.signatures)
            all_bases.update(collected.bases)
        except SyntaxError:
            pass  # reported by analyse_source below

    for path, text in sources.items():
        sub = analyse_source(
            text,
            file=_rel(path, base),
            module=_module_name(path, base),
            signatures=all_sigs,
            bases=all_bases,
        )
        merged.functions.extend(sub.functions)
        merged.findings.extend(sub.findings)
        merged.parse_failures.extend(sub.parse_failures)
        merged.unanalysed.extend(sub.unanalysed)

    _count_coverage(merged)
    return merged
