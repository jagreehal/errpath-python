# Changelog

## 0.2.0

- New `unhandled-error` rule. `errpath ir` and `errpath review` report each error type that a `match` on a `Result` sends to a catch-all `case` or to no `case` at all. The rule follows the result through variables, branches, loops, `try`/`finally`, `with`, walrus assignments and closures.
- `errpath review` rates a change `moderate` when it adds a finding.
- New `errpath` agent skill in `skills/errpath`. It draws error paths, finds hidden ones, converts code to `Result`, checks a fix and reviews a pull request.
