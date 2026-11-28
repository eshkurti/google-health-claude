"""The README's sample output cannot drift from the code (golden data, all invented).

``<!-- output: <query args> -->`` blocks must equal what the CLI prints for those
arguments, run from the repo root. ``<!-- excerpt: <tool> <json args> -->`` blocks
are shortened copies of the matching example in docs/mcp-spec.md, which
tests/test_mcp_server.py checks against the server: every line that is not
``...`` must appear in that example.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from google_health_claude.cli import main

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
SPEC = (ROOT / "docs" / "mcp-spec.md").read_text(encoding="utf-8")
OUTPUT = re.compile(r"<!-- output: (.+?) -->\n```json\n(.*?\n)```", re.DOTALL)
EXCERPT = re.compile(r"<!-- excerpt: (\w+ \{.*?\}) -->\n```json\n(.*?)\n```", re.DOTALL)
EXAMPLE = re.compile(r"<!-- example: (\w+ \{.*?\}) -->\n```json\n(.*?)\n```", re.DOTALL)


def test_the_readme_has_its_samples() -> None:
    assert len(OUTPUT.findall(README)) == README.count("<!-- output:") == 1
    assert len(EXCERPT.findall(README)) == README.count("<!-- excerpt:") == 1


@pytest.mark.parametrize(("args", "expected"), OUTPUT.findall(README))
def test_readme_output_is_what_the_cli_prints(
    args: str, expected: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(ROOT)
    assert main(shlex.split(args)) == 0
    assert capsys.readouterr().out == expected


@pytest.mark.parametrize(("call", "excerpt"), EXCERPT.findall(README))
def test_readme_excerpt_is_part_of_the_spec_example(call: str, excerpt: str) -> None:
    examples = dict(EXAMPLE.findall(SPEC))
    assert call in examples, f"no example for {call} in docs/mcp-spec.md"
    example_lines = {line.strip().rstrip(",") for line in examples[call].splitlines()}
    shown = [line.strip().rstrip(",") for line in excerpt.splitlines()]
    missing = [line for line in shown if line != "..." and line not in example_lines]
    assert not missing
    assert len([line for line in shown if line != "..."]) >= 10  # an excerpt, not a stub
