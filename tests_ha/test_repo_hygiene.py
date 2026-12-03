"""Repository hygiene: the docs the code cites exist, and nothing from a private LAN is committed."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

THIS = Path(__file__).resolve()
ROOT = THIS.parents[1]
# Everything that can cite a doc: the integration (code and texts), the tests, the dev setup. Not this file: its
# examples cite missing docs on purpose.
CODE = [
    p
    for p in (
        *ROOT.glob("custom_components/nous/**/*.py"),
        *ROOT.glob("custom_components/nous/**/*.json"),
        *ROOT.glob("tests_ha/*.py"),
        *ROOT.glob("dev/*.yml"),
    )
    if p != THIS
]
DOC_DIRS = ("", "docs", "docs/devices")
_DOC = re.compile(r"(?<![\w/.-])((?:docs/)?[\w/.-]*[\w-]\.md)\b")


def cited_docs(text: str) -> set[str]:
    """Markdown files a text cites: docs/ paths and bare names (``findings.md``)."""
    return set(_DOC.findall(text))


def has_section_citation(text: str) -> bool:
    """A section sign cites a section of some document (``plan.md §8``), which this repo does not use."""
    return "§" in text


def repo_files() -> list[Path]:
    """Files git tracks or would track (not ignored): what a push can publish."""
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout
    return [ROOT / line for line in out.splitlines() if (ROOT / line).is_file()]


def _resolves(doc: str) -> bool:
    return any((ROOT / base / doc).is_file() for base in DOC_DIRS)


def test_citation_scanner_catches_every_style() -> None:
    """The styles this code base has used: docs/ paths, bare file names, and section signs."""
    text = "see docs/devices/p4-bulb.md, (findings.md) and ha-integration-plan.md §8; not foo.mdx"
    assert cited_docs(text) == {"docs/devices/p4-bulb.md", "findings.md", "ha-integration-plan.md"}
    assert has_section_citation(text)


def test_scanned_files_include_suffixless_and_config_files() -> None:
    scanned = {str(p.relative_to(ROOT)) for p in repo_files()}
    assert {".gitignore", "tests_ha/pytest.ini", "custom_components/nous/strings.json"} <= scanned
    assert not any(part in {".venv-ha", ".git"} for p in scanned for part in Path(p).parts)


def test_readme_links_are_absolute() -> None:
    """HACS renders the README inside Home Assistant (render_readme), where relative links break."""
    links = re.findall(r"\]\(([^)]+)\)", (ROOT / "README.md").read_text())
    assert [link for link in links if not link.startswith(("https://", "#"))] == []


def test_cited_docs_exist() -> None:
    cited = {doc for f in CODE for doc in cited_docs(f.read_text())}
    assert cited  # the code does cite docs
    assert sorted(doc for doc in cited if not _resolves(doc)) == []


def test_no_section_citations() -> None:
    assert [str(f.relative_to(ROOT)) for f in CODE if has_section_citation(f.read_text())] == []


def test_cited_edge_cases_are_registered() -> None:
    cited = {m for f in CODE for m in re.findall(r"\bE(\d{1,2})\b", f.read_text())}
    assert cited
    register = (ROOT / "docs/edge-cases.md").read_text()
    assert sorted(int(n) for n in cited if f"| E{n} |" not in register) == []


def test_no_private_lan_addresses() -> None:
    """Examples use documentation addresses (192.0.2.0/24), never a real home network's."""
    private = re.compile(r"\b192\.168\.\d+\.\d+\b|\b10\.\d+\.\d+\.\d+\b|\b172\.(1[6-9]|2\d|3[01])\.\d+\.\d+\b")
    hits = [
        str(p.relative_to(ROOT))
        for p in repo_files()
        if p != THIS and private.search(p.read_bytes().decode("utf-8", errors="replace"))
    ]
    assert hits == []
