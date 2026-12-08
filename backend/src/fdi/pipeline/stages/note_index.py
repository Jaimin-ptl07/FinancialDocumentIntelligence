"""NoteIndexStage: cache the note index as an inspectable artifact.

Currently rebuilt in memory per extraction request. As an artifact it is
cached, diffable and auditable -- and a ref-grammar failure like RITES's 0/30
becomes visible in one file instead of silently degrading retrieval."""

from collections.abc import Mapping
from typing import cast

from fdi.core.fog_build import build_note_index
from fdi.modules.documents.pipeline.registry import REGISTRY
from fdi.modules.documents.pipeline.stage import StageContext


class NoteIndexStage:
    name = "note_index"
    # v3: every region carries its RAW span, what closed it (`bound`) and the
    # refs the bound excluded, and the span is now derived PER REGION.
    # v2: bodies carry `regions` / `duplicate_refs`, and a basis owning several
    # regions is merged rather than overwritten. `stage.version` is part of the
    # artifact key, so a shape change that did not bump it would serve a
    # stale-shaped body from cache.
    version = 3
    deps: tuple[str, ...] = ("ocr", "structure", "basis")

    async def run(self, ctx: StageContext) -> object:
        ocr = cast(Mapping[str, object], await ctx.read("ocr"))
        basis = cast(Mapping[str, object], await ctx.read("basis"))
        return build_note_index(ocr, basis)


REGISTRY.register(NoteIndexStage())
