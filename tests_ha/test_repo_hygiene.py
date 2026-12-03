"""Repository hygiene: the docs the code cites exist, and nothing from a private LAN is committed."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODE = [*ROOT.glob("custom_components/nous/**/*.py"), *ROOT.glob("tests_ha/*.py")]
TEXT_SUFFIXES = {".py", ".md", ".json", ".yml", ".yaml", ".txt"}
SKIPPED_DIRS = {".git", ".venv-ha", ".superpowers", "superpowers", "__pycache__", ".pytest_cache", "ha-config"}


def test_cited_docs_exist() -> None:
    cited = {m for f in CODE for m in re.findall(r"docs/[\w/.-]+\.md", f.read_text())}
    assert cited  # the code does cite docs
    assert sorted(p for p in cited if not (ROOT / p).is_file()) == []


def test_cited_edge_cases_are_registered() -> None:
    cited = {m for f in CODE for m in re.findall(r"\bE(\d{1,2})\b", f.read_text())}
    assert cited
    register = (ROOT / "docs/edge-cases.md").read_text()
    assert sorted(int(n) for n in cited if f"| E{n} |" not in register) == []


def test_no_private_lan_addresses() -> None:
    """Examples use documentation addresses (192.0.2.0/24), never a real home network's."""
    files = [
        p
        for p in ROOT.rglob("*")
        if p.is_file()
        and p.suffix in TEXT_SUFFIXES
        and not SKIPPED_DIRS.intersection(p.relative_to(ROOT).parts)
        and p != Path(__file__).resolve()
    ]
    private = re.compile(r"\b192\.168\.\d+\.\d+\b|\b10\.\d+\.\d+\.\d+\b|\b172\.(1[6-9]|2\d|3[01])\.\d+\.\d+\b")
    hits = [str(p.relative_to(ROOT)) for p in files if private.search(p.read_text(errors="replace"))]
    assert hits == []
