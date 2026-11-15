"""Render Mermaid flowchart LR from a function's IR nodes."""

from __future__ import annotations

from errpath.ir import (
    CATCH_ANY,
    Branch,
    Fail,
    Function,
    Jump,
    Loop,
    Node,
    Panic,
    Recover,
    Step,
    Succeed,
    Swallow,
    escaping,
)


def _text(label: str) -> str:
    return label.replace('"', "'")


def render(fn_name: str, nodes: list[Node]) -> str:
    """Mermaid flowchart of ``nodes``.

    Built back to front, like the state machine: what follows a fork is drawn once and
    every arm points at it, and each error type gets one shared box.
    """
    lines = ["flowchart LR", f'  Start(["{_text(fn_name)}"])', "  Done((Success))"]
    counter = {"n": 0}
    handlers: dict[str, str] = {}  # "<try tag>#<arm index>" -> handler entry node
    errors: dict[str, str] = {}  # error label -> its box

    def add(prefix: str, shape: str) -> str:
        counter["n"] += 1
        node_id = f"{prefix}{counter['n']}"
        lines.append(f"  {node_id}{shape}")
        return node_id

    def link(src: str, label: str, dst: str) -> None:
        if not label:
            lines.append(f"  {src} --> {dst}")
        elif label.replace("_", "").replace(" ", "").isalnum():
            lines.append(f"  {src} -->|{label}| {dst}")
        else:
            lines.append(f'  {src} -->|"{_text(label)}"| {dst}')

    def error_box(label: str) -> str:
        if label not in errors:
            errors[label] = add("E", f'[/"{_text(label)}"/]')
        return errors[label]

    def error_edges(src: str, edge: str, node: Step | Panic, escape_label: str | None) -> None:
        """One edge per caught type to its handler, one for what escapes; through finally first."""
        for key, catch in node.caught_by.items():
            label = "any" if key == CATCH_ANY else key
            link(src, f"{edge} {label}", emit(list(catch.cleanup), handlers[catch.handler]))
        left = escaping(node.error, node.caught_by)
        if left is not None:
            link(src, edge, emit([*node.cleanup, Fail(error=escape_label or left)], "Done"))

    def emit(nodes: list[Node], join: str) -> str:
        """Draw ``nodes``, falling through to ``join``; return the first node's id."""
        if not nodes:
            return join
        node, after = nodes[0], nodes[1:]
        if isinstance(node, Succeed):
            return "Done"
        if isinstance(node, Fail):
            return error_box(node.error or "Error")
        rest = emit(after, join)

        if isinstance(node, Step):
            sid = add("S", f'["{_text(node.name)}"]')
            link(sid, "ok", rest)
            error_edges(sid, "err", node, None)
            return sid

        if isinstance(node, Panic):
            pid = add("P", f'["{_text(node.name)}"]')
            if not node.terminal:
                link(pid, "ok", rest)
            label = node.error if node.terminal and node.error else "Panic"  # raise X: X
            error_edges(pid, "raise" if node.terminal else "panic", node, label)
            return pid

        if isinstance(node, Swallow):
            wid = add("W", f'["swallow {_text(node.name)}"]')
            link(wid, "", rest)
            return wid

        if isinstance(node, Recover):
            rid = add("R", f'["recover {_text(node.how)}"]')
            link(rid, "", rest)
            return rid

        if isinstance(node, Jump):
            jid = add("J", f'["{_text(node.name)}"]')
            link(jid, "", rest)
            return jid

        if isinstance(node, Branch):
            did = add("D", f'{{"{_text(node.label)}"}}')
            targets: dict[int, str] = {}
            # try: draw handlers first so steps in the body can point their errors at them
            order = [*range(1, len(node.arms)), 0] if node.tag else range(len(node.arms))
            for i in order:
                targets[i] = emit(list(node.arms[i].body), rest)
                if node.tag and i > 0:
                    handlers[f"{node.tag}#{i}"] = targets[i]
            for i, arm in enumerate(node.arms):
                link(did, arm.label, targets[i])
            return did

        if isinstance(node, Loop):
            lid = add("L", f'["{_text(node.label)}"]')
            if node.body:
                link(lid, "next", emit(list(node.body), lid))  # the body loops back
            link(lid, "done", rest)
            return lid

        return rest

    link("Start", "", emit(nodes, "Done"))
    if errors:
        lines.append("  classDef error fill:#fdecea,stroke:#d93025,color:#a50e0e")
        lines.append(f"  class {','.join(errors.values())} error")
    return "\n".join(lines)


def render_function(fn: Function) -> str:
    return render(fn.name, fn.nodes)
