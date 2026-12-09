"""Context provenance (LLM observability O2, spec §5.3): which Evidence and
Reports a tool call or a retrieval put in front of the model, as bounded
identifier lists on its span -- never the text."""

from collections.abc import Iterator

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fdi.modules.agents.domain.claims import Check, CheckResult, Claim, ClaimKind, ClaimStatus
from fdi.modules.agents.domain.responses import TOOL_RESULT_MAX_CHARS
from fdi.modules.agents.tools.registry import tool_provenance
from fdi.modules.facts.domain.evidence import Evidence, EvidenceKind, ReportMeta
from fdi.modules.research.supervisor.verification import verification_attributes
from fdi.modules.retrieval.services.evidence import top_pages
from fdi.observability import tracing


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    tracing.reset_tracing()
    tracing.configure_tracing(service="test", sample_ratio=1.0, exporter=exporter)
    yield exporter
    tracing.reset_tracing()


def test_tool_span_provenance_is_capped_at_50(spans) -> None:
    ids = [f"doc{i % 3}:passage:{i}" for i in range(120)]
    with tracing.span("agent.tool", tool_provenance({"evidence": ids}, ids)):
        pass
    (span,) = spans.get_finished_spans()
    attrs = span.attributes or {}
    assert list(attrs["fdi.evidence_ids"]) == ids[:50]  # type: ignore[call-overload]
    assert list(attrs["fdi.doc_ids"]) == ["doc0", "doc1", "doc2"]  # type: ignore[call-overload]
    assert attrs["fdi.result_truncated"] is False


def test_a_cut_result_says_so_and_counts_what_the_model_saw() -> None:
    big = {"text": "x" * (TOOL_RESULT_MAX_CHARS + 10)}
    p = tool_provenance(big, [])
    assert p["fdi.result_truncated"] is True
    assert int(p["fdi.result_chars"]) > TOOL_RESULT_MAX_CHARS  # type: ignore[call-overload]
    assert p["fdi.evidence_ids"] == [] and p["fdi.doc_ids"] == []


def _evidence(doc_key: str | None, page: int | None, n: int) -> Evidence:
    return Evidence(evidence_id=f"d1:passage:{n}", kind=EvidenceKind.PASSAGE,
                    report=ReportMeta(doc_id="d1", doc_key=doc_key), content="text",
                    page=page)


def test_top_pages_are_distinct_ranked_and_bounded() -> None:
    found = [_evidence("ACME-FY26", 12, 1), _evidence("ACME-FY26", 12, 2),
             _evidence(None, 3, 3), _evidence("ACME-FY26", None, 4),
             *(_evidence("ACME-FY26", p, 10 + p) for p in range(20, 40))]
    pages = top_pages(found)
    assert pages[:2] == ["ACME-FY26:12", "d1:3"]
    assert len(pages) == 10


def test_verification_attributes_count_by_status_and_name_failed_checks() -> None:
    def claim(status: ClaimStatus, *failed: Check) -> Claim:
        return Claim(claim_id=status.value, text="t", kind=ClaimKind.FIGURE, status=status,
                     checks=tuple(CheckResult(c, False) for c in failed)
                     + (CheckResult(Check.COMPANY, True),))

    attrs = verification_attributes([
        claim(ClaimStatus.VERIFIED), claim(ClaimStatus.CONTRADICTED, Check.VALUE),
        claim(ClaimStatus.UNSUPPORTED, Check.BASIS, Check.VALUE)])
    assert attrs == {"fdi.claims.checked": 3, "fdi.claims.verified": 1,
                     "fdi.claims.unsupported": 1, "fdi.claims.contradicted": 1,
                     "fdi.claims.inconclusive": 0, "fdi.claims.failed_checks": ["basis", "value"]}
