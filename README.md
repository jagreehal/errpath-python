# errpath

**See every error path in your Python code.**

errpath reads your code, without running it, and tells you:

- what each function can raise, including what its callees let through
- every way a function can fail, drawn as a diagram
- what a pull request changes: a function that can now raise something new, an error that's now ignored, a call that left its `try`

It works on ordinary Python: `raise`, `try` / `except`, nothing to adopt. If you also want errors in your signatures, it ships a small [`Result` type](#optional-errors-as-values) that the same analysis follows.

No dependencies. Python 3.11+.

```bash
uv add errpath    # or: pip install errpath
```

---

## What can this function raise?

A Python signature doesn't say. Here's plain code ([examples/orders.py](examples/orders.py)):

```python
def reserve(sku: str, quantity: int) -> None:
    if STOCK.get(sku, 0) < quantity:
        raise OutOfStock(sku)
    STOCK[sku] -= quantity


def charge(card: str, amount: int) -> str:
    if card.startswith("0000"):
        raise CardDeclined(card)
    return f"paid {amount}"


def place_order(sku: str, quantity: int, card: str) -> str:
    reserve(sku, quantity)
    return charge(card, quantity * 100)


def handler(event: dict[str, str]) -> tuple[int, str]:
    try:
        return 200, place_order(event["sku"], int(event["quantity"]), event["card"])
    except OutOfStock:
        return 409, "out of stock"
```

```bash
errpath raises examples/orders.py
```

```text
orders.reserve: OutOfStock
orders.charge: CardDeclined
orders.place_order: OutOfStock, CardDeclined
orders.handler: CardDeclined
```

`handler` catches `OutOfStock`, two calls down, so only `CardDeclined` gets out of it. To see why:

```bash
errpath diagram examples/orders.py handler
```

```mermaid
flowchart LR
  Start(["handler"])
  Done((Success))
  D1{"try"}
  R2["recover except OutOfStock"]
  R2 --> Done
  S3["place_order"]
  S3 -->|ok| Done
  S3 -->|err OutOfStock| R2
  E4[/"CardDeclined"/]
  S3 -->|err| E4
  D1 -->|ok| S3
  D1 -->|except OutOfStock| R2
  Start --> D1
  classDef error fill:#fdecea,stroke:#d93025,color:#a50e0e
  class E4 error
```

The red box is what escapes. GitHub draws this for you in any README, issue or PR.

errpath only knows about code it reads. It doesn't know that `int("x")` or `event["sku"]` can raise, or what a library raises: point it at your own code. See [what the analyzer follows](#what-the-analyzer-follows).

---

## Catch risky changes in pull requests

Say a PR adds one `raise` to `charge`:

```diff
+    if card.endswith("/20"):
+        raise CardExpired(card)
```

The tests still pass. `errpath review` compares the error paths before and after, and posts what that line means for every caller:

> ## Error path review: moderate risk
>
> 3 function(s) changed, 0 new finding(s), risk=moderate
>
> ### `shop.orders.charge`
>
> - can now raise `CardExpired`
> - added fork `if card.endswith('/20')`
> - added panic `raise CardExpired`
>
> ### `shop.orders.handler`
>
> - can now raise `CardExpired`
> - step `place_order (caught: OutOfStock -> except OutOfStock)` now fails with `CardDeclined | CardExpired | OutOfStock` (was `CardDeclined | OutOfStock`)
>
> ### `shop.orders.place_order`
>
> - can now raise `CardExpired`
> - step `charge` now fails with `CardDeclined | CardExpired` (was `CardDeclined`)
>
> ▶ Diagram

What it reports:

| Change | Example | Risk |
| --- | --- | --- |
| Changed error path | a function can now raise something new; a step added, removed or moved out of a `try` | moderate |
| Unhandled error (`unhandled-error`) | a new error type has no `case` in a `match` on a `Result` | moderate |
| New crash point (`no-panic`) | `.unwrap()` on a `Result` outside `@safe`: it raises instead of returning `Err` | high |
| Ignored error (`no-swallow`) | `_ = charge(card)`, or `charge(card)` on its own line, where `charge` returns a `Result` | high |

A plain `raise` is ordinary Python, so it is a changed path, never a finding. The findings are about `Result` code.

### Crash points you mean

Sometimes raising is the point: an AWS Step Functions task only retries or catches when the handler raises, so its `.unwrap()` has to. Say so, and why:

```python
def handler(event: dict) -> dict:
    pages = load_pdf(event["pdf"]).unwrap()  # errpath: allow Step Functions catches the exception
    return {"pages": pages}
```

`# errpath: allow <reason>` goes on the line (or any line of the statement), or on its own line just above. The review still shows it, under "Allowed" with your reason, but it no longer counts as a finding, so it doesn't make the risk `high` or fail `fail-on: high`. Delete the comment and the finding comes back as new.

### GitHub Action

```yaml
name: errpath
on: pull_request

permissions:
  contents: read
  pull-requests: write # to post the review comment

jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: jagreehal/errpath-python@v0
        with:
          fail-on: high # never, moderate or high
```

It keeps one comment up to date per PR, annotates new findings inline, and writes the report to the job summary. Run it locally with `errpath review --base main`: it reviews your working tree, uncommitted changes included. A function that already existed and has only now gained an error path is marked "now has error paths", not "added".

---

## Optional: errors as values

Everything above works on exceptions. The rest of this page is for when you want more: the failure in the signature, where your type checker can see it.

## The problem

A Python signature can't say what a function raises:

```python
def get_user(user_id: str) -> User: ...  # raises UserNotFound? DbError? Nothing says.


try:
    user = get_user("u-2")
except Exception as e:  # which errors? the signature doesn't say
    ...
```

Your type checker can't see a `raise`, so callers guess, catch everything, or forget.

errpath puts the failure in the signature.

---

## Return errors as values

```python
from dataclasses import dataclass

from errpath import Err, Ok, Result, ok


@dataclass
class User:
    id: str
    name: str


class UserNotFound(Exception):
    pass


def get_user(user_id: str) -> Result[User, UserNotFound]:
    if user_id == "u-1":
        return Ok(User(user_id, "Alice"))
    return Err(UserNotFound(user_id))


result = get_user("u-2")
if ok(result):
    print(result.value.name)  # your editor knows this is a User
else:
    print(f"no such user: {result.error}")  # ...and this is a UserNotFound
```

The failure is part of the return type, so you can't use the value without checking first.

`match` works too:

```python
match get_user("u-1"):
    case Ok(user):
        print(user.name)
    case Err(error):
        print(f"no such user: {error}")
```

---

## Many steps: an `if` after every call

Real work is several steps that can each fail. Checking every result by hand gets noisy:

```python
def place_order(cart: Cart, card: Card) -> Result[Receipt, PriceError | CardDeclined | DbError]:
    total = price(cart)
    if not ok(total):
        return total
    payment = charge(card, total.value)
    if not ok(payment):
        return payment
    return save_order(cart, payment.value)
```

Ten steps would mean ten checks. That's what `@safe` is for.

---

## `@safe`: write the happy path, stop at the first failure

```python
from errpath import safe_with


@safe_with(PriceError, CardDeclined, DbError)
def place_order(cart: Cart, card: Card) -> Receipt:
    total = price(cart).unwrap()  # an Err stops here...
    payment = charge(card, total).unwrap()  # ...or here...
    return save_order(cart, payment).unwrap()  # ...or here


result = place_order(cart, card)  # Result[Receipt, PriceError | CardDeclined | DbError]
```

`.unwrap()` gives you the value of an `Ok`, and raises the error of an `Err`. The decorator catches it and returns it as `Err`, so the function reads top to bottom and still returns a `Result`.

- `@safe_with(A, B)` catches only those errors, and your editor knows the result is `Result[T, A | B]`. Anything else still raises, as a bug should.
- `@safe` catches any `Exception`, bugs included: a typo's `KeyError` comes back as an `Err` instead of crashing. Use it deliberately, as a catch-all at an outer boundary or around code you don't own. Prefer `@safe_with`.
- `@safe_async` and `@safe_async_with` do the same for `async def`. They never catch `asyncio.CancelledError`.

It also wraps existing code that raises:

```python
import json

from errpath import safe_with


@safe_with(json.JSONDecodeError)
def parse(text: str) -> dict:
    return json.loads(text)


parse("{oops")  # Err(JSONDecodeError(...)), not a crash
```

---

## See every way it can fail

Here's a fuller checkout ([examples/checkout.py](examples/checkout.py)):

```python
@safe
def place_order(cart: Cart, card: Card) -> Receipt:
    total = price(cart).unwrap()
    if cart.has_coupon:
        validate_coupon(cart).unwrap()
    payment = charge(card, total).unwrap()
    receipt = save_order(cart, payment).unwrap()
    send_confirmation(receipt).unwrap()
    return receipt
```

```bash
errpath diagram examples/checkout.py place_order
```

prints:

```mermaid
flowchart LR
  Start(["place_order"])
  Done((Success))
  S1["send_confirmation"]
  S1 -->|ok| Done
  E2[/"EmailError"/]
  S1 -->|err| E2
  S3["save_order"]
  S3 -->|ok| S1
  E4[/"DbError"/]
  S3 -->|err| E4
  S5["charge"]
  S5 -->|ok| S3
  E6[/"CardDeclined"/]
  S5 -->|err| E6
  D7{"if cart.has_coupon"}
  S8["validate_coupon"]
  S8 -->|ok| S5
  E9[/"CouponError"/]
  S8 -->|err| E9
  D7 -->|yes| S8
  D7 -->|no| S5
  S10["price"]
  S10 -->|ok| D7
  E11[/"PriceError"/]
  S10 -->|err| E11
  Start --> S10
  classDef error fill:#fdecea,stroke:#d93025,color:#a50e0e
  class E2,E4,E6,E9,E11 error
```

Every red box is a way `place_order` can fail. errpath reads them from the `-> Result[T, E]` annotations of the functions it calls.

It follows branches, loops, `try` / `except` / `finally` and `raise` (see [what the analyzer follows](#what-the-analyzer-follows)), and tells you about anything it can't.

For an interactive version, `errpath machine examples/checkout.py place_order` prints an [XState](https://stately.ai/docs/xstate) state machine you can open in [autovisualizer](https://auto-visualizer.vercel.app).

---

## Ignored errors in pull requests

A `Result` adds something a review can check that an exception can't: an error nobody looked at.

```diff
-    send_confirmation(receipt).unwrap()
+    _ = send_confirmation(receipt)
```

The tests still pass, but a failed confirmation email now disappears without a trace. `errpath review` rates it `high`:

> ### New findings
>
> - `no-swallow` `_ =` drops the error from `send_confirmation` at `shop/checkout.py:72`

---

## Turn errors into your own at the boundary

Low-level errors (`KeyError`, `DbError`) shouldn't leak out of your module. `map_err` changes the error and leaves a success alone:

```python
order = find_item(sku).map_err(lambda e: OrderError(f"unknown item {sku}"))
```

---

## With Pydantic and pydantic-ai

### Validation

Pydantic raises `ValidationError` for bad input. `@safe_with` turns that into a value, with Pydantic's field errors intact:

```python
from pydantic import BaseModel, ValidationError

from errpath import safe_with


class User(BaseModel):
    name: str


@safe_with(ValidationError)
def parse_user(data: object) -> User:
    return User.model_validate(data)


parse_user({"name": "Ada"})  # Ok(User(name='Ada'))
parse_user({})  # Err(ValidationError(...)): "name: Field required"
```

Then chain it with other steps that can fail: `parse_user(data).and_then(save_user)`.

### Results inside models

A `Result` can be a field of a Pydantic model. Both sides are validated, and the JSON says which one it is:

```python
class Response(BaseModel):
    result: Result[User, str]


Response(result=Ok(User(name="Ada"))).model_dump_json()
# {"result": {"ok": true, "value": {"name": "Ada"}}}

Response.model_validate_json('{"result": {"ok": false, "error": "not found"}}')
# Response(result=Err('not found'))

Response(result=Ok("not a User"))  # ValidationError
```

It also appears in `model_json_schema()`, so FastAPI and other API tools document it.

For results that travel through APIs, use a model, `str` or enum as the error type. An exception error is written as `{"type": "KeyError", "message": "..."}` but can't be read back, because an exception isn't data.

A `str` or model error can't be raised, so `.unwrap()` isn't available on `Result[User, str]`: your type checker flags it. Use `match`, `.unwrap_or(default)`, or turn the error into an exception first with `.map_err(NotFound).unwrap()`.

### pydantic-ai

Two patterns, both in [examples/pydantic_ai_agent.py](examples/pydantic_ai_agent.py):

```python
@agent.tool_plain(retries=2)
def price_of(sku: str) -> int:
    result = find_price(sku)  # your code: Result[int, UnknownItem]
    if not ok(result):
        raise ModelRetry(f"unknown item {sku}")  # the model reads this and tries again
    return result.value


@safe_async_with(UsageLimitExceeded, UnexpectedModelBehavior)
async def ask(prompt: str) -> str:  # Result[str, UsageLimitExceeded | UnexpectedModelBehavior]
    return (await agent.run(prompt)).output
```

1. **In a tool**, turn an `Err` into `ModelRetry`. Don't return `Ok`/`Err` from a tool: pydantic-ai can't send them to the model.
2. **Around `agent.run`**, `@safe_async_with` gives your caller a typed `Result` instead of exceptions to remember.

The example runs offline with a scripted model. To try it with a local model:

```bash
OLLAMA_BASE_URL=http://localhost:11434/v1 ERRPATH_MODEL=ollama:qwen3.5:4b \
  uv run python examples/pydantic_ai_agent.py
```

---

## Putting it together

One file: validate input, run domain steps, handle every error, see the paths. Copy it, or run it from [examples/signup.py](examples/signup.py):

```python
"""errpath end to end: validate input, run domain steps, handle every error, see the paths.

Run it:          uv run python examples/signup.py
See every path:  uv run errpath diagram examples/signup.py register
"""

from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import BaseModel, Field, ValidationError

from errpath import Err, Ok, Result, safe_with

# 1. Validate input. Pydantic's ValidationError becomes an Err, with its field errors.


class SignupForm(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+$")
    password: str = Field(min_length=8)


@safe_with(ValidationError)
def parse_form(data: Mapping[str, object]) -> SignupForm:
    return SignupForm.model_validate(data)


# 2. Domain steps return Results: how each one can fail is in its signature.


class EmailTaken(Exception):
    pass


class MailerDown(Exception):
    pass


@dataclass
class Account:
    id: int
    email: str


registered = {"taken@example.com"}


def reserve_email(email: str) -> Result[str, EmailTaken]:
    if email in registered:
        return Err(EmailTaken(email))
    registered.add(email)
    return Ok(email)


def send_welcome(account: Account) -> Result[None, MailerDown]:
    if account.email.endswith("@offline.example"):
        return Err(MailerDown("mail server unreachable"))
    return Ok(None)


# 3. Compose: the happy path reads top to bottom; the first Err stops it.


@safe_with(ValidationError, EmailTaken, MailerDown)
def register(data: Mapping[str, object]) -> Account:
    form = parse_form(data).unwrap()
    email = reserve_email(form.email).unwrap()
    account = Account(id=len(registered), email=email)
    send_welcome(account).unwrap()
    return account


# 4. Handle every error at the boundary, e.g. as an HTTP response.


def handle(data: Mapping[str, object]) -> tuple[int, object]:
    match register(data):
        case Ok(account):
            return 201, {"id": account.id}
        case Err(ValidationError() as error):
            return 422, [e["msg"] for e in error.errors()]
        case Err(EmailTaken()):
            return 409, "email already registered"
        case Err(MailerDown()):
            return 503, "try again later"
        case Err(error):
            raise AssertionError(f"unhandled error: {error!r}")


if __name__ == "__main__":
    for data in [
        {"email": "ada@example.com", "password": "correct horse"},
        {"email": "not-an-email", "password": "short"},
        {"email": "taken@example.com", "password": "correct horse"},
        {"email": "bob@offline.example", "password": "correct horse"},
    ]:
        print(data["email"], "->", *handle(data))
```

```bash
uv run python examples/signup.py
# ada@example.com -> 201 {'id': 2}
# not-an-email -> 422 [...Pydantic's field errors...]
# taken@example.com -> 409 email already registered
# bob@offline.example -> 503 try again later

uv run errpath diagram examples/signup.py register
```

```mermaid
flowchart LR
  Start(["register"])
  Done((Success))
  S1["send_welcome"]
  S1 -->|ok| Done
  E2[/"MailerDown"/]
  S1 -->|err| E2
  S3["reserve_email"]
  S3 -->|ok| S1
  E4[/"EmailTaken"/]
  S3 -->|err| E4
  S5["parse_form"]
  S5 -->|ok| S3
  E6[/"ValidationError"/]
  S5 -->|err| E6
  Start --> S5
  classDef error fill:#fdecea,stroke:#d93025,color:#a50e0e
  class E2,E4,E6 error
```

Every error in `register`'s signature has a box, and `handle` has a `case` for each one.

---

## What the analyzer follows

errpath reads your code without running it. It follows every function with an error path: one that has a `raise`, returns a `Result`, uses `@safe`, or calls a function that does.

What a function can raise is every `raise` in it, plus what the functions it calls let through, minus what an `except` around them catches (by class, subclasses included). A bare `raise` re-raises what its `except` named. A raise of something errpath can't name counts as `Exception`.

It finds a callee the way you'd read the code: a function defined in the same module, a name or module you imported from the code it's analysing, or a method the class itself defines, called on `self` / `cls`. A coroutine or generator raises where it's awaited or consumed (`await f()`, `for x in f()`, `yield from f()`, `list(f())`), not where it's created, and a generator expression's body runs only where it's consumed. A name means what the nearest scope says it means, so a parameter, local variable or local import hides a module-level function of the same name. It doesn't guess at the rest: a coroutine or generator handed to anything else (`asyncio.gather(f())`, `map(g, f())`), a method on another object (`repo.save()`), an inherited method, the standard library, your dependencies, or exceptions the language raises itself (`KeyError` from `d[k]`). So the list is a floor, not a ceiling.
 Test files (`tests/`, `test_*.py`, `*_test.py`, `conftest.py`), examples and virtualenvs are skipped when it walks a directory: in a test, a failed `.unwrap()` fails the test, as it should.

It draws:

- calls to functions that raise, wherever they are in a statement, in the order they run
- calls to functions that return `Result`, whether annotated `-> Result[T, E]` or decorated with `@safe` / `@safe_with(...)`
- `.unwrap()`, `return Ok(...)` / `return Err(...)` (including `x if cond else y`), and `raise`
- `if` / `elif` / `else`, `match`, `for` and `while` (with `break` / `continue`), `with`, and `await`
- `try` / `except` / `else` / `finally`, including `except*`: each error goes to the handler that would catch it, through any `finally`

When it sees a `Result` it can't place on the diagram, such as one inside a condition, a comprehension or another call's arguments, it says so instead of quietly drawing less:

```text
errpath: note: shop.py:14: Result used inside an expression; its error path isn't drawn: check(email)
```

`errpath diagram` and `errpath machine` print these notes, `errpath review` lists them (marking new ones), and `errpath ir` includes them. An `.unwrap()` in such a spot outside `@safe` is still flagged as a crash point, unless it's inside a lambda: errpath can't tell if or when a lambda runs, so that gets a note only.

It doesn't see calls made through a variable or callback (`step = check; step(x)`), or a module function called as a method on a local object (`client.charge()`).

A 200,000-line codebase takes about 20 seconds.

---

## Quick reference

### Methods

| Method | On `Ok(value)` | On `Err(error)` |
| --- | --- | --- |
| `.unwrap()` | returns `value` | raises `error` |
| `.unwrap_or(default)` | returns `value` | returns `default` |
| `.map(f)` | `Ok(f(value))` | unchanged |
| `.map_err(f)` | unchanged | `Err(f(error))` |
| `.and_then(f)` | `f(value)`, a step that can fail | unchanged |

### Helpers

| Helper | Does |
| --- | --- |
| `ok(r)` | `True` for `Ok`; your editor then knows the types of `r.value` and `r.error` |
| `err_type(r, KeyError)` | `True` if `r` failed with a `KeyError` (or a subclass) |
| `traceback_of(r)` | the error's stack trace as text, for logging |

### Decorators

| Decorator | Catches | Returns |
| --- | --- | --- |
| `@safe` | any `Exception` | `Result[T, Exception]` |
| `@safe_with(A, B)` | only `A` and `B` | `Result[T, A \| B]` |
| `@safe_async`, `@safe_async_with(A, B)` | the same, for `async def` | the same, awaited |

### CLI

| Command | Prints |
| --- | --- |
| `errpath raises [path]` | each function and the exceptions it can raise |
| `errpath diagram <path> <function>` | Mermaid diagram |
| `errpath machine <path> <function>` | XState state machine (JSON) |
| `errpath review --base <ref>` | PR review of your working tree, uncommitted changes included (`--head <ref>` to review a commit instead; Markdown, or JSON with `--format json`) |
| `errpath ir [path]` | everything errpath found, as JSON |

---

## Common pitfalls

- **`r.is_ok()` doesn't tell your editor the types.** Python's type checkers can't narrow through a method. Use `ok(r)` or `match`.
- **`.unwrap()` outside `@safe` raises.** `errpath review` flags it as a new crash point. Where raising is what you want, mark it with [`# errpath: allow <reason>`](#crash-points-you-mean).
- **`@safe` also catches your bugs.** A `KeyError` from a typo becomes an `Err` like any expected failure. Name the errors you expect with `@safe_with(...)`, and keep `@safe` for a deliberate catch-all.
- **`.unwrap()` is for exception errors.** Python can't raise a `str` or a model, so type checkers reject `.unwrap()` on `Result[int, str]`. (Unchecked code gets a `RuntimeError` saying what to do.) Use `match`, `.unwrap_or(default)`, or `.map_err(SomeError).unwrap()`.
- **Don't drop a result.** `_ = charge(card)` and a bare `charge(card)` both throw the error away.
- **Annotate what can fail.** errpath names errors from `-> Result[T, E]` annotations. Without one, a step's error shows as `Error`.
- **Results can't be changed.** Build a new one instead: `Ok(new_value)`.

---

## When to use errpath

**Use the analysis when** you want to see, and review, how errors flow through your code. It needs nothing from your code.

**Use the `Result` type when** you want the ways a function can fail to be part of its signature.

**Skip the `Result` type when:**

- exceptions are fine for you: keep them, and keep the analysis
- you want a full functional-programming toolkit (`Maybe`, `IO`, pipelines)

errpath keeps its `Result` small: five methods, three helpers, four decorators.

---

## Development

Uses [uv](https://docs.astral.sh/uv/), [ruff](https://docs.astral.sh/ruff/) and [ty](https://docs.astral.sh/ty/).

```bash
uv sync             # install
uv run pytest       # test
uv run ruff check   # lint
uv run ruff format  # format
uv run ty check     # type check
```

## License

MIT
