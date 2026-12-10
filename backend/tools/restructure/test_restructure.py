"""Tests for the path-map move tool. Toy maps only; the real map is Task 3's."""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import restructure as rs  # noqa: E402  (needs the sys.path line above)

MOVES = {
    "fdi.pipeline.agent_runs": "fdi.modules.agents.runtime.runs",
    "fdi.platform.obs.tracing": "fdi.observability.tracing",
}


def py(src: str, moves: dict[str, str] | None = None) -> str:
    return rs.rewrite_python(src, MOVES if moves is None else moves)


def test_rewrites_from_import() -> None:
    assert (
        py("from fdi.pipeline.agent_runs import X\n")
        == "from fdi.modules.agents.runtime.runs import X\n"
    )


def test_rewrites_plain_import_and_attribute_uses() -> None:
    src = "import fdi.pipeline.agent_runs\nfdi.pipeline.agent_runs.go()\n"
    assert py(src) == (
        "import fdi.modules.agents.runtime.runs\nfdi.modules.agents.runtime.runs.go()\n"
    )
    assert py("import fdi.pipeline.agent_runs as ar\n") == (
        "import fdi.modules.agents.runtime.runs as ar\n"
    )


def test_rewrites_from_package_import_submodule() -> None:
    assert py("from fdi.platform.obs import tracing\n") == "from fdi.observability import tracing\n"


def test_renamed_leaf_gets_alias() -> None:
    assert (
        py("from fdi.pipeline import agent_runs\n")
        == "from fdi.modules.agents.runtime import runs as agent_runs\n"
    )
    assert (
        py("from fdi.pipeline import agent_runs as ar\n")
        == "from fdi.modules.agents.runtime import runs as ar\n"
    )


def test_mixed_names_split_into_separate_statements() -> None:
    src = "from fdi.pipeline import other, agent_runs, more\n"
    assert py(src) == (
        "from fdi.pipeline import other, more\n"
        "from fdi.modules.agents.runtime import runs as agent_runs\n"
    )


def test_parenthesised_import_is_preserved_when_nothing_splits() -> None:
    src = "from fdi.pipeline.agent_runs import (\n    A,\n    B,\n)\n"
    assert py(src) == "from fdi.modules.agents.runtime.runs import (\n    A,\n    B,\n)\n"


def test_rewrites_patch_target_string() -> None:
    assert (
        py('patch("fdi.pipeline.agent_runs.now")\n')
        == 'patch("fdi.modules.agents.runtime.runs.now")\n'
    )
    assert py("monkeypatch.setattr('fdi.pipeline.agent_runs.now', f)\n") == (
        "monkeypatch.setattr('fdi.modules.agents.runtime.runs.now', f)\n"
    )


def test_rewrites_colon_attr_and_docstrings_and_comments() -> None:
    src = (
        'x = "fdi.pipeline.agent_runs:main"\n'
        '"""See fdi.pipeline.agent_runs."""\n'
        "# fdi.pipeline.agent_runs\n"
    )
    assert py(src) == (
        'x = "fdi.modules.agents.runtime.runs:main"\n'
        '"""See fdi.modules.agents.runtime.runs."""\n'
        "# fdi.modules.agents.runtime.runs\n"
    )


def test_rewrites_entrypoint_text() -> None:
    text = '[project.scripts]\nfdi-agent = "fdi.pipeline.agent_runs:main"\n'
    assert rs.rewrite_text(text, MOVES) == (
        '[project.scripts]\nfdi-agent = "fdi.modules.agents.runtime.runs:main"\n'
    )
    assert rs.rewrite_text("CMD fdi.platform.obs.tracing.x\n", MOVES) == (
        "CMD fdi.observability.tracing.x\n"
    )


def test_leaves_task_and_queue_names() -> None:
    src = 'a = "fdi.run_stage"\nb = "fdi.agent"\nc = "fdi.run_job"\nd = "fdi.project_facts"\n'
    assert py(src) == src
    text = "queue: fdi.agent\nname=fdi.run_agent\n"
    assert rs.rewrite_text(text, MOVES) == text


def test_leaves_unmapped_and_prefix_lookalikes() -> None:
    src = "from fdi.pipeline.agent_runs_extra import X\nimport fdi.pipeline.other\n"
    assert py(src) == src
    assert rs.rewrite_text("fdi.pipeline.agent_runs_extra\n", MOVES) == (
        "fdi.pipeline.agent_runs_extra\n"
    )


def test_longest_prefix_wins() -> None:
    moves = {**MOVES, "fdi.pipeline": "fdi.x"}
    assert py("from fdi.pipeline.agent_runs import X\n", moves) == (
        "from fdi.modules.agents.runtime.runs import X\n"
    )
    assert py("from fdi.pipeline.other import X\n", moves) == "from fdi.x.other import X\n"
    assert py('"fdi.pipeline.agent_runs.now"\n', moves) == (
        '"fdi.modules.agents.runtime.runs.now"\n'
    )
    assert py('"fdi.pipeline.other.now"\n', moves) == '"fdi.x.other.now"\n'
    # `from fdi.pipeline import agent_runs`: the submodule key is longer than the
    # package key, so it is a submodule move, not a name that rides the package.
    assert py("from fdi.pipeline import agent_runs, other\n", moves) == (
        "from fdi.x import other\nfrom fdi.modules.agents.runtime import runs as agent_runs\n"
    )


def test_package_key_rewrites_names_that_ride_it() -> None:
    moves = {"fdi.pipeline": "fdi.x"}
    assert py("from fdi.pipeline import thing\nimport fdi.pipeline\n", moves) == (
        "from fdi.x import thing\nimport fdi.x\n"
    )


def test_preserves_crlf_and_untouched_source() -> None:
    src = "import os\r\nfrom fdi.pipeline.agent_runs import X\r\n"
    assert py(src) == "import os\r\nfrom fdi.modules.agents.runtime.runs import X\r\n"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")


def test_check_reports_leftover_reference(tmp_path: Path) -> None:
    _write(tmp_path, "src/fdi/a.py", 'X = "fdi.pipeline.agent_runs"\n')
    _write(tmp_path, "src/fdi/b.py", "import os\n")
    _write(tmp_path, "tests/test_a.py", "# clean fdi.run_stage\n")
    hits = rs.check(MOVES, tmp_path, roots=("src", "tests"))
    assert [(h.path, h.token) for h in hits] == [("src/fdi/a.py", "fdi.pipeline.agent_runs")]


def test_check_is_clean_after_rewrite(tmp_path: Path) -> None:
    _write(tmp_path, "src/fdi/a.py", 'X = "fdi.pipeline.agent_runs"\n')
    rs.rewrite_tree(MOVES, tmp_path, roots=("src",))
    assert rs.check(MOVES, tmp_path, roots=("src",)) == []


def test_check_also_flags_slash_paths(tmp_path: Path) -> None:
    _write(tmp_path, "tests/t.py", 'P = "src/fdi/pipeline/agent_runs.py"\n')
    hits = rs.check(MOVES, tmp_path, roots=("tests",))
    assert [h.token for h in hits] == ["fdi/pipeline/agent_runs"]


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True, encoding="utf-8"
    )
    return done.stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    _write(tmp_path, "backend/src/fdi/__init__.py", "")
    _write(tmp_path, "backend/src/fdi/pipeline/__init__.py", "")
    _write(tmp_path, "backend/src/fdi/pipeline/agent_runs.py", "def main() -> None: ...\n")
    _write(tmp_path, "backend/src/fdi/platform/__init__.py", "")
    _write(tmp_path, "backend/src/fdi/platform/obs/__init__.py", "")
    _write(tmp_path, "backend/src/fdi/platform/obs/tracing.py", "X = 1\n")
    _write(tmp_path, "backend/src/fdi/platform/obs/other.py", "Y = 2\n")
    _write(
        tmp_path,
        "backend/src/fdi/user.py",
        "from fdi.pipeline import agent_runs\nfrom fdi.platform.obs import tracing\n",
    )
    _write(tmp_path, "backend/tests/test_user.py", 'T = "fdi.pipeline.agent_runs.main"\n')
    _write(
        tmp_path,
        "backend/pyproject.toml",
        '[project.scripts]\nfdi-agent = "fdi.pipeline.agent_runs:main"\n',
    )
    _write(tmp_path, "docker/compose.yml", "command: python -m fdi.platform.obs.tracing\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "init")
    return tmp_path


def test_apply_moves_files_creates_packages_and_rewrites(repo: Path) -> None:
    backend = repo / "backend"
    rs.apply(MOVES, "fdi.modules", base=backend)
    moved = backend / "src/fdi/modules/agents/runtime/runs.py"
    assert moved.read_text(encoding="utf-8") == "def main() -> None: ...\n"
    assert not (backend / "src/fdi/pipeline/agent_runs.py").exists()
    for pkg in ("modules", "modules/agents", "modules/agents/runtime"):
        assert (backend / "src/fdi" / pkg / "__init__.py").read_text(encoding="utf-8") == ""
    # The other entry's new path is outside the prefix: neither moved nor rewritten.
    assert (backend / "src/fdi/platform/obs/tracing.py").exists()
    assert "fdi.platform.obs import tracing" in (backend / "src/fdi/user.py").read_text(
        encoding="utf-8"
    )
    assert (
        (backend / "src/fdi/user.py")
        .read_text(encoding="utf-8")
        .startswith("from fdi.modules.agents.runtime import runs as agent_runs\n")
    )
    assert 'T = "fdi.modules.agents.runtime.runs.main"' in (
        backend / "tests/test_user.py"
    ).read_text(encoding="utf-8")
    assert "fdi.modules.agents.runtime.runs:main" in (backend / "pyproject.toml").read_text(
        encoding="utf-8"
    )
    # `git mv` was used: the rename is staged, history follows.
    assert "R" in _git(repo, "status", "--short", "--", "backend/src/fdi/modules")[:3] or (
        "renamed" in _git(repo, "status").lower()
    )
    # Second prefix, docker/*.yml is rewritten too.
    rs.apply(MOVES, "fdi.observability", base=backend)
    assert (backend / "src/fdi/observability/tracing.py").read_text(encoding="utf-8") == "X = 1\n"
    assert "fdi.observability.tracing" in (repo / "docker/compose.yml").read_text(encoding="utf-8")
    assert rs.check(MOVES, backend) == []


def test_apply_refuses_when_target_exists(repo: Path) -> None:
    backend = repo / "backend"
    _write(backend, "src/fdi/modules/agents/runtime/runs.py", "")
    with pytest.raises(rs.MoveError):
        rs.apply(MOVES, "fdi.modules", base=backend)


def test_apply_moves_a_package_directory(repo: Path) -> None:
    backend = repo / "backend"
    moves = {"fdi.platform.obs": "fdi.observability"}
    rs.apply(moves, "fdi.observability", base=backend)
    assert (backend / "src/fdi/observability/tracing.py").exists()
    assert (backend / "src/fdi/observability/__init__.py").exists()
    assert not (backend / "src/fdi/platform/obs").exists()
    assert "from fdi.observability import tracing" in (backend / "src/fdi/user.py").read_text(
        encoding="utf-8"
    )


def test_apply_rejects_partially_selected_nesting(repo: Path) -> None:
    backend = repo / "backend"
    moves = {"fdi.platform.obs": "fdi.observability", "fdi.platform.obs.tracing": "fdi.t.tracing"}
    with pytest.raises(rs.MoveError):
        rs.apply(moves, "fdi.observability", base=backend)


def test_graph_applies_map_virtually(repo: Path) -> None:
    backend = repo / "backend"
    _write(backend, "src/fdi/pipeline/uses.py", "from fdi.pipeline import agent_runs\n")
    edges = rs.graph_edges(backend / "src", "fdi", MOVES, actual=False)
    assert ("fdi.pipeline.uses", "fdi.modules.agents.runtime.runs") in edges
    assert ("fdi.user", "fdi.observability.tracing") in edges
    actual = rs.graph_edges(backend / "src", "fdi", MOVES, actual=True)
    assert ("fdi.pipeline.uses", "fdi.pipeline.agent_runs") in actual
    assert ("fdi.user", "fdi.platform.obs.tracing") in actual


def test_uses_lists_imported_names(repo: Path) -> None:
    backend = repo / "backend"
    _write(
        backend,
        "src/fdi/consumer.py",
        "from fdi.platform.obs.other import Y\nfrom fdi.platform.obs import tracing\n"
        "import fdi.platform.obs.tracing\n",
    )
    uses = rs.module_uses(backend / "src", "fdi", MOVES, "fdi.observability.tracing", actual=False)
    assert uses["fdi.user"] == {"(module)"}
    assert uses["fdi.consumer"] == {"(module)"}
    other = rs.module_uses(backend / "src", "fdi", MOVES, "fdi.platform.obs.other", actual=True)
    assert other == {"fdi.consumer": {"Y"}}


def test_default_roots_cover_scripts_and_frontend_snapshots(tmp_path: Path) -> None:
    doc = "Fields match (`fdi.pipeline.agent_runs`) by id."
    _write(tmp_path, "backend/src/fdi/a.py", f'"""{doc}"""\n')
    _write(tmp_path, "scripts/eval.py", "from fdi.pipeline.agent_runs import X\n")
    _write(
        tmp_path,
        "frontend/lib/api/v1-openapi.json",
        '{"description": "' + doc + '\nnext line"}\n',
    )
    _write(tmp_path, "frontend/lib/api/v1.d.ts", f"        * {doc}\n")
    base = tmp_path / "backend"
    assert len(rs.check(MOVES, base)) == 4
    rs.rewrite_tree(MOVES, base)
    new = "`fdi.modules.agents.runtime.runs`"
    assert (tmp_path / "scripts/eval.py").read_text(encoding="utf-8") == (
        "from fdi.modules.agents.runtime.runs import X\n"
    )
    assert new in (tmp_path / "frontend/lib/api/v1-openapi.json").read_text(encoding="utf-8")
    assert new in (tmp_path / "frontend/lib/api/v1.d.ts").read_text(encoding="utf-8")
    # Same rewrite as the backend docstring: the snapshot stays consistent.
    assert new in (base / "src/fdi/a.py").read_text(encoding="utf-8")
    assert rs.check(MOVES, base) == []
