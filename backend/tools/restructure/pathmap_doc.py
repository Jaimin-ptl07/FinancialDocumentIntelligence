"""Generate docs/architecture/modular-monolith-path-map.md from pathmap.toml.

    python tools/restructure/pathmap_doc.py

Run from `backend/`. Temporary: deleted with tools/restructure (the doc stays).
"""

from __future__ import annotations

import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]
DOC = BACKEND.parent / "docs" / "architecture" / "modular-monolith-path-map.md"


def _path(dotted: str) -> str:
    """`fdi.a.b` as its source path under src/ (package -> `__init__.py`)."""
    rel = Path("src", *dotted.split("."))
    if (BACKEND / rel).is_dir():
        return (rel / "__init__.py").as_posix()
    return rel.with_suffix(".py").as_posix()


def render(data: dict[str, dict[str, str]]) -> str:
    moves, manual = data.get("moves", {}), data.get("manual", {})
    decouple = data.get("decouple", {})
    lines = [
        "# Modular-monolith path map (old -> new)",
        "",
        "Generated from `backend/tools/restructure/pathmap.toml` by",
        "`backend/tools/restructure/pathmap_doc.py`; do not edit by hand.",
        "Design: `docs/superpowers/specs/2026-12-08-backend-modular-monolith-design.md`",
        '(its appendix "Measured module order" gives the order and every deviation',
        "from the spec's map, with its reason).",
        "",
        f"## Moved by the tool ({len(moves)} files)",
        "",
        "| Old module | New module | Old file |",
        "|---|---|---|",
    ]
    lines += [f"| `{old}` | `{new}` | `{_path(old)}` |" for old, new in moves.items()]
    lines += [
        "",
        f"## Split or moved by hand, and package markers ({len(manual)} files)",
        "",
        "| Old module | Where it goes |",
        "|---|---|",
    ]
    lines += [f"| `{old}` | {note} |" for old, note in manual.items()]
    lines += [
        "",
        "## Hand-edit decouplings made before any move",
        "",
        "| Old module | Change |",
        "|---|---|",
    ]
    lines += [f"| `{old}` | {note} |" for old, note in decouple.items()]
    return "\n".join(lines) + "\n"


def main() -> int:
    data = tomllib.loads((HERE / "pathmap.toml").read_text(encoding="utf-8"))
    DOC.parent.mkdir(parents=True, exist_ok=True)
    DOC.write_text(render(data), encoding="utf-8", newline="\n")
    print(f"wrote {DOC}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
