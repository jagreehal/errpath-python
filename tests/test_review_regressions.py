"""Exception propagation: scopes, imports, generators, finally and function ids."""

from pathlib import Path

from errpath.analyse import analyse_path, analyse_source
from errpath.review import compare


def test_review_preserves_same_named_nested_classes_under_different_parents() -> None:
    source = (
        "class A:\n"
        "    class Inner:\n"
        "        def work(self):\n            raise ValueError()\n"
        "class B:\n"
        "    class Inner:\n"
        "        def work(self):\n            raise KeyError()\n"
    )
    base = analyse_source(source, module="m")
    head = analyse_source(source.replace("raise ValueError()", "raise RuntimeError()"), module="m")

    review = compare(base, head)

    assert review.changed
    assert any("RuntimeError" in change.now_raises for change in review.functions)


def test_review_preserves_same_named_functions_in_different_lexical_scopes() -> None:
    source = (
        "def first():\n"
        "    def work():\n        raise ValueError()\n"
        "    return work\n"
        "def second():\n"
        "    def work():\n        raise KeyError()\n"
        "    return work\n"
    )
    base = analyse_source(source, module="m")
    head = analyse_source(source.replace("raise ValueError()", "raise RuntimeError()"), module="m")

    review = compare(base, head)

    assert review.changed
    assert any("RuntimeError" in change.now_raises for change in review.functions)


def test_elif_condition_propagates_callee_exceptions() -> None:
    report = analyse_source(
        "def check():\n    raise ValueError()\n"
        "def caller(x):\n"
        "    if x:\n        return 1\n"
        "    elif check():\n        return 2\n",
        module="m",
    )

    exceptions = {fn.id: fn.raises for fn in report.functions}

    assert exceptions.get("m.caller", []) == ["ValueError"]


def test_match_guard_propagates_callee_exceptions() -> None:
    report = analyse_source(
        "def check():\n    raise ValueError()\n"
        "def caller(x):\n"
        "    match x:\n"
        "        case _ if check():\n            return 1\n",
        module="m",
    )

    exceptions = {fn.id: fn.raises for fn in report.functions}

    assert exceptions.get("m.caller", []) == ["ValueError"]


def test_finally_return_suppresses_pending_exception() -> None:
    report = analyse_source(
        "def caller():\n    try:\n        raise ValueError()\n    finally:\n        return 1\n",
        module="m",
    )

    exceptions = {fn.id: fn.raises for fn in report.functions}

    assert exceptions.get("m.caller", []) == []


def test_comprehension_target_does_not_shadow_enclosing_function() -> None:
    report = analyse_source(
        "def fail():\n    raise ValueError()\n"
        "def caller():\n"
        "    xs = [fail for fail in []]\n"
        "    return fail()\n",
        module="m",
    )

    exceptions = {fn.id: fn.raises for fn in report.functions}

    assert exceptions.get("m.caller", []) == ["ValueError"]


def test_scoped_import_aliases_keep_all_propagation_dependencies(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(
        "def leaf():\n    raise ValueError()\ndef start():\n    return leaf()\n"
    )
    (tmp_path / "b.py").write_text("def finish():\n    raise KeyError()\n")
    (tmp_path / "app.py").write_text(
        "from a import start as run\n"
        "def caller():\n    return run()\n"
        "def other():\n    from b import finish as run\n    return run()\n"
    )

    exceptions = {fn.id: fn.raises for fn in analyse_path(tmp_path).functions}

    assert exceptions.get("app.caller", []) == ["ValueError"]
    assert exceptions.get("app.other", []) == ["KeyError"]


def test_function_local_import_does_not_override_sibling_import(tmp_path: Path) -> None:
    (tmp_path / "jobs.py").write_text("def run():\n    raise ValueError()\n")
    (tmp_path / "other.py").write_text("def run():\n    raise KeyError()\n")
    (tmp_path / "app.py").write_text(
        "from jobs import run\n"
        "def outer():\n    from other import run\n    return run()\n"
        "def sibling():\n    return run()\n"
    )

    functions = {fn.id: fn.raises for fn in analyse_path(tmp_path).functions}

    assert functions["app.outer"] == ["KeyError"]
    assert functions["app.sibling"] == ["ValueError"]


def test_parameter_shadows_module_function() -> None:
    report = analyse_source(
        "def boom():\n    raise ValueError()\ndef caller(boom):\n    return boom()\n",
        module="m",
    )

    exceptions = {fn.id: fn.raises for fn in report.functions}

    assert exceptions.get("m.caller", []) == []


def test_list_consumes_generator_exceptions() -> None:
    report = analyse_source(
        "def gen():\n    yield 1\n    raise ValueError()\ndef consume():\n    return list(gen())\n",
        module="m",
    )

    exceptions = {fn.id: fn.raises for fn in report.functions}

    assert exceptions.get("m.consume", []) == ["ValueError"]


def test_generator_expression_body_is_deferred() -> None:
    report = analyse_source(
        "def boom():\n    raise ValueError()\ndef deferred():\n    return (boom() for x in [1])\n",
        module="m",
    )

    exceptions = {fn.id: fn.raises for fn in report.functions}

    assert exceptions.get("m.deferred", []) == []


def test_relative_import_resolves_within_its_package(tmp_path: Path) -> None:
    for package, error in [("a", "ValueError"), ("b", "KeyError")]:
        directory = tmp_path / package
        directory.mkdir()
        (directory / "__init__.py").write_text("")
        (directory / "worker.py").write_text(f"def run():\n    raise {error}()\n")
        (directory / "app.py").write_text(
            "from .worker import run\ndef handler():\n    return run()\n"
        )

    functions = {fn.id: fn.raises for fn in analyse_path(tmp_path).functions}

    assert functions["a.app.handler"] == ["ValueError"]
    assert functions["b.app.handler"] == ["KeyError"]


def test_nested_function_does_not_change_module_callee_exceptions() -> None:
    report = analyse_source(
        "def outer():\n"
        "    def load():\n"
        "        raise KeyError()\n"
        "    return load()\n"
        "def load():\n"
        "    return 1\n"
        "def caller():\n"
        "    return load()\n",
        module="m",
    )

    caller = next((fn for fn in report.functions if fn.id == "m.caller"), None)

    assert caller is None or caller.raises == []


def test_creating_coroutines_and_generators_does_not_execute_their_bodies() -> None:
    report = analyse_source(
        "async def fetch():\n"
        "    raise ValueError()\n"
        "def caller():\n"
        "    return fetch()\n"
        "def gen():\n"
        "    yield 1\n"
        "    raise KeyError()\n"
        "def make():\n"
        "    return gen()\n",
        module="m",
    )

    exceptions = {fn.id: fn.raises for fn in report.functions}

    assert exceptions.get("m.caller", []) == []
    assert exceptions.get("m.make", []) == []


def test_comprehension_target_does_not_hide_a_module_function() -> None:
    report = analyse_source(
        "def fail():\n    raise ValueError()\n"
        "def caller():\n    [fail for fail in []]\n    return fail()\n"
        "def walrus():\n    [(fail := x) for x in []]\n    return fail()\n",
        module="m",
    )

    exceptions = {fn.id: fn.raises for fn in report.functions}

    assert exceptions["m.caller"] == ["ValueError"]
    assert exceptions.get("m.walrus", []) == []  # `:=` does rebind it in the function


def test_nested_import_alias_keeps_the_module_level_import_up_to_date(tmp_path: Path) -> None:
    # jobs.run only raises through a helper, so it is learned a pass after app is first walked
    (tmp_path / "jobs.py").write_text(
        "def helper():\n    raise ValueError()\ndef run():\n    return helper()\n"
    )
    (tmp_path / "other.py").write_text("def go():\n    return 1\n")
    (tmp_path / "app.py").write_text(
        "from jobs import run\n"
        "def outer():\n    from other import go as run\n    return run()\n"
        "def caller():\n    return run()\n"
    )

    functions = {fn.id: fn.raises for fn in analyse_path(tmp_path).functions}

    assert functions["app.caller"] == ["ValueError"]
    assert functions.get("app.outer", []) == []


def _exceptions(source: str) -> dict[str, list[str]]:
    return {fn.id: fn.raises for fn in analyse_source(source, module="m").functions}


def test_local_class_assignment_does_not_shadow_enclosing_name() -> None:
    exceptions = _exceptions(
        "def fail():\n    raise ValueError()\n"
        "def caller():\n"
        "    class C:\n        fail = 1\n"
        "    return fail()\n"
    )

    assert exceptions.get("m.caller", []) == ["ValueError"]


def test_lambda_default_walrus_binds_in_enclosing_function() -> None:
    exceptions = _exceptions(
        "def fail():\n    raise ValueError()\n"
        "def caller():\n"
        "    callback = lambda x=(fail := lambda: 1): x\n"
        "    return fail()\n"
    )

    assert exceptions.get("m.caller", []) == []


def test_lambda_walrus_does_not_bind_in_enclosing_function() -> None:
    exceptions = _exceptions(
        "def fail():\n    raise ValueError()\n"
        "def caller():\n"
        "    callback = lambda: (fail := 1)\n"
        "    return fail()\n"
    )

    assert exceptions.get("m.caller", []) == ["ValueError"]


def test_generator_expression_creation_does_not_consume_source_generator() -> None:
    exceptions = _exceptions(
        "def gen():\n    yield 1\n    raise ValueError()\n"
        "def caller():\n    return (x for x in gen())\n"
    )

    assert exceptions.get("m.caller", []) == []


def test_local_class_body_calls_execute_in_enclosing_function() -> None:
    exceptions = _exceptions(
        "def fail():\n    raise ValueError()\n"
        "def caller():\n"
        "    class C:\n        value = fail()\n"
        "    return C\n"
    )

    assert exceptions.get("m.caller", []) == ["ValueError"]


def test_guarded_finally_match_does_not_always_suppress_exception() -> None:
    exceptions = _exceptions(
        "def caller(x):\n"
        "    try:\n        raise ValueError()\n"
        "    finally:\n"
        "        match x:\n"
        "            case _ if x:\n                return 1\n"
    )

    assert exceptions.get("m.caller", []) == ["ValueError"]


def test_comprehension_first_iterable_uses_enclosing_binding() -> None:
    exceptions = _exceptions(
        "def fail():\n    raise ValueError()\ndef caller():\n    return [fail for fail in fail()]\n"
    )

    assert exceptions.get("m.caller", []) == ["ValueError"]


def test_finally_with_return_in_both_branches_suppresses_exception() -> None:
    exceptions = _exceptions(
        "def caller(x):\n"
        "    try:\n        raise ValueError()\n"
        "    finally:\n"
        "        if x:\n            return 1\n"
        "        else:\n            return 2\n"
    )

    assert exceptions.get("m.caller", []) == []


def test_comprehension_body_uses_its_local_binding() -> None:
    exceptions = _exceptions(
        "def fail():\n    raise ValueError()\n"
        "def caller(callbacks):\n    return [fail() for fail in callbacks]\n"
    )

    assert exceptions.get("m.caller", []) == []


def test_shadowed_list_is_not_assumed_to_consume_generator() -> None:
    exceptions = _exceptions(
        "def gen():\n    yield 1\n    raise ValueError()\n"
        "def caller(list):\n    return list(gen())\n"
    )

    assert exceptions.get("m.caller", []) == []


def test_elif_condition_and_match_guard_calls_are_followed() -> None:
    exceptions = _exceptions(
        "def check():\n    raise ValueError()\n"
        "def branch(x):\n    if x:\n        return 1\n    elif check():\n        return 2\n"
        "def guard(x):\n    match x:\n        case _ if check():\n            return 1\n"
    )

    assert exceptions["m.branch"] == ["ValueError"]
    assert exceptions["m.guard"] == ["ValueError"]


def test_finally_that_exits_replaces_the_exception() -> None:
    exceptions = _exceptions(
        "def returns():\n    try:\n        raise ValueError()\n    finally:\n        return 1\n"
        "def reraises():\n    try:\n        raise ValueError()\n    finally:\n        raise KeyError()\n"
        "def maybe(x):\n    try:\n        raise ValueError()\n    finally:\n"
        "        if x:\n            return 1\n"
    )

    assert exceptions["m.returns"] == []
    assert exceptions["m.reraises"] == ["KeyError"]
    assert exceptions["m.maybe"] == ["ValueError"]  # the return may not run
