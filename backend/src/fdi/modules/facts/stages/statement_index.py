"""StatementIndexStage: promote face detection from a per-request helper to a
cached, inspectable artifact. Deps `(ocr, structure, basis, issuer)` --
`structure` is depended on so a re-stitch invalidates the index even though the
face is read off `ocr` tables (stitching changes which tables exist downstream,
and a stale index would point at the wrong `table_index`); `issuer` because the
issuer's printed name decides which faces are the Report's own (F-FA-1)."""

from collections.abc import Mapping
from typing import cast

from fdi.modules.documents import REGISTRY, StageContext
from fdi.modules.facts.domain.fog.build import build_statement_index


class StatementIndexStage:
    name = "statement_index"
    # v5: a face headed by another entity is excluded (`foreign`), and a face
    # printed as several tables carries `continuation_indices`.
    # v3: bodies carry `regions` -- every scanned span, the raw basis span it
    # was narrowed from, and how many faces it yielded.
    # v2: bodies carry `discarded`, and a face is chosen once per
    # (basis, statement) across every region. `stage.version` is part of the
    # artifact key, so a shape change must bump it or a stale-shaped body is
    # served from cache.
    version = 5
    deps: tuple[str, ...] = ("ocr", "structure", "basis", "issuer")

    async def run(self, ctx: StageContext) -> object:
        ocr = cast(Mapping[str, object], await ctx.read("ocr"))
        basis = cast(Mapping[str, object], await ctx.read("basis"))
        issuer = await ctx.read("issuer")
        name = issuer.get("issuer_name") if isinstance(issuer, Mapping) else None
        return build_statement_index(
            ocr, basis, issuer_name=name if isinstance(name, str) else ""
        )


REGISTRY.register(StatementIndexStage())
