"""Emit XState MachineJSON from a function's IR nodes."""

from __future__ import annotations

from typing import Any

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


def _safe_id(name: str, used: set[str]) -> str:
    base = "".join(c if c.isalnum() or c in "_-" else "_" for c in name).strip("_") or "state"
    if base[0].isdigit():
        base = f"s_{base}"
    candidate = base
    n = 2
    while candidate in used:
        candidate = f"{base}_{n}"
        n += 1
    used.add(candidate)
    return candidate


def _event_name(label: str) -> str:
    cleaned = "".join(c if c.isalnum() or c in "_-" else "_" for c in label).strip("_")
    return cleaned[:40] or "arm"


def function_to_machine(fn: Function) -> dict[str, Any]:
    """Build data-only MachineJSON suitable for autovisualizer ``definition``."""
    used: set[str] = set()
    states: dict[str, Any] = {}
    error_finals: dict[str, str] = {}
    handlers: dict[str, str] = {}  # "<try tag>#<arm index>" -> handler entry state
    counters = {"step": 0}

    def error_state(label: str) -> str:
        if label not in error_finals:
            sid = _safe_id(label, used)
            error_finals[label] = sid
            states[sid] = {"type": "final", "tags": ["error"]}
        return error_finals[label]

    success_id = _safe_id("Success", used)
    states[success_id] = {"type": "final"}

    def emit(nodes: list[Node], join: str) -> str:
        def at(index: int) -> str:
            if index >= len(nodes):
                return join
            node = nodes[index]
            rest = at(index + 1)

            if isinstance(node, Step):
                counters["step"] += 1
                sid = _safe_id(node.name or f"step_{counters['step']}", used)
                states[sid] = {"on": {"ok": {"target": rest}, **error_events(node, None)}}
                return sid

            if isinstance(node, Succeed):
                return success_id

            if isinstance(node, Fail):
                return error_state(node.error or "Error")

            if isinstance(node, Panic):
                panic_sid = _safe_id(node.name or "panic", used)
                # a raise exits with its own type; an unwrap outside @safe is a Panic
                on_panic = error_events(
                    node, node.error if node.terminal and node.error else "Panic"
                )
                if not node.terminal:
                    on_panic["ok"] = {"target": rest}
                states[panic_sid] = {"tags": ["error"], "on": on_panic}
                return panic_sid

            if isinstance(node, Swallow):
                sid = _safe_id(f"swallow_{node.name}", used)
                states[sid] = {
                    "on": {"ok": {"target": rest}},
                    "description": f"swallowed ({node.how})",
                }
                return sid

            if isinstance(node, Recover):
                sid = _safe_id(f"recover_{node.name}", used)
                states[sid] = {"on": {"ok": {"target": rest}}, "description": node.how}
                return sid

            if isinstance(node, Jump):
                sid = _safe_id(node.name, used)
                states[sid] = {"on": {"ok": {"target": rest}}}
                return sid

            if isinstance(node, Branch):
                sid = _safe_id("branch", used)
                targets: dict[int, str] = {}
                # try: emit handlers first so steps in the body can point their errors at them
                order = [*range(1, len(node.arms)), 0] if node.tag else range(len(node.arms))
                for i in order:
                    targets[i] = emit(list(node.arms[i].body), rest)
                    if node.tag and i > 0:
                        handlers[f"{node.tag}#{i}"] = targets[i]
                on: dict[str, Any] = {}
                for i, arm in enumerate(node.arms):
                    event = arm.label if arm.label in {"yes", "no"} else _event_name(arm.label)
                    on[event] = {"target": targets[i]}
                states[sid] = {"on": on, "description": node.label}
                return sid

            if isinstance(node, Loop):
                sid = _safe_id("loop", used)
                body_entry = emit(list(node.body), sid)
                states[sid] = {
                    "on": {
                        "next": {"target": body_entry},
                        "done": {"target": rest},
                    },
                    "description": node.label,
                }
                return sid

            return rest

        return at(0)

    def error_events(node: Step | Panic, escape_label: str | None) -> dict[str, Any]:
        """``err_<Type>`` per caught type to its handler; ``err`` for what escapes.

        Each goes through its ``finally`` cleanup first.
        """
        on: dict[str, Any] = {}
        for key, catch in node.caught_by.items():
            handler = handlers[catch.handler]
            event = "err_any" if key == CATCH_ANY else f"err_{_event_name(key)}"
            on[event] = {"target": emit(list(catch.cleanup), handler) if catch.cleanup else handler}
        left = escaping(node.error, node.caught_by)
        if left is not None:
            label = escape_label or left
            target = emit([*node.cleanup, Fail(error=label)], error_state(label))
            on["err"] = {"target": target}
        return on

    initial = emit(list(fn.nodes), success_id)
    if initial not in states:
        initial = success_id

    return {
        "id": fn.name,
        "initial": initial,
        "states": states,
    }
