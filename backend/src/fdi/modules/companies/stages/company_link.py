"""CompanyLinkStage: an effect step (`documents/pipeline/effects.py`) that files the
Report under its Company, from what the issuer stage read. What an Invitee confirmed or
corrected stays as it is, however often this runs (`CompanyRegistry.resolve_report`)."""

from collections.abc import Mapping
from typing import cast

import structlog

from fdi.modules.companies.stages.issuer import ISSUER_STAGE
from fdi.modules.documents import REGISTRY, StageContext, effect_access

log = structlog.get_logger(__name__)

COMPANY_LINK_STAGE = "company_link"


class CompanyLinkStage:
    name = COMPANY_LINK_STAGE
    version = 1
    deps: tuple[str, ...] = (ISSUER_STAGE,)
    effect = True

    async def run(self, ctx: StageContext) -> object:
        # The service names the issuer stage, and so loads this package first.
        from fdi.modules.companies.services.resolution import resolve_and_commit

        access = effect_access(ctx)
        issuer = cast(Mapping[str, object], await ctx.read(ISSUER_STAGE))
        link = await resolve_and_commit(
            session_factory=access.session_factory, store=access.store, doc_id=ctx.doc_id,
            issuer=issuer, check_lease=access.check_lease)
        log.info("company.report_resolved", doc_id=ctx.doc_id, company_id=link.company_id,
                 reason=link.reason)
        return {"schema_version": 1, "company_id": link.company_id,
                "link_status": link.link_status, "reason": link.reason}


REGISTRY.register(CompanyLinkStage())
