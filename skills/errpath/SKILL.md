---
name: errpath
description: List what a Python function can raise, draw every error path of it, find hidden error paths (raise, bare except, None or sentinel returns), turn them into errpath Result types, check a fix, and review a diff or pull request for error-path bugs. Use for /errpath, "what can this raise", "show me how this can fail", "diagram the error paths", "find the hidden errors in my app", "convert this to Result", "check my fix", or "review this PR for swallowed errors / crash points".
---

# errpath

| Request | Section |
| --- | --- |
| "what can `f` raise" / "show me how `f` can fail" / "diagram this" | [Draw error paths](#draw-error-paths) |
| "find the hidden errors in my app" | [Find hidden error paths](#find-hidden-error-paths) |
| "convert this to Result" / "make the errors explicit" | [Make errors explicit](#make-errors-explicit) |
| "check my fix" | [Check a fix](#check-a-fix) |
| "review this PR for error bugs" | [Review a change](#review-a-change) |

Rules everywhere:

- Run errpath from the project: `uv run errpath ...` when there's a `uv.lock`, otherwise `errpath ...` or `python -m errpath.cli ...`. If it isn't installed, say so and ask before adding it.
- Finding, drawing, checking and reviewing never edit code. Change code only when the user asks, one function or module per change.
- Keep evidence separate: what errpath printed, what you read in source, and what a test proved. Never report a run that didn't happen.
- Report every `errpath: note:` line. A note means part of the path isn't drawn, so a diagram with notes is incomplete. Never call it complete.
- errpath follows functions it can name: defined in the module, imported from the analysed code, or called on `self` / `cls`. It reads your code, so library and builtin exceptions, calls through a variable or callback, and methods on other objects stay outside the picture. Say so when the flow uses them.

## Draw error paths

```sh
uv run errpath raises PATH                # each function and the exceptions it can raise
uv run errpath diagram PATH FUNCTION      # Mermaid, GitHub renders it
uv run errpath machine PATH FUNCTION      # XState JSON for autovisualizer
```

Both work on plain `raise` / `except` code and on `Result` code. Show the Mermaid block. List each error box (red node) in plain words: which step, which error. A step labelled `Error` has no `-> Result[T, E]` annotation; name the callee and suggest annotating it.

## Find hidden error paths

A hidden error path is a failure the signature doesn't show. Follow [error-bugs.md](references/error-bugs.md):

1. Bound the scope (packages, entry points, excluded generated code) and list the areas first. That list is your coverage record.
2. Run `uv run errpath raises SRC` for what each function can raise (plain `raise` code included; it can't see library or builtin exceptions), and `uv run errpath ir SRC` once. Use `coverage`, `findings`, `unanalysed` and `parse_failures` as leads. Functions already returning `Result` are explicit. Everything that raises, catches broadly, or returns `None` / a sentinel on failure is a candidate.
3. Sweep each area for the signals in [Signals](references/error-bugs.md#signals). Record each candidate with its `path:line`, the errors it can produce, who catches them, and where they reach a boundary (HTTP handler, CLI, task, agent tool).
4. Rank candidates as in [Rank](references/error-bugs.md#rank). Report the full ranked table, then detail for the top ones. If some areas weren't swept, say so first.

## Make errors explicit

Report findings first. Then, for each candidate the user picks:

1. Write tests for current observable behavior, including each failure the caller can see, before changing anything.
2. Give the function a `-> Result[T, E]` with a named error type per failure. Prefer `@safe_with(A, B)` around code that raises. Use `@safe` only as a deliberate catch-all at an outer boundary. Use `@safe_async_with` for `async def`.
3. Update every caller: `.unwrap()` inside an `@safe_with` function, or `match` / `ok(r)` at the boundary. Every error type in the signature needs a `case`. Map low-level errors to domain ones with `.map_err` at the module edge.
4. Delete the `try` / `except`, `None` checks and sentinel handling the `Result` replaces.
5. Run `errpath diagram` on the function and its main caller. Every error should have a box and no new notes. Then run the full test suite plus the project's type checker (ty, mypy or pyright).

Not every raise needs converting. Leave real bugs as exceptions (`AssertionError`, a programming `TypeError`), and leave small scripts where exceptions are fine.

## Check a fix

```sh
uv run errpath review --base BEFORE_REF [--head AFTER_REF] [PATHS...]
```

Without `--head` it reviews the working tree, so uncommitted changes are included. Report each finding as fixed, still there, or new. Then run the test that reproduces the original failure. A clean review alone doesn't prove the fix.

## Review a change

1. Resolve the base: `git merge-base BASE HEAD`. Read the PR description.
2. Run `uv run errpath review --base BASE --head HEAD --format json`. Take `newFindings` (`rule` is `no-panic`, `no-swallow` or `unhandled-error`, with `confidence`) and each `functions[].now_raises` / `added` / `removed` entry as leads to confirm, and `notes` / `unanalysed` as gaps. `new_allows` are crash points marked deliberate with `# errpath: allow <reason>`: check the reason holds. errpath sees `raise` and `Result` flow in the code it reads, not what libraries or builtins raise, so step 3 is where most bugs are found.
3. Run the project's type checker (ty, mypy or pyright) on the changed files. It catches misuse of the `Result` API (`r.ok`, an unnarrowed `.value`) that errpath doesn't. Then read every changed function for the bug kinds errpath can't see, in [Kinds](references/error-bugs.md#kinds). Close every lead with a finding, a question, or the line that rules it out.
4. Report only bugs the change introduces or makes reachable. For each one give the `path:line`, the failure that triggers it, what the caller or user sees, and a test sketch. Include `errpath diagram` output for the most important ones.
5. Ask before posting any PR comment. For CI, point to the `jagreehal/errpath-python` GitHub Action in the README.
