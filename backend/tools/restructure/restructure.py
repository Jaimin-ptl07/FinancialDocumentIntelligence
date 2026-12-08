"""Path-map driven move tool for the modular-monolith restructure.

    python tools/restructure/restructure.py apply --only <new-prefix>
    python tools/restructure/restructure.py check [--only <new-prefix>]
    python tools/restructure/restructure.py graph [--uses <module>] [--actual]

`pathmap.toml` holds `[moves]` of `"old.dotted.module" = "new.dotted.module"`.
Rewriting is longest-prefix over the map KEYS only; any dotted token that does
not start with a key (Celery task names such as `fdi.run_stage`, queue names such
as `fdi.agent`) is left alone.

Run from `backend/`. Temporary: deleted in the last restructure task.
"""

from __future__ import annotations

import argparse
import ast
import importlib
import re
import subprocess
import sys
import tomllib
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import libcst as cst

BACKEND = Path(__file__).resolve().parents[2]
DEFAULT_MAP = Path(__file__).resolve().parent / "pathmap.toml"
ROOT_PACKAGE = "fdi"

# Files and directories (relative to backend/) whose references are rewritten.
DEFAULT_ROOTS: tuple[str, ...] = (
    "src",
    "tests",
    "alembic",
    "pyproject.toml",
    "Dockerfile",
    "../docker",
    "../scripts",
    # Generated from the route docstrings, which name modules; the snapshot tests
    # (backend and frontend CI) compare them with the live OpenAPI document.
    "../frontend/lib/api/v1-openapi.json",
    "../frontend/lib/api/v1.d.ts",
    ".importlinter",
)
_TEXT_SUFFIXES = {".py", ".toml", ".yml", ".yaml", ".ini", ".cfg", ".txt", ".md", ".sh"}
_SKIP_DIRS = {"__pycache__", ".venv", "snapshots", "node_modules", ".git", ".mypy_cache"}

# `fdi.a.b` optionally followed by `:attr` / `.attr` (the regex just takes the
# whole dotted run; the key match decides how much of it is a module).
_DOTTED = re.compile(r"(?<![\w.])fdi(?:\.\w+)+")
# `fdi/a/b` inside a path such as `src/fdi/a/b.py` (reported by `check` only).
_SLASHED = re.compile(r"(?<!\w)fdi(?:/\w+)+")


class MoveError(Exception):
    """A move that cannot be performed safely."""


# --------------------------------------------------------------------------- map


def load_moves(path: Path = DEFAULT_MAP) -> dict[str, str]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    moves = data.get("moves", {})
    return {str(k): str(v) for k, v in moves.items()}


def match_key(name: str, moves: Mapping[str, str]) -> str | None:
    """The longest map key that is `name` or a dotted ancestor of it."""
    parts = name.split(".")
    for i in range(len(parts), 0, -1):
        prefix = ".".join(parts[:i])
        if prefix in moves:
            return prefix
    return None


def rewrite_name(name: str, moves: Mapping[str, str]) -> str | None:
    """`name` with its longest matching key replaced, or None if no key matches."""
    key = match_key(name, moves)
    if key is None:
        return None
    return moves[key] + name[len(key) :]


def rewrite_text(text: str, moves: Mapping[str, str]) -> str:
    """Rule 3: rewrite every `fdi.x.y` token whose module prefix is a key."""

    def sub(m: re.Match[str]) -> str:
        return rewrite_name(m.group(0), moves) or m.group(0)

    return _DOTTED.sub(sub, text)


# ----------------------------------------------------------------------- libcst


def _dotted(node: cst.BaseExpression | None) -> str | None:
    """`a.b.c` for a pure Name/Attribute chain, else None."""
    if isinstance(node, cst.Name):
        return node.value
    if isinstance(node, cst.Attribute) and isinstance(node.attr, cst.Name):
        head = _dotted(node.value)
        return None if head is None else f"{head}.{node.attr.value}"
    return None


def _expr(name: str) -> cst.Name | cst.Attribute:
    node = cst.parse_expression(name)
    assert isinstance(node, cst.Name | cst.Attribute)
    return node


class _Rewriter(cst.CSTTransformer):
    def __init__(self, moves: Mapping[str, str]) -> None:
        super().__init__()
        self.moves = moves
        self._attr_new: dict[int, str] = {}

    # rule 1: `import a.b.c [as x]` ------------------------------------------
    def visit_Import(self, node: cst.Import) -> bool:
        return False

    def leave_Import(self, original_node: cst.Import, updated_node: cst.Import) -> cst.Import:
        names = []
        for alias in original_node.names:
            new = rewrite_name(_dotted(alias.name) or "", self.moves)
            names.append(alias.with_changes(name=_expr(new)) if new else alias)
        return updated_node.with_changes(names=names)

    # rules 1 and 2: `from a.b import ...` -----------------------------------
    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool:
        return False

    def leave_ImportFrom(
        self, original_node: cst.ImportFrom, updated_node: cst.ImportFrom
    ) -> cst.ImportFrom | cst.FlattenSentinel[cst.ImportFrom]:
        module = _dotted(original_node.module)
        if original_node.relative or module is None:
            return updated_node
        key_m = match_key(module, self.moves)
        new_module = rewrite_name(module, self.moves) or module
        names = original_node.names
        stay: list[cst.ImportAlias] = []
        moved: list[tuple[str, cst.ImportAlias]] = []
        if isinstance(names, cst.ImportStar):
            stay = []
        else:
            for alias in names:
                assert isinstance(alias.name, cst.Name)
                key_f = match_key(f"{module}.{alias.name.value}", self.moves)
                if key_f is not None and (key_m is None or len(key_f) > len(key_m)):
                    moved.append((alias.name.value, alias))
                else:
                    stay.append(alias)
        if not moved:
            if key_m is None:
                return updated_node
            return updated_node.with_changes(module=_expr(new_module))

        out: list[cst.ImportFrom] = []
        if stay:
            if original_node.lpar is None:
                stay[-1] = stay[-1].with_changes(comma=cst.MaybeSentinel.DEFAULT)
            out.append(updated_node.with_changes(module=_expr(new_module), names=stay))
        grouped: dict[str, list[cst.ImportAlias]] = defaultdict(list)
        for old_leaf, alias in moved:
            new_full = rewrite_name(f"{module}.{old_leaf}", self.moves)
            assert new_full is not None
            parent, _, leaf = new_full.rpartition(".")
            if not parent:
                raise MoveError(f"cannot express a top-level module move for {new_full!r}")
            asname = alias.asname
            if asname is None and leaf != old_leaf:
                asname = cst.AsName(name=cst.Name(old_leaf))
            grouped[parent].append(cst.ImportAlias(name=cst.Name(leaf), asname=asname))
        for parent, aliases in grouped.items():
            aliases = [a.with_changes(comma=cst.MaybeSentinel.DEFAULT) for a in aliases]
            for i in range(len(aliases) - 1):
                comma = cst.Comma(whitespace_after=cst.SimpleWhitespace(" "))
                aliases[i] = aliases[i].with_changes(comma=comma)
            out.append(cst.ImportFrom(module=_expr(parent), names=aliases))
        return cst.FlattenSentinel(out)

    def leave_SimpleStatementLine(
        self, original_node: cst.SimpleStatementLine, updated_node: cst.SimpleStatementLine
    ) -> cst.SimpleStatementLine | cst.FlattenSentinel[cst.SimpleStatementLine]:
        """Put the statements a split `from` import produced on their own lines."""
        if len(original_node.body) != 1 or len(updated_node.body) < 2:
            return updated_node
        last = len(updated_node.body) - 1
        lines = []
        for i, small in enumerate(updated_node.body):
            lines.append(
                updated_node.with_changes(
                    body=[small.with_changes(semicolon=cst.MaybeSentinel.DEFAULT)],
                    leading_lines=updated_node.leading_lines if i == 0 else [],
                    trailing_whitespace=(
                        updated_node.trailing_whitespace if i == last else cst.TrailingWhitespace()
                    ),
                )
            )
        return cst.FlattenSentinel(lines)

    # attribute chains `fdi.a.b.f()` after a plain `import fdi.a.b` ---------
    def visit_Attribute(self, node: cst.Attribute) -> bool:
        name = _dotted(node)
        if name is None:
            return True
        new = rewrite_name(name, self.moves)
        if new is None:
            return True
        self._attr_new[id(node)] = new
        return False

    def leave_Attribute(
        self, original_node: cst.Attribute, updated_node: cst.Attribute
    ) -> cst.BaseExpression:
        new = self._attr_new.pop(id(original_node), None)
        if new is None:
            return updated_node
        return _expr(new).with_changes(lpar=updated_node.lpar, rpar=updated_node.rpar)

    # rule 3 inside Python: strings, docstrings, comments --------------------
    def leave_SimpleString(
        self, original_node: cst.SimpleString, updated_node: cst.SimpleString
    ) -> cst.SimpleString:
        return updated_node.with_changes(value=rewrite_text(updated_node.value, self.moves))

    def leave_FormattedStringText(
        self, original_node: cst.FormattedStringText, updated_node: cst.FormattedStringText
    ) -> cst.FormattedStringText:
        return updated_node.with_changes(value=rewrite_text(updated_node.value, self.moves))

    def leave_Comment(self, original_node: cst.Comment, updated_node: cst.Comment) -> cst.Comment:
        return updated_node.with_changes(value=rewrite_text(updated_node.value, self.moves))


def rewrite_python(source: str, moves: Mapping[str, str]) -> str:
    return cst.parse_module(source).visit(_Rewriter(moves)).code


# ------------------------------------------------------------------------ files


def iter_files(base: Path, roots: Sequence[str]) -> Iterator[Path]:
    for root in roots:
        path = (base / root).resolve()
        if path.is_file():
            yield path
        elif path.is_dir():
            for p in sorted(path.rglob("*")):
                rel_parts = set(p.relative_to(path).parts)
                if p.is_file() and p.suffix in _TEXT_SUFFIXES and not rel_parts & _SKIP_DIRS:
                    yield p


def _read(path: Path) -> str | None:
    try:
        with path.open(encoding="utf-8", newline="") as f:
            return f.read()
    except UnicodeDecodeError:
        return None


def rewrite_tree(
    moves: Mapping[str, str], base: Path, roots: Sequence[str] = DEFAULT_ROOTS
) -> list[Path]:
    """Rewrite every reference under `roots`; return the files that changed."""
    changed: list[Path] = []
    for path in iter_files(base, roots):
        text = _read(path)
        if text is None:
            continue
        try:
            new = rewrite_python(text, moves) if path.suffix == ".py" else rewrite_text(text, moves)
        except cst.ParserSyntaxError as exc:
            raise MoveError(f"cannot parse {path}: {exc}") from exc
        if new != text:
            with path.open("w", encoding="utf-8", newline="") as f:
                f.write(new)
            changed.append(path)
    return changed


@dataclass(frozen=True)
class Hit:
    path: str
    token: str


def check(moves: Mapping[str, str], base: Path, roots: Sequence[str] = DEFAULT_ROOTS) -> list[Hit]:
    """Every file that still references an old path from `moves`."""
    hits: list[Hit] = []
    for path in iter_files(base, roots):
        text = _read(path)
        if text is None:
            continue
        rel = (
            path.relative_to(base.resolve()).as_posix()
            if path.is_relative_to(base.resolve())
            else path.as_posix()
        )
        seen: set[str] = set()
        for m in _DOTTED.finditer(text):
            key = match_key(m.group(0), moves)
            if key is not None and key not in seen:
                seen.add(key)
                hits.append(Hit(rel, key))
        for m in _SLASHED.finditer(text):
            key = match_key(m.group(0).replace("/", "."), moves)
            if key is not None:
                token = key.replace(".", "/")
                if token not in seen:
                    seen.add(token)
                    hits.append(Hit(rel, token))
    return hits


# ------------------------------------------------------------------------ moves


def select(moves: Mapping[str, str], prefix: str) -> dict[str, str]:
    return {k: v for k, v in moves.items() if v == prefix or v.startswith(prefix + ".")}


def _source(base: Path, dotted: str) -> tuple[str, Path] | None:
    rel = Path("src", *dotted.split("."))
    if (base / rel).is_dir():
        return "dir", rel
    if (base / rel.with_suffix(".py")).is_file():
        return "file", rel.with_suffix(".py")
    return None


def _git(base: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=base, check=True)


def _ensure_packages(base: Path, parent: Path) -> None:
    """mkdir `parent` (relative to base) and give each new level an `__init__.py`."""
    created: list[Path] = []
    chain = [parent, *parent.parents]
    for directory in reversed(chain):
        if directory == Path(".") or len(directory.parts) < 2:  # src, src/fdi
            continue
        full = base / directory
        full.mkdir(exist_ok=True)
        init = full / "__init__.py"
        if not init.exists():
            init.write_text("", encoding="utf-8")
            created.append(directory / "__init__.py")
    if created:
        _git(base, "add", *(p.as_posix() for p in created))


def apply(
    moves: Mapping[str, str],
    prefix: str,
    base: Path = BACKEND,
    roots: Sequence[str] = DEFAULT_ROOTS,
) -> list[Path]:
    """`git mv` every entry whose new path is under `prefix`, then rewrite references."""
    sel = select(moves, prefix)
    if not sel:
        raise MoveError(f"no map entry has a new path under {prefix!r}")

    # A package whose children move separately must move in the same run.
    for key in sel:
        for other in moves:
            if other not in sel and other.startswith(key + ".") and _source(base, other):
                raise MoveError(f"{other!r} is nested under {key!r} but is not selected")

    plan: list[tuple[str, Path, Path]] = []
    targets: set[Path] = set()
    for key in sorted(sel, key=lambda k: (-k.count("."), k)):
        new = sel[key]
        src = _source(base, key)
        if src is None:
            if _source(base, new):
                continue  # already moved by an earlier run
            raise MoveError(f"source for {key!r} not found under src/")
        kind, from_rel = src
        to_rel = Path("src", *new.split("."))
        if kind == "file":
            to_rel = to_rel.with_suffix(".py")
        if (base / to_rel).exists() or to_rel in targets:
            raise MoveError(f"target for {key!r} already exists: {to_rel.as_posix()}")
        targets.add(to_rel)
        plan.append((kind, from_rel, to_rel))

    for _kind, from_rel, to_rel in plan:
        _ensure_packages(base, to_rel.parent)
        _git(base, "mv", from_rel.as_posix(), to_rel.as_posix())
    return rewrite_tree(sel, base, roots)


# ------------------------------------------------------------------------ graph


def _virtual(name: str, moves: Mapping[str, str], actual: bool) -> str:
    return name if actual else (rewrite_name(name, moves) or name)


def graph_edges(
    src: Path, root: str, moves: Mapping[str, str], *, actual: bool
) -> set[tuple[str, str]]:
    """Module import edges, run through the map unless `actual` (raw current tree)."""
    import grimp

    sys.path.insert(0, str(src))
    try:
        for name in [n for n in sys.modules if n == root or n.startswith(root + ".")]:
            del sys.modules[name]
        importlib.invalidate_caches()
        graph = grimp.build_graph(root, cache_dir=None)
    finally:
        sys.path.remove(str(src))
        for name in [n for n in sys.modules if n == root or n.startswith(root + ".")]:
            del sys.modules[name]
    edges: set[tuple[str, str]] = set()
    for module in graph.modules:
        for imported in graph.find_modules_directly_imported_by(module):
            a, b = _virtual(module, moves, actual), _virtual(imported, moves, actual)
            if a != b:
                edges.add((a, b))
    return edges


def _module_name(src: Path, path: Path) -> str:
    parts = list(path.relative_to(src).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def module_uses(
    src: Path, root: str, moves: Mapping[str, str], target: str, *, actual: bool
) -> dict[str, set[str]]:
    """Which names each module imports from `target` (`(module)` = the module itself)."""
    files = sorted((src / root).rglob("*.py"))
    known = {_module_name(src, p) for p in files}
    uses: dict[str, set[str]] = defaultdict(set)
    for path in files:
        importer = _module_name(src, path)
        package = importer if path.name == "__init__.py" else importer.rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            hits: list[tuple[str, str]] = []  # (imported module, name)
            if isinstance(node, ast.Import):
                hits = [(a.name, "(module)") for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if node.level:
                    base_parts = package.split(".")[: len(package.split(".")) - node.level + 1]
                    module = ".".join([*base_parts, *([module] if module else [])])
                for alias in node.names:
                    full = f"{module}.{alias.name}"
                    hits.append((full, "(module)") if full in known else (module, alias.name))
            for module, name in hits:
                if _virtual(module, moves, actual) == target:
                    uses[_virtual(importer, moves, actual)].add(name)
    return dict(uses)


# -------------------------------------------------------------------------- cli


def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    parser.add_argument("--map", type=Path, default=DEFAULT_MAP, help="path map (TOML)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_apply = sub.add_parser("apply", help="git mv entries under a new-path prefix, rewrite refs")
    p_apply.add_argument("--only", required=True, metavar="PREFIX")
    p_check = sub.add_parser("check", help="fail if an old path is still referenced")
    p_check.add_argument("--only", metavar="PREFIX", help="restrict to entries under this prefix")
    p_graph = sub.add_parser("graph", help="module import edges (the map applied virtually)")
    p_graph.add_argument("--uses", metavar="MODULE", help="names other modules import from it")
    p_graph.add_argument("--actual", action="store_true", help="raw current tree, no map")
    args = parser.parse_args(argv)
    moves = load_moves(args.map)

    if args.cmd == "apply":
        try:
            changed = apply(moves, args.only)
        except MoveError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"moved entries under {args.only}; rewrote {len(changed)} file(s)")
        return 0
    if args.cmd == "check":
        scoped = select(moves, args.only) if args.only else moves
        hits = check(scoped, BACKEND)
        for hit in hits:
            print(f"{hit.path}: {hit.token}")
        print(f"{len(hits)} leftover reference(s)")
        return 1 if hits else 0
    src = BACKEND / "src"
    if args.uses:
        for importer, names in sorted(
            module_uses(src, ROOT_PACKAGE, moves, args.uses, actual=args.actual).items()
        ):
            print(f"{importer}: {', '.join(sorted(names))}")
        return 0
    for a, b in sorted(graph_edges(src, ROOT_PACKAGE, moves, actual=args.actual)):
        print(f"{a} -> {b}")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
