# Error-path bug kinds, signals and ranking

## Signals

Look for these when hunting hidden error paths. A hit is a candidate. It isn't a bug until you trace it.

- `raise` in a function with no `Result` return, especially domain errors raised across module boundaries
- `except Exception`, bare `except:`, `except BaseException`, and `except ...: pass` / `continue` / `return None`
- Returning `None`, `False`, `-1`, `""` or `{}` on failure, or `(ok, value)` / `(value, error)` tuples
- `Optional[T]` returns where `None` means "failed" rather than "absent"
- Logging an error and carrying on: `log.exception(...)` with no re-raise or return
- `.unwrap()` outside `@safe` (errpath flags these as `no-panic`, unless marked `# errpath: allow <reason>`)
- A `Result` that's dropped: `_ = f()` or a bare `f()` (`no-swallow`)
- `@safe` (catch-all) in inner code where `@safe_with` would name the errors
- Callers of library functions that raise (`json.loads`, `int()`, HTTP clients, DB drivers, Pydantic `model_validate`) with no handling nearby

## Kinds

Check each lead against every kind that fits. Report a bug once, under the kind that names its cause.

1. **Swallowed error.** The failure disappears: a dropped `Result`, `except: pass`, a log with no return, `.unwrap_or(default)` where the default hides a real failure.
2. **Crash point.** An error raises where the caller expects a value: `.unwrap()` outside `@safe`, or a new `raise` in a function whose callers don't catch it.
3. **Too-wide catch.** `@safe` or `except Exception` catches bugs (`KeyError`, `AttributeError`) and reports them as expected failures. Also `except` widened by the change.
4. **Unhandled error case.** A new error type joins a union, but a `match` at the boundary has no `case` for it and falls to a generic branch (500, "unknown error"). Also check `isinstance` chains and `err_type` checks.
5. **Leaked low-level error.** `KeyError`, `DbError` or an HTTP client error crosses the module edge with no `.map_err` to a domain error, so callers depend on internals.
6. **Effect before failure.** A side effect (charge, email, write) runs, then a later step fails with no rollback or compensation, so the effect is left half-done. Read the step order in the diagram.
7. **Cleanup missing on the error path.** A lock, file, transaction or temp state is released on success but not on `Err` or `raise`. Check every exit: `finally`, `with`, an early `return Err(...)`.
8. **Changed error path.** A step moves out of a `try`, a handler is reordered (a broader `except` now shadows a narrower one), or a step is removed, so callers see different errors than before.
9. **Misused Result API.** errpath's `Result` has `.value` / `.error`, and you narrow it with `ok(r)` or `match`. There is no `r.ok`, `r.is_ok()` or `r.is_err()`. Code that uses one raises `AttributeError`, and `@safe_with` won't catch that, so it crashes past every handler. Check each attribute used on a `Result` against the README's quick reference.
10. **Lost context.** Re-raising or mapping without the cause (`raise X` without `from e`, a `map_err` that drops the original message), which makes failures undebuggable.

## Evidence for a finding

A finding needs: the `path:line` sequence you read, the input or failure that triggers it, what the caller or user observably gets, and either an errpath output line or a test that reproduces it. Without one of those last two, report it as a question.

## Rank

Rank candidates by:

1. Reach: how close the failure is to a user boundary (HTTP, CLI, queue worker, agent tool)
2. Consequence: data loss, money, or a half-done effect, above a wrong message
3. Silence: swallowed beats crashing, because a crash is at least visible
4. Breadth: how many callers depend on the hidden behavior
5. Evidence: confirmed by errpath or a test, above read in source only

Low-ranked candidates still go in the table.
