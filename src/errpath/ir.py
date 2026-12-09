"""Versioned error-path IR (schema_version 1)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum, StrEnum
from typing import Any, Literal

SCHEMA_VERSION = 1
NO_PANIC = "no-panic"
NO_SWALLOW = "no-swallow"
UNHANDLED_ERROR = "unhandled-error"


class Confidence(StrEnum):
    CERTAIN = "certain"
    LIKELY = "likely"
    POSSIBLE = "possible"


class ErrorSource(StrEnum):
    CALLEE = "callee"
    ENCLOSING = "enclosing"
    UNKNOWN = "unknown"


@dataclass
class Arm:
    label: str
    body: list[Node]


@dataclass
class Catch:
    """Where one exception type raised by a step goes: an ``except`` arm of an enclosing try."""

    handler: str  # "<try tag>#<arm index>"
    how: str  # the handler's label, e.g. "except ValueError"
    cleanup: list[Node] = field(default_factory=list)  # inner finally nodes run before the handler


CATCH_ANY = "*"  # caught_by key: an error of unknown type, caught by a catch-all handler


def error_members(error: str | None) -> list[str]:
    """``"ValueError | KeyError"`` -> ``["ValueError", "KeyError"]``; unknown -> ``[]``."""
    return [m.strip() for m in error.split("|")] if error else []


def escaping(error: str | None, caught_by: dict[str, Catch]) -> str | None:
    """The part of ``error`` that no handler catches, or None when every part is caught."""
    members = error_members(error)
    if not members:
        return None if CATCH_ANY in caught_by else (error or "Error")
    left = [m for m in members if m not in caught_by]
    return " | ".join(left) if left else None


@dataclass
class Step:
    kind: Literal["step"] = "step"
    name: str = ""
    error: str | None = None
    source: ErrorSource = ErrorSource.UNKNOWN
    conversions: list[str] = field(default_factory=list)
    line: int = 0
    cleanup: list[Node] = field(default_factory=list)  # finally nodes run on the error exit
    raises: bool = False  # error exits by exception (unwrap), so except can catch it
    # exception type -> handler; for an unknown error, keyed by each handler type it may match
    caught_by: dict[str, Catch] = field(default_factory=dict)


@dataclass
class Branch:
    kind: Literal["branch"] = "branch"
    label: str = ""
    arms: list[Arm] = field(default_factory=list)
    tag: str | None = None  # set on try branches; arm 0 is the normal path, the rest are handlers


@dataclass
class Loop:
    kind: Literal["loop"] = "loop"
    label: str = ""
    tag: str | None = None
    can_skip: bool = True
    head: list[Node] = field(default_factory=list)
    body: list[Node] = field(default_factory=list)


@dataclass
class Scope:
    kind: Literal["scope"] = "scope"
    label: str = ""
    body: list[Node] = field(default_factory=list)


@dataclass
class Fail:
    kind: Literal["fail"] = "fail"
    error: str = ""
    line: int = 0


@dataclass
class Succeed:
    kind: Literal["succeed"] = "succeed"


@dataclass
class Block:
    kind: Literal["block"] = "block"
    tag: str = ""
    body: list[Node] = field(default_factory=list)


@dataclass
class Jump:
    kind: Literal["jump"] = "jump"
    name: str = ""
    line: int = 0


@dataclass
class Convert:
    kind: Literal["convert"] = "convert"
    name: str = ""
    conversions: list[str] = field(default_factory=list)
    line: int = 0


@dataclass
class Panic:
    kind: Literal["panic"] = "panic"
    name: str = ""
    terminal: bool = False
    line: int = 0
    allowed: str | None = None
    cleanup: list[Node] = field(default_factory=list)  # finally nodes run on the error exit
    error: str | None = None  # exception type raised, when known
    caught_by: dict[str, Catch] = field(default_factory=dict)  # as on Step


@dataclass
class Swallow:
    kind: Literal["swallow"] = "swallow"
    name: str = ""
    how: str = ""
    confidence: Confidence = Confidence.LIKELY
    line: int = 0
    allowed: str | None = None


@dataclass
class Recover:
    kind: Literal["recover"] = "recover"
    name: str = ""
    how: str = ""
    arms: list[str] = field(default_factory=list)
    line: int = 0


Node = (
    Step
    | Branch
    | Loop
    | Scope
    | Fail
    | Succeed
    | Block
    | Jump
    | Convert
    | Panic
    | Swallow
    | Recover
)


@dataclass
class ReturnsResult:
    kind: Literal["result"] = "result"
    error: str = ""


@dataclass
class ReturnsOption:
    kind: Literal["option"] = "option"


@dataclass
class ReturnsOther:
    kind: Literal["other"] = "other"


Returns = ReturnsResult | ReturnsOption | ReturnsOther


@dataclass
class Function:
    id: str
    name: str
    file: str
    line: int
    returns: Returns
    nodes: list[Node] = field(default_factory=list)
    macro_try: int = 0
    raises: list[str] = field(default_factory=list)  # exception types that leave the function


@dataclass
class Finding:
    rule: str
    file: str
    line: int
    message: str
    confidence: Confidence = Confidence.CERTAIN
    function: str | None = None
    allowed: str | None = None


@dataclass
class Coverage:
    functions: int = 0
    steps: int = 0
    error_from_callee: int = 0
    error_from_enclosing: int = 0
    error_unknown: int = 0
    macro_try: int = 0
    item_macro_try: int = 0
    unanalysed: int = 0


@dataclass
class Unanalysed:
    """Code errpath saw but couldn't follow, so a diagram may miss a path there."""

    file: str
    line: int
    function: str
    code: str
    reason: str


@dataclass
class ParseFailure:
    file: str
    message: str


@dataclass
class Report:
    schema_version: int = SCHEMA_VERSION
    coverage: Coverage = field(default_factory=Coverage)
    functions: list[Function] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    parse_failures: list[ParseFailure] = field(default_factory=list)
    unanalysed: list[Unanalysed] = field(default_factory=list)
    support_files_skipped: int = 0
    # Ids of functions seen but not analysed: no raise, no Result, no @safe, and no call to a
    # function that has one. Lets a review tell "now has error paths" from "added".
    other_functions: list[str] = field(default_factory=list)


def _enum_to_value(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, list):
        return [_enum_to_value(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _enum_to_value(v) for k, v in obj.items()}
    return obj


def to_dict(obj: Any) -> Any:
    """Serialize dataclasses (and nested Enums) to JSON-ready dicts."""
    if hasattr(obj, "__dataclass_fields__"):
        raw = asdict(obj)
        return _enum_to_value(raw)
    return _enum_to_value(obj)
