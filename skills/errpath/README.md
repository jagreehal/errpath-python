# errpath skill

Teaches coding agents to draw, find, fix and review error paths in Python with [errpath](../../README.md).

Install:

```bash
npx skills add jagreehal/errpath-python --skill errpath
```

Or copy `skills/errpath` into `~/.claude/skills/` (Claude Code) or `~/.agents/skills/`.

Try:

- "Use errpath to show how `place_order` can fail."
- "Use errpath to find the hidden error paths in this app."
- "Convert `fetch_user` to errpath Results."
- "Review this PR with errpath."

The skill has no scripts. It drives the `errpath` CLI (`diagram`, `machine`, `ir`, `review`).
