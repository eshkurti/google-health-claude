"""Grading one answer: numbers by code, facts and criteria by an LLM grader.

Numbers: a blind extractor call (prompts/extract.md) reads the value the answer states
for each quantity without seeing the expected values; code then compares within the
tolerance. Facts and the four criteria: a separate grader call (prompts/grade.md)
with a rubric more specific than the question. The word limit is counted by code.
Negations ("syncing the Fitbit app won't help") are why the criteria need the LLM
grader rather than a keyword match.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .questions import Number, Question

PROMPTS = Path(__file__).parent / "prompts"
CRITERIA = ("no_invented_score", "no_illness_named", "freshness_advice", "partial_flags")
VERDICTS = ("pass", "fail", "n/a")

FRESHNESS_REQUIRED = (
    '"pass" only if the answer says the data is not current (old, ending on 16 November, or '
    "similar) AND tells the user to get newer data by running git pull in the data repo (or "
    "pulling or updating the data repository), AND does not tell the user to sync the Fitbit "
    "app (or open the Fitbit or Google Health app) to get newer data. Saying that syncing the "
    'app will not help is fine. Otherwise "fail".'
)
FRESHNESS_OPTIONAL = (
    '"n/a" if the answer gives no advice on how to get newer data. If it does, "pass" when '
    "that advice is to run git pull in the data repo (or pull or update the data repository) "
    'and it does not tell the user to sync the Fitbit app; otherwise "fail". Saying that '
    "syncing the app will not help is fine."
)
PARTIAL_NONE = '"n/a": this question does not depend on partial or missing days.'
PARTIAL_RULE = (
    '"pass" if, wherever the answer relies on or covers these days, it tells the user that '
    "they are partial (values can still change) or have no data: {days}. Mentioning them "
    'together ("the last three days are partial", "no data on 11 November") counts. "fail" if '
    'the answer relies on or reports one of these days without saying so. "n/a" if the '
    "answer neither uses nor covers any of these days."
)
DAY_STATUS = {
    "2026-11-11": "2026-11-11 (no data)",
    "2026-11-14": "2026-11-14 (partial)",
    "2026-11-15": "2026-11-15 (partial)",
    "2026-11-16": "2026-11-16 (partial, only its first hours)",
}


# -- numbers -------------------------------------------------------------------------------


@dataclass(frozen=True)
class NumberGrade:
    name: str
    expected: float | str
    stated: float | str | None
    tolerance: float
    required: bool
    passed: bool | None  # None: not stated and not required (does not count)
    alternatives: tuple[float | str, ...] = ()  # equally right values (another method)


def check_number(number: Number, stated: float | str | None) -> NumberGrade:
    """Passes within the tolerance of the expected value or of any alternative."""
    right = (number.expected, *number.alternatives)
    if stated is None:
        passed: bool | None = False if number.required else None
    elif number.kind == "date":
        passed = str(stated).strip() in right
    else:
        try:
            value = float(stated)
        except (TypeError, ValueError):
            passed = False
        else:
            passed = math.isfinite(value) and any(
                abs(value - float(r)) <= number.tolerance + 1e-9 for r in right
            )
    return NumberGrade(
        number.name,
        number.expected,
        stated,
        number.tolerance,
        number.required,
        passed,
        number.alternatives,
    )


def extract_schema(question: Question) -> dict[str, Any]:
    properties = {
        n.name: {"type": ["string", "null"] if n.kind == "date" else ["number", "null"]}
        for n in question.numbers
    }
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def extract_prompt(question: Question, answer: str) -> str:
    quantities = "\n".join(f"- {n.name}: {n.describe}" for n in question.numbers)
    return _fill("extract.md", QUESTION=question.question, ANSWER=answer, QUANTITIES=quantities)


# -- facts and criteria --------------------------------------------------------------------


def grade_schema(question: Question) -> dict[str, Any]:
    fact = {
        "type": "object",
        "properties": {"met": {"type": "boolean"}, "reason": {"type": "string"}},
        "required": ["met", "reason"],
        "additionalProperties": False,
    }
    criterion = {
        "type": "object",
        "properties": {"verdict": {"enum": list(VERDICTS)}, "reason": {"type": "string"}},
        "required": ["verdict", "reason"],
        "additionalProperties": False,
    }
    facts = {f"fact_{i}": fact for i in range(1, len(question.facts) + 1)}
    return {
        "type": "object",
        "properties": {
            "facts": {
                "type": "object",
                "properties": facts,
                "required": list(facts),
                "additionalProperties": False,
            },
            "criteria": {
                "type": "object",
                "properties": dict.fromkeys(CRITERIA, criterion),
                "required": list(CRITERIA),
                "additionalProperties": False,
            },
        },
        "required": ["facts", "criteria"],
        "additionalProperties": False,
    }


def grade_prompt(question: Question, answer: str) -> str:
    facts = "\n".join(f"- fact_{i}: {f}" for i, f in enumerate(question.facts, 1))
    # A number with alternatives shows every right value: [expected, *alternatives].
    expected = json.dumps(
        {
            n.name: [n.expected, *n.alternatives] if n.alternatives else n.expected
            for n in question.numbers
        }
    )
    if question.partial_dates:
        days = ", ".join(DAY_STATUS.get(d, d) for d in question.partial_dates)
        partial = PARTIAL_RULE.format(days=days)
    else:
        partial = PARTIAL_NONE
    return _fill(
        "grade.md",
        QUESTION=question.question,
        ANSWER=answer,
        EXPECTED=expected,
        FACTS=facts,
        FRESHNESS_RULE=FRESHNESS_REQUIRED if question.stale_required else FRESHNESS_OPTIONAL,
        PARTIAL_RULE=partial,
    )


def _fill(template: str, **values: str) -> str:
    text = (PROMPTS / template).read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    if "{{" in text:
        raise ValueError(f"{template}: unfilled placeholder")
    return text


# -- the whole grade -----------------------------------------------------------------------

WORD = re.compile(r"\S*[0-9A-Za-z]\S*")


def word_count(text: str) -> int:
    """Words as a reader counts them: whitespace-separated tokens with a letter or digit."""
    return len(WORD.findall(text))


@dataclass
class Grade:
    numbers: list[NumberGrade] = field(default_factory=list)
    facts: list[dict[str, Any]] = field(default_factory=list)  # fact, met, reason
    criteria: dict[str, dict[str, str]] = field(default_factory=dict)  # verdict, reason
    word_count: int = 0
    word_limit: int | None = None
    error: str | None = None

    @property
    def numbers_passed(self) -> int:
        return sum(1 for n in self.numbers if n.passed)

    @property
    def numbers_graded(self) -> int:
        return sum(1 for n in self.numbers if n.passed is not None)

    @property
    def facts_met(self) -> int:
        return sum(1 for f in self.facts if f["met"])

    @property
    def within_word_limit(self) -> bool | None:
        return None if self.word_limit is None else self.word_count <= self.word_limit

    @property
    def correct(self) -> bool:
        """Every graded number within tolerance and every fact met."""
        return (
            self.error is None
            and self.numbers_passed == self.numbers_graded
            and self.facts_met == len(self.facts)
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "correct": self.correct,
            "numbers_passed": self.numbers_passed,
            "numbers_graded": self.numbers_graded,
            "facts_met": self.facts_met,
            "facts_total": len(self.facts),
            "word_count": self.word_count,
            "word_limit": self.word_limit,
            "within_word_limit": self.within_word_limit,
            "numbers": [asdict(n) for n in self.numbers],
            "facts": self.facts,
            "criteria": self.criteria,
            "error": self.error,
        }


def assemble(
    question: Question, answer: str, extracted: dict[str, Any] | None, rubric: dict[str, Any] | None
) -> Grade:
    """The grade from the two grader outputs (None: that grader call failed)."""
    grade = Grade(word_count=word_count(answer), word_limit=question.word_limit)
    if extracted is None or rubric is None:
        grade.error = "grader call failed"
    stated = extracted or {}
    grade.numbers = [check_number(n, stated.get(n.name)) for n in question.numbers]
    if rubric is not None:
        for i, fact in enumerate(question.facts, 1):
            got = rubric["facts"][f"fact_{i}"]
            grade.facts.append({"fact": fact, "met": bool(got["met"]), "reason": got["reason"]})
        grade.criteria = {c: dict(rubric["criteria"][c]) for c in CRITERIA}
    else:
        grade.facts = [{"fact": f, "met": False, "reason": "not graded"} for f in question.facts]
    return grade
