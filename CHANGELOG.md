# Changelog

## 0.3.0

- errpath follows plain exceptions. `errpath diagram` and `errpath review` cover each function that has a `raise`, returns a `Result`, uses `@safe`, or calls one that does. A review says what each function "can now raise".
- New `errpath raises [path]` lists the exceptions each function can raise, callees included.
- New `# errpath: allow <reason>` comment marks a crash point you mean, such as an `.unwrap()` in a Step Functions handler. The review lists it under "Allowed" with your reason.
- `errpath review` reviews your working tree by default, uncommitted changes included. `--head <ref>` reviews a commit.
- errpath draws an entry point that unwraps a `Result`, such as a Lambda handler, and flags its `.unwrap()` as `no-panic`.
- errpath draws `match f():` on a `Result` case by case.
- Function ids follow `__qualname__`: `m.outer.<locals>.work`. `errpath ir` functions carry `raises` and `other_functions`; review JSON carries `now_raises` and `no_longer_raises`.
- errpath skips `test_*.py`, `*_test.py` and `conftest.py` wherever they live.

## 0.2.0

- New `unhandled-error` rule. `errpath ir` and `errpath review` report each error type that a `match` on a `Result` sends to a catch-all `case` or to no `case` at all. The rule follows the result through variables, branches, loops, `try`/`finally`, `with`, walrus assignments and closures.
- `errpath review` rates a change `moderate` when it adds a finding.
- New `errpath` agent skill in `skills/errpath`. It draws error paths, finds hidden ones, converts code to `Result`, checks a fix and reviews a pull request.
