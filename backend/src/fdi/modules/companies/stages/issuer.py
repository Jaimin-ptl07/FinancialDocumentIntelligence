"""IssuerStage: a DERIVED stage that identifies which Company issued the
Report, by its CIN. Auto-chains off AstStage + ProvenanceStage via
`deps=("ast", "provenance")`. Pure pass-through onto `fdi.modules.companies.domain.issuer.
identify_issuer`; stages have no Postgres access, so filing the Report under
its Company is `fdi.modules.companies.services.registry.CompanyRegistry.resolve_report`'s job,
run by the `company_link` step once this stage completes."""

from collections.abc import Mapping
from typing import cast

from fdi.modules.companies.domain.issuer import identify_issuer
from fdi.modules.documents import REGISTRY, StageContext

ISSUER_STAGE = "issuer"


class IssuerStage:
    name = ISSUER_STAGE
    # 2: the artifact also carries the Report's Fiscal year and period (S2.2).
    # 3: a Report printing no CIN still lists the company names it mentions
    #    (`name_candidates`), for an Invitee to confirm against (S2.3).
    version = 3
    deps: tuple[str, ...] = ("ast", "provenance")

    async def run(self, ctx: StageContext) -> object:
        ast = cast(Mapping[str, object], await ctx.read("ast"))
        provenance = cast(Mapping[str, object], await ctx.read("provenance"))
        return identify_issuer(ast, provenance)


REGISTRY.register(IssuerStage())
