"""NormalizeStage: a DERIVED stage that maps the OCR artifact into the unified
schema. Auto-chains off OcrStage via `deps=("ocr",)`.

# version=2: Phase 1 re-roles table-cell paragraphs (Role.TABLE_CELL, from
# `tables[].cells[].elements`) instead of their Azure-derived role, as
# schema_version 2. Blocks stay 1:1 with `ocr["paragraphs"]`.
# version=3: Phase 2 adds `source_index` (the block's own `ocr["paragraphs"]`
# enumerate position) to every emitted block, as schema_version 3."""

from collections.abc import Mapping
from typing import cast

from fdi.modules.documents.domain.unified import normalize_document
from fdi.modules.documents.pipeline.registry import REGISTRY
from fdi.modules.documents.pipeline.stage import StageContext


class NormalizeStage:
    name = "normalize"
    version = 3
    deps: tuple[str, ...] = ("ocr",)

    async def run(self, ctx: StageContext) -> object:
        ocr = await ctx.read("ocr")
        return normalize_document(cast(Mapping[str, object], ocr))


REGISTRY.register(NormalizeStage())
