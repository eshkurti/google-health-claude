"""The eval's fixed dataset: `demo --seed 7 --weeks 6`, derived, plus invented notes.

evals/data/derived/  derive's CSVs and schema.md, with a hand-written notes.csv
evals/data/_meta.json the demo's fetch metadata (last fetch 2026-11-16 04:10 UTC)

Every value is invented. The MCP run points the server at these two paths; the
file-only baseline gets a copy of derived/ only (CSVs and schema.md), the way a
claude.ai Project held them. Rebuild with ``python -m evals.dataset``;
tests/test_evals.py checks that a rebuild reproduces the committed files.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import shutil
import tempfile
from pathlib import Path

from google_health_claude.demo import generate
from google_health_claude.derive import derive
from google_health_claude.derive.output import csv_text, write_text_if_changed
from google_health_claude.derive.schema import NOTES

SEED, WEEKS = 7, 6
DATA = Path(__file__).parent / "data"

# Invented notes in the notes.csv layout; two mention the left calf, one the sick day.
NOTES_ROWS: list[dict[str, str]] = [
    {"date": "2026-10-11", "rpe_1_10": "6", "feeling": "good, steady", "shoes": "Shoe A"},
    {
        "date": "2026-10-25",
        "rpe_1_10": "7",
        "feeling": "tired legs in the last 3 km",
        "pain": "left calf tight",
        "shoes": "Shoe A",
    },
    {"date": "2026-11-05", "rpe_1_10": "8", "feeling": "strong, controlled", "shoes": "Shoe B"},
    {
        "date": "2026-11-08",
        "rpe_1_10": "7",
        "feeling": "ok until 14 km",
        "pain": "left calf tight after 14 km",
        "shoes": "Shoe A",
    },
    {
        "date": "2026-11-10",
        "feeling": "felt feverish, skipped the run",
        "other": "slept badly",
    },
    {
        "date": "2026-11-15",
        "rpe_1_10": "8",
        "feeling": "hard last 5 km",
        "shoes": "Shoe A",
    },
]


def build(out: Path = DATA) -> None:
    """Writes derived/ and _meta.json under ``out``; unchanged files are not rewritten."""
    derived = out / "derived"
    derived.mkdir(parents=True, exist_ok=True)
    # derive creates notes.csv only when there is none, so writing it first keeps it.
    write_text_if_changed(derived / "notes.csv", csv_text(NOTES, list(NOTES_ROWS)))
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "raw"
        generate(raw, SEED, WEEKS)
        with contextlib.redirect_stdout(io.StringIO()):
            derive(raw, derived, None, None)
        meta = (raw / "_meta.json").read_bytes()
    if not (out / "_meta.json").exists() or (out / "_meta.json").read_bytes() != meta:
        (out / "_meta.json").write_bytes(meta)


def copy_derived(out: Path, data: Path = DATA) -> None:
    """The file-only baseline's folder: the derived CSVs and schema.md, nothing else."""
    out.mkdir(parents=True, exist_ok=True)
    for path in sorted((data / "derived").iterdir()):
        if path.suffix in (".csv", ".md"):
            shutil.copyfile(path, out / path.name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DATA)
    build(parser.parse_args().out)


if __name__ == "__main__":
    main()
