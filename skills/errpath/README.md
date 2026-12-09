# errpath skill

Teaches coding agents to list, draw, find, fix and review error paths in Python with [errpath](../../README.md).

Install:

```bash
npx skills add jagreehal/errpath-python --skill errpath
```

Or copy `skills/errpath` into `~/.claude/skills/` (Claude Code) or `~/.agents/skills/`.

Try:

- "Use errpath to list what `place_order` can raise."
- "Use errpath to show how `place_order` can fail."
- "Use errpath to find the hidden error paths in this app."
- "Convert `fetch_user` to errpath Results."
- "Review this PR with errpath."

The skill has no scripts. It drives the `errpath` CLI (`raises`, `diagram`, `machine`, `ir`, `review`).
