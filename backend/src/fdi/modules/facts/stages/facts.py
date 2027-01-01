"""FactsStage: an effect step (`documents/pipeline/effects.py`) that stores the Report's
Observations and Financial facts (ADR-0006), once its figures are reasoned over and it is
filed under its Company.

It reads the Company, the Fiscal year and the artifacts from the database itself, not from
what the steps before it returned: an Invitee may have corrected them since."""

from collections.abc import Mapping
from typing import cast

import structlog

from fdi.modules.documents import (
    REGISTRY,
    FailureKind,
    StageContext,
    StepFailure,
    effect_access,
)
from fdi.modules.facts.service import AWAITING_CONFIRMATION, project_document

log = structlog.get_logger(__name__)

FACTS_STAGE = "facts"


class FactsStage:
    name = FACTS_STAGE
    version = 1
    deps: tuple[str, ...] = ("fog_reason", "company_link")
    effect = True

    async def run(self, ctx: StageContext) -> object:
        access = effect_access(ctx)
        schema = ctx.services.get("schema")
        if not isinstance(schema, Mapping) or not schema:
            # Without its formulas the composed sums would be dropped without a word.
            # It was read from the store before the step began, and may be next time.
            raise StepFailure(FailureKind.UNAVAILABLE, "the taxonomy document could not be read")
        outcome = await project_document(
            session_factory=access.session_factory, store=access.store, doc_id=ctx.doc_id,
            formulas_schema=schema,
            standard_schema_path=cast(str, ctx.services["standard_schema_path"]),
            check_lease=access.check_lease)
        log.info("facts.project_done", doc_id=ctx.doc_id, status=outcome.status,
                 reason=outcome.reason, observations=outcome.observations)
        return {"schema_version": 1, "status": outcome.status, "reason": outcome.reason,
                "observations": outcome.observations}

    def gaps(self, body: object) -> Mapping[str, object] | None:
        result = body if isinstance(body, Mapping) else {}
        if result.get("reason") == AWAITING_CONFIRMATION:
            return {"awaiting_confirmation": True}
        return None if result.get("observations") else {"no_figures": True}


REGISTRY.register(FactsStage())
