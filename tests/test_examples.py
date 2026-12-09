"""The examples are documentation, so they must keep working."""

import asyncio
import importlib.util
import os
from pathlib import Path
from typing import Any

import pytest

from errpath import Err, Ok, ok
from errpath.diagram import render_function

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _load_example(name: str = "pydantic_ai_agent") -> Any:
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    path = EXAMPLES / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    example = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(example)
    return example


def test_pydantic_ai_example(capsys: pytest.CaptureFixture[str]) -> None:
    pytest.importorskip("pydantic_ai", reason="install the `examples` dependency group")
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    from pydantic_ai.exceptions import UsageLimitExceeded

    example = _load_example()

    # Pattern 1: a bad sku became ModelRetry; the model retried and got the price.
    answer = asyncio.run(example.ask("How much is sku-1?"))
    assert answer == Ok("sku-1 costs 1200 cents")
    assert (
        "model was told: unknown item sku-9; known items: sku-1, sku-2" in capsys.readouterr().out
    )

    # Pattern 2: a failed run comes back as a typed Err, not an exception.
    limited = asyncio.run(example.ask("How much is sku-1?", max_requests=1))
    assert not ok(limited)
    assert isinstance(limited, Err) and isinstance(limited.error, UsageLimitExceeded)

    assert example.find_price("sku-2") == Ok(450)
    assert not ok(example.find_price("nope"))


def test_scripted_model_recovers_from_a_retried_tool_return() -> None:
    """Current pydantic-ai: a ModelRetry comes back as a tool-return marked 'retried'."""
    pytest.importorskip("pydantic_ai", reason="install the `examples` dependency group")
    from pydantic_ai.messages import ModelRequest, ToolCallPart, ToolReturnPart

    example = _load_example()
    retried = ToolReturnPart(
        tool_name="price_of", content="unknown item", tool_call_id="1", outcome="retried"
    )
    (call,) = example.scripted_llm([ModelRequest(parts=[retried])], None).parts
    assert isinstance(call, ToolCallPart)
    assert call.args == {"sku": "sku-1"}


@pytest.mark.filterwarnings("ignore:`RetryPromptPart` is deprecated")
def test_scripted_model_recovers_from_a_retry_prompt() -> None:
    """Older pydantic-ai: a ModelRetry comes back as a retry-prompt part."""
    pytest.importorskip("pydantic_ai", reason="install the `examples` dependency group")
    from pydantic_ai.messages import ModelRequest, RetryPromptPart, ToolCallPart

    example = _load_example()
    told_wrong = [
        ModelRequest(parts=[RetryPromptPart(content="unknown item", tool_name="price_of")])
    ]
    (call,) = example.scripted_llm(told_wrong, None).parts
    assert isinstance(call, ToolCallPart)
    assert call.args == {"sku": "sku-1"}


def test_signup_example_handles_every_error() -> None:
    pytest.importorskip("pydantic", reason="install the `examples` dependency group")
    signup = _load_example("signup")
    good = {"email": "ada@example.com", "password": "correct horse"}
    assert signup.handle(good)[0] == 201
    assert signup.handle(good) == (409, "email already registered")  # now taken
    status, problems = signup.handle({"email": "nope", "password": "short"})
    assert status == 422 and len(problems) == 2  # Pydantic's field errors come through
    assert signup.handle({"email": "bob@offline.example", "password": "correct horse"})[0] == 503


def test_signup_example_diagram_shows_every_error() -> None:
    from errpath.analyse import analyse_path

    report = analyse_path(EXAMPLES / "signup.py")
    register = next(f for f in report.functions if f.name == "register")
    mermaid = render_function(register)
    for error in ("ValidationError", "EmailTaken", "MailerDown"):
        assert f'[/"{error}"/]' in mermaid
    assert report.unanalysed == []  # errpath follows the whole example


def test_readme_has_the_signup_example_verbatim() -> None:
    """The README's copy of examples/signup.py must be the file itself, so it can't drift."""
    readme = (EXAMPLES.parent / "README.md").read_text()
    example = (EXAMPLES / "signup.py").read_text().rstrip("\n")
    assert f"```python\n{example}\n```" in readme


def test_orders_example_needs_no_result() -> None:
    from errpath.analyse import analyse_path

    example = _load_example("orders")
    assert example.handler({"sku": "sku-1", "quantity": "9", "card": "4242"}) == (
        409,
        "out of stock",
    )

    raises = {fn.name: fn.raises for fn in analyse_path(EXAMPLES / "orders.py").functions}
    assert raises["place_order"] == ["OutOfStock", "CardDeclined"]
    assert raises["handler"] == ["CardDeclined"]
