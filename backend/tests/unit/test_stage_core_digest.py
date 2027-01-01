"""A stage's artifact key must move when the code that BUILDS the artifact
moves.

`run.py` composes input_hash from declared deps, `Stage.version` and
`key_material`. None of those sees the CODE -- yet the code is where every
artifact body is actually computed. So editing a pure function to fix a wrong
number leaves the key identical, and every document already processed keeps
serving the wrong number forever. The fix is invisible in exactly the corpus
that motivated it.

This is not hypothetical: two commits on this branch changed `fdi.core`
artifact bodies with no version bump, and a third changed a body from the STAGE
module -- which the first version of this guard, scoped to `fdi.core` alone,
would have waved through.

The guard is a recorded digest over each stage's own module plus its transitive
`fdi.core` closure. Touch either and this test fails, telling you to bump the
version and record the new digest. It cannot know whether your edit changed the
output, so it asks rather than guesses -- a cosmetic docstring edit is a
one-line digest update, and a real change is a version bump. Both are
deliberate, which is the entire point.
"""

import ast
import hashlib
import importlib
import inspect
import pathlib

import pytest

import fdi.workers.composition  # noqa: F401 - registers every module's stages
from fdi.modules.documents import REGISTRY

# stage name -> (version, digest of its fdi.core closure)
#
# To update: run this test, read the reported digest, decide whether the edit
# changes any artifact BODY. If it does, bump the stage's `version` too.
# Baselined against the code that produced the verified end-to-end TCS run
# (consolidated: assets 4/7, equity 3/3, liabilities 6/6, P&L 9/11, precision
# 100% throughout), so these digests pin a MEASURED state, not merely a
# current one.
#
# statement_index, note_index and fog_objects have DIFFERENT digests over the
# SAME fdi.core closure -- all three are built from fdi.modules.facts.domain.fog.build, and
# each contributes its own stage module. An edit to fog_build still moves all
# three at once, which is the load-bearing part: it must be considered against
# every stage that reads it, not only the one being worked on.
EXPECTED: dict[str, tuple[int, str]] = {
    # v11 (#66): a statement face is bounded by its statement -- the P&L's
    # "PROFIT BEFORE TAX" had resolved to the cash-flow CFPBT.
    # #102 (LLM observability O1) named the unchanged system prompt as
    # `MAP_PROMPT` and records failed calls; the body is unchanged.
    # #103 (O2) added `CallMeta.json_reply`, which only marks the call's
    # trace span; the body is unchanged.
    # registry R1 (#117) added ModelChoice / CallMeta.model; metadata only,
    # body unchanged.
    # registry R2 (#118) sends the pinned `fog_mapping` prompt and model and
    # keys on them off-seed; the seeded prompt is MAP_PROMPT's own text, so
    # the body is unchanged.
    # R3.3 (the modular-monolith restructure) added the module's `PROMPTS` tuple for the
    # composed prompt catalogue; a constant no stage reads, body unchanged.
    # R3.8 (the restructure) moved `json_object` and `require_meta` into
    # fdi.shared.llm.call unchanged; fog_mapping calls neither, body unchanged.
    # the restructure moved fdi.core.{hashing,serialization,numbers,quantity,
    # reporting_unit,facts,llm_call,pricing} to fdi.shared and rewrote the imports of
    # the modules that use them; they leave this fdi.core closure and the import lines
    # moved, so every digest below was re-recorded. No body changed, no version bumped.
    # the restructure moved the registry into fdi.modules.llmops: the stage's
    # TYPE_CHECKING import of PinnedVersions now names `fdi.modules.llmops`. Import line
    # only, body unchanged, no version bumped.
    # the restructure moved the stage framework and documents' fdi.core files into
    # fdi.modules.documents: each stage's imports now name `fdi.modules.documents`
    # (StageContext, REGISTRY), and the basis rules live in fdi.modules.documents.domain.
    # The closure follows the modules' `domain` packages (the old fdi.core's home), so
    # basis stays inside it. Every digest below was re-recorded; import lines and
    # module names only, no body changed, no version bumped.
    # the restructure moved these five stages and their fdi.core closure into
    # fdi.modules.facts (stages/ and domain/, path map [moves]). Each closure is the
    # same set of files under the map (core.fog -> facts.domain.fog.objects, ...), and
    # with import statements dropped every file is identical except docstrings and
    # comments the codemod repointed at the new module paths (one wrapped). Every
    # digest below was re-recorded; no body changed, no version bumped.
    # the restructure moved extraction into fdi.modules.extraction; the codemod
    # repointed three docstrings in these closures at the new paths (documents'
    # basis.py, facts' factsheet.py and the fog_mapping stage). Docstrings only: every
    # digest below was re-recorded, no body changed, no version bumped.
    # the restructure's docs sweep repointed docstrings and comments in these
    # closures from the old `fdi.core`/`pipeline`/`platform` names to the current
    # paths (e.g. "Pure (`domain` law)", `documents/domain/basis.py`). The ASTs with
    # docstrings stripped are identical: every digest below was re-recorded, no body
    # changed, no version bumped.
    # RF.1 (the restructure's final review) repointed the stage's module docstring at
    # the extractor submodule that holds `_record_llm_usage` (`...extractor.prompting`).
    # Docstring only: re-recorded, no body changed, no version bumped.
    # v12 (#66 follow-up, F-FA-2): "Non Current" names read as non-current,
    # a derived concept's declared "as reported" twin takes its hit (INVT),
    # and a "Basic and diluted" EPS row maps to EPSD as well as EPSB.
    # E2 (#221): a failed call is tried again or named in `gaps`. Without one the body is
    # byte-identical (hashes of the release before: facts/test_fog_mapping_answers.py), and
    # a stored body with failures is filled by a Retry, not by a new version: not bumped.
    # Nor for the question that tells an outage from a gap: no reply to it is in the body.
    # #232: a comment, and the step fails for want of the taxonomy instead of making an
    # empty body. With a taxonomy the body is the same, and an empty one was never stored
    # under the key of a taxonomy (`key_material`): not bumped, here and in fog_reason.
    "fog_mapping": (12, "c770c3246f417499"),
    # S2.2 added `fdi.modules.documents.domain.basis.bases_present` and #57 widened the basis
    # anchors (BasisStage v2). These stages only call `basis_regions`, which
    # is unchanged; a new basis artifact reaches them through their declared
    # `basis` dep's output hash, so their digests moved and no version did.
    # S5 moved the printed-amount grammar into one helper shared by
    # `parse_amount` and the new `parse_decimal`, and the face parser's
    # header/amount-column logic into helpers `printed_amounts` reuses.
    # Bodies unchanged -- MEASURED on both TCS Reports' OCR (881 tables,
    # 37,822 cells): every FaceRow and every parsed amount identical -- so
    # these three digests moved and no version did.
    # F-FA-1 (RIL subsidiary faces): `build_statement_index` excludes a face
    # headed by another entity and reads a face split over several tables
    # whole (`face_group`); `face_line_items` reads every part. statement_index
    # v5 and fog_objects v7 bodies change; `build_note_index` is untouched, so
    # note_index's digest moved and its version did not.
    "fog_objects": (7, "cabf981bdcb3e6af"),
    # #62 retired the factsheet: `factsheet.py` keeps only `rows_from_schema`
    # (its AST and its two helpers' unchanged), so derivation, ratios and
    # fog.formula left this closure; every other file in it is byte-identical.
    # No body changed, no version bumped.
    "fog_reason": (5, "0751ed345c704f75"),  # v5: not_reported, not_answered filled (#67)
    "note_index": (3, "fcdaf1fe3166a730"),
    "statement_index": (5, "884c02b9277497e4"),
}


def _is_core(name: str) -> bool:
    """`fdi.core` and its successors, the modules' pure `domain` packages: the
    modular-monolith restructure moves the old `fdi.core` files there, and the
    code that computes an artifact body must stay inside the guard."""
    parts = name.split(".")
    return name.startswith("fdi.core.") or (
        len(parts) > 4 and parts[:2] == ["fdi", "modules"] and parts[3] == "domain")


def _core_closure(module_name: str) -> set[str]:
    """The STAGE module plus every `fdi.core` module it reaches by import.

    Transitive, because the boundary that matters is the code that runs, not
    the code that is named: `fog_build` imports `statements`, and a wrong row
    index in `statements` reaches the artifact just as directly.

    The stage module ITSELF is included, and that is not incidental. This guard
    was first written over `fdi.core` alone, on the reasoning that `fdi.core`
    is where artifact bodies are computed. It is not the only place: the stage
    assembles the body it returns. `fog_mapping`'s stage dropped each unmapped
    row's `line_item` when serialising, and adding it back changed the artifact
    for every document -- a body change this guard would have waved through."""
    seen: set[str] = {module_name}
    queue = [module_name]
    while queue:
        current = queue.pop()
        try:
            source = inspect.getsource(importlib.import_module(current))
        except (OSError, TypeError, ImportError):  # pragma: no cover
            continue
        for node in ast.walk(ast.parse(source)):
            names: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                names.append(node.module)
            elif isinstance(node, ast.Import):
                names.extend(a.name for a in node.names)
            for name in names:
                if _is_core(name) and name not in seen:
                    seen.add(name)
                    queue.append(name)
    return seen


def _digest(modules: set[str]) -> str:
    """Stable over module ORDER, sensitive to module CONTENT."""
    h = hashlib.sha256()
    for name in sorted(modules):
        path = pathlib.Path(importlib.import_module(name).__file__ or "")
        # Read bytes and normalise line endings: this repo checks out CRLF on
        # Windows and LF in CI, and a digest that depends on the checkout would
        # fail everywhere for no reason.
        h.update(name.encode())
        h.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:16]


@pytest.mark.parametrize("stage_name", sorted(EXPECTED))
def test_stage_version_is_pinned_to_its_core_digest(stage_name: str) -> None:
    stage = REGISTRY.all()[stage_name]
    expected_version, expected_digest = EXPECTED[stage_name]
    actual = _digest(_core_closure(type(stage).__module__))

    assert stage.version == expected_version, (
        f"{stage_name}.version changed to {stage.version}. Update EXPECTED "
        f"in this file to ({stage.version}, {actual!r})."
    )
    assert actual == expected_digest, (
        f"{stage_name}'s fdi.core closure changed (digest {actual!r}).\n"
        f"If any ARTIFACT BODY changed, bump {type(stage).__name__}.version -- "
        f"otherwise every already-processed document keeps serving the old "
        f"body from cache. Then record ({stage.version}, {actual!r}) here."
    )


def test_every_fog_stage_is_covered() -> None:
    """A new FOG stage must be added to EXPECTED, not silently unguarded."""
    fog_stages = {n for n in REGISTRY.all() if n.startswith(("fog_", "statement_", "note_"))}
    assert fog_stages <= set(EXPECTED), f"unguarded: {sorted(fog_stages - set(EXPECTED))}"
