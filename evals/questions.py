"""questions.yaml as typed, validated objects, joined with the expected values."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

from .expected import EXPECTED, Value, compute_all

QUESTIONS = Path(__file__).parent / "questions.yaml"
HELD_OUT_COUNT = 4


@dataclass(frozen=True)
class Number:
    name: str
    describe: str
    kind: Literal["number", "date"]
    tolerance: float
    required: bool
    expected: Value
    alternatives: tuple[Value, ...] = ()  # equally right values (another valid method)


@dataclass(frozen=True)
class Question:
    id: str
    held_out: bool
    question: str
    mcp_prompt: str | None
    numbers: tuple[Number, ...]
    facts: tuple[str, ...]
    partial_dates: tuple[str, ...]
    stale_required: bool
    word_limit: int | None

    def prompt_for(self, setup: str) -> str:
        """What the user types: the MCP setup uses the server's prompt where there is one."""
        return self.mcp_prompt if setup == "mcp" and self.mcp_prompt else self.question


def _number(raw: dict[str, Any], expected: dict[str, Value], qid: str) -> Number:
    name = raw["name"]
    if name not in expected:
        raise ValueError(f"{qid}: number {name} has no expected value in expected.py")
    kind = raw.get("kind", "number")
    value = expected[name]
    if (kind == "date") != isinstance(value, str):
        raise ValueError(f"{qid}: {name} is kind {kind} but its expected value is {value!r}")
    if kind == "number" and "tolerance" not in raw:
        raise ValueError(f"{qid}: number {name} needs a tolerance")
    others = list(raw.get("alternatives", []))
    unknown = [a for a in others if a not in expected]
    if unknown:
        raise ValueError(f"{qid}: alternatives of {name} without expected values: {unknown}")
    return Number(
        name=name,
        describe=raw["describe"],
        kind=kind,
        tolerance=float(raw.get("tolerance", 0)),
        required=bool(raw.get("required", True)),
        expected=value,
        alternatives=tuple(expected[a] for a in others),
    )


def load(path: Path = QUESTIONS, derived: Path | None = None) -> list[Question]:
    """The questions in file order; raises ValueError if the file and expected.py disagree."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    expected = compute_all() if derived is None else compute_all(derived)
    questions = []
    for item in raw:
        qid = item["id"]
        if qid not in EXPECTED:
            raise ValueError(f"{qid}: no function in expected.py")
        numbers = tuple(_number(n, expected[qid], qid) for n in item["numbers"])
        questions.append(
            Question(
                id=qid,
                held_out=bool(item["held_out"]),
                question=" ".join(item["question"].split()),
                mcp_prompt=item.get("mcp_prompt"),
                numbers=numbers,
                facts=tuple(item["facts"]),
                partial_dates=tuple(item.get("partial_dates", [])),
                stale_required=bool(item.get("stale_required", False)),
                word_limit=item.get("word_limit"),
            )
        )
    ids = [q.id for q in questions]
    if sorted(ids) != sorted(EXPECTED) or len(set(ids)) != len(ids):
        raise ValueError("questions.yaml and expected.py must have the same question ids")
    if sum(q.held_out for q in questions) != HELD_OUT_COUNT:
        raise ValueError(f"exactly {HELD_OUT_COUNT} questions must be held out")
    return questions


def select(questions: list[Question], which: str) -> list[Question]:
    """all | tuning | held_out | a comma-separated list of ids."""
    if which == "all":
        return questions
    if which == "tuning":
        return [q for q in questions if not q.held_out]
    if which == "held_out":
        return [q for q in questions if q.held_out]
    wanted = which.split(",")
    unknown = set(wanted) - {q.id for q in questions}
    if unknown:
        raise ValueError(f"unknown question ids: {', '.join(sorted(unknown))}")
    return [q for q in questions if q.id in wanted]
