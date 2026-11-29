"""The migration chain is one line: every revision id is unique and there is
exactly one head. Two PRs that each added "0022" merged cleanly into main
and broke `alembic upgrade head` (fixed by renumbering in S8); this catches
the next one before merge, without a database."""

import re
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND = Path(__file__).resolve().parents[2]
_REVISION = re.compile(r'^revision\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)


def test_every_revision_id_is_unique() -> None:
    seen: dict[str, str] = {}
    for path in sorted((BACKEND / "alembic" / "versions").glob("*.py")):
        match = _REVISION.search(path.read_text(encoding="utf-8"))
        assert match is not None, f"{path.name} declares no revision"
        rev = match.group(1)
        assert rev not in seen, f"revision {rev!r} is declared by {seen.get(rev)} and {path.name}"
        seen[rev] = path.name


def test_there_is_exactly_one_head() -> None:
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))
    assert len(script.get_heads()) == 1, script.get_heads()
