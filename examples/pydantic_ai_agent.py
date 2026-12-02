"""errpath with pydantic-ai: Results in your code, pydantic-ai's conventions at the edges.

Two patterns:

1. Inside a tool, turn an ``Err`` into ``ModelRetry``, so the model hears what went
   wrong and tries again. (Don't return ``Ok``/``Err`` from a tool: pydantic-ai can't
   send them to the model.)
2. Around ``agent.run``, use ``@safe_async_with`` so the errors a run can raise come
   back as a typed ``Result`` your caller has to handle.

Runs offline by default: a scripted model stands in for an LLM, so no API key is needed.

    uv run python examples/pydantic_ai_agent.py

Or try a real model, e.g. a local one with Ollama:

    OLLAMA_BASE_URL=http://localhost:11434/v1 ERRPATH_MODEL=ollama:qwen3.5:4b \
        uv run python examples/pydantic_ai_agent.py
"""

from __future__ import annotations

import asyncio
import os

from pydantic_ai import Agent, ModelRetry
from pydantic_ai.exceptions import UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import UsageLimits

from errpath import Err, Ok, Result, ok, safe_async_with

# --- Your domain code returns Results, as anywhere else -------------------------


class UnknownItem(Exception):
    pass


PRICES = {"sku-1": 1200, "sku-2": 450}


def find_price(sku: str) -> Result[int, UnknownItem]:
    if sku in PRICES:
        return Ok(PRICES[sku])
    return Err(UnknownItem(sku))


# --- A stand-in for a real LLM (use "openai:gpt-4o" etc. in real code) ---------


def scripted_llm(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Stands in for a real LLM: guesses a wrong sku, reads the retry, then gets it right."""
    # A tool's reply arrives as a tool-return, or as a retry-prompt after ModelRetry
    # (which one depends on the pydantic-ai version), so look at both.
    replies = [
        part
        for message in messages
        for part in message.parts
        if part.part_kind in ("tool-return", "retry-prompt")
    ]
    prices = [
        p.content for p in replies if p.part_kind == "tool-return" and isinstance(p.content, int)
    ]
    if prices:
        return ModelResponse(parts=[TextPart(f"sku-1 costs {prices[-1]} cents")])
    if replies:  # told the sku was wrong: try the right one
        return ModelResponse(parts=[ToolCallPart("price_of", {"sku": "sku-1"})])
    return ModelResponse(parts=[ToolCallPart("price_of", {"sku": "sku-9"})])


agent = Agent(
    os.environ.get("ERRPATH_MODEL") or FunctionModel(scripted_llm),
    system_prompt="Answer price questions. Look prices up with the price_of tool.",
)


# --- Pattern 1: in a tool, an Err becomes ModelRetry ----------------------------


@agent.tool_plain(retries=2)
def price_of(sku: str) -> int:
    """Price of an item, in cents."""
    result = find_price(sku)
    if not ok(result):
        # The model sees this message and can call the tool again with another sku.
        message = f"unknown item {result.error}; known items: {', '.join(PRICES)}"
        print("  model was told:", message)
        raise ModelRetry(message)
    return result.value


# --- Pattern 2: around agent.run, failures become a typed Result ----------------


@safe_async_with(UsageLimitExceeded, UnexpectedModelBehavior)
async def ask(prompt: str, *, max_requests: int = 10) -> str:
    run = await agent.run(prompt, usage_limits=UsageLimits(request_limit=max_requests))
    return run.output


async def main() -> None:
    answer = await ask("How much is sku-1?")
    print("answer:", answer)  # Ok('sku-1 costs 1200 cents'), after one retry

    limited = await ask("How much is sku-1?", max_requests=1)
    match limited:  # Result[str, UsageLimitExceeded | UnexpectedModelBehavior]
        case Ok(text):
            print("answer:", text)
        case Err(UsageLimitExceeded() as error):
            print("over budget:", error)  # e.g. map to HTTP 429
        case Err(UnexpectedModelBehavior() as error):
            print("model misbehaved:", error)  # e.g. map to HTTP 502


if __name__ == "__main__":
    asyncio.run(main())
