"""Asking for a Report's Financial facts to be stored again, in the transaction that
changed what they are made from."""

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents import DagResolver, RegistryRepository, request_processing
from fdi.modules.facts.stages.facts import FACTS_STAGE
from fdi.modules.facts.stages.fog_reason import FogReasonStage


async def request_facts(
    s: AsyncSession, resolver: DagResolver, *, doc_id: str, requested_by: str,
    correlation_id: str = "",
) -> bool:
    """Queue the step that stores the Report's facts, after an Invitee corrected its
    Company or Fiscal year. Nothing that costs money comes with it, however old the
    Report's results are. False if there are no figures to store yet: they will be stored
    under what the Invitee said, once they are made."""
    registry = RegistryRepository(s)
    await registry.lock_document(doc_id)
    if not (await registry.completed_history(doc_id)).get(FogReasonStage.name):
        return False
    await request_processing(
        s, resolver, doc_id=doc_id, from_stage=FACTS_STAGE, requested_by=requested_by,
        correlation_id=correlation_id)
    return True
