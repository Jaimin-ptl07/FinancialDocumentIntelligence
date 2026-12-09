"""Research sessions' pure rules (fdi.modules.research.domain.findings, S8): what a Finding is,
its status from its Claims, the idempotency keys of agents' writes, and the
memory a follow-up run in a session starts from."""

from fdi.modules.agents.domain.claims import Claim, ClaimKind, ClaimStatus, claim_body
from fdi.modules.research.domain.findings import (
    FindingStatus,
    FindingType,
    TaskOutput,
    assemble_findings,
    finding_key,
    finding_status,
    result_key,
    session_memory,
)


def _claim(n: str, task: str, *, status: ClaimStatus = ClaimStatus.VERIFIED,
           kind: ClaimKind = ClaimKind.FIGURE, **kw: object) -> Claim:
    return Claim(claim_id=f"{task}.{n}", text=f"claim {n} of {task}", kind=kind,
                 evidence_ids=(f"d:{n}",), status=status, task_id=task, **kw)  # type: ignore[arg-type]


def test_a_finding_is_verified_only_when_every_claim_is() -> None:
    v, u = ClaimStatus.VERIFIED, ClaimStatus.CONTRADICTED
    assert finding_status([_claim("1", "t", status=v)]) is FindingStatus.VERIFIED
    assert finding_status([_claim("1", "t", status=v), _claim("2", "t", status=u)]) \
        is FindingStatus.PARTIALLY_VERIFIED
    assert finding_status([_claim("1", "t", status=u)]) is FindingStatus.NOT_VERIFIED
    assert finding_status([]) is FindingStatus.NOT_VERIFIED


def test_one_finding_per_task_that_concluded_something_in_plan_order() -> None:
    tasks = [TaskOutput("t1", "analytics", "Compute margins", "Margins fell"),
             TaskOutput("t2", "research", "Why did margins fall?"),
             TaskOutput("t3", "research", "Nothing found here")]
    claims = [_claim("1", "t2", kind=ClaimKind.QUALITATIVE),
              _claim("1", "t1", metric="pat_margin", fiscal_year="FY2025-26"),
              _claim("2", "t1", metric="pat_margin", fiscal_year="FY2024-25",
                     status=ClaimStatus.UNSUPPORTED)]
    f1, f2 = assemble_findings("run-1", tasks, claims)
    assert (f1.key, f1.title, f1.description) == ("run:run-1:t1", "Compute margins",
                                                  "Margins fell")
    assert f1.type is FindingType.ANALYSIS and f1.status is FindingStatus.PARTIALLY_VERIFIED
    assert f1.concepts == ("pat_margin",) and f1.fiscal_years == ("FY2024-25", "FY2025-26")
    assert f1.evidence_ids == ("d:1", "d:2")
    assert f2.type is FindingType.EXPLANATION and f2.status is FindingStatus.VERIFIED
    assert [c["claim_id"] for c in f2.claims] == ["t2.1"]


def test_assembling_twice_gives_the_same_keys() -> None:
    tasks = [TaskOutput("t1", "research", "x")]
    claims = [_claim("1", "t1")]
    assert [f.key for f in assemble_findings("r", tasks, claims)] == \
        [f.key for f in assemble_findings("r", tasks, claims)] == [finding_key("r", "t1")]


def test_result_keys_are_stable_and_distinct() -> None:
    assert result_key("r", "pat_margin", "c", "FY2025-26", "consolidated") == \
        result_key("r", "pat_margin", "c", "FY2025-26", "consolidated")
    assert result_key("r", "pat_margin", "c", "FY2025-26", "consolidated") != \
        result_key("r", "pat_margin", "c", "FY2024-25", "consolidated")
    assert len(result_key("x")) == 40


def test_session_memory_is_the_verified_claims_newest_wins_each_once() -> None:
    v = claim_body(_claim("1", "t1", value="10", fiscal_year="FY2025-26"))
    again = dict(v)
    stale = claim_body(_claim("2", "t1", status=ClaimStatus.CONTRADICTED))
    newer = claim_body(_claim("3", "t2", value="12"))
    memory = session_memory([{"claims": [v, stale]}, {"claims": [again, newer]}])
    assert [m["text"] for m in memory] == ["claim 1 of t1", "claim 3 of t2"]
    assert set(memory[0]) == {"text", "kind", "company_id", "concept", "metric",
                              "fiscal_year", "basis", "value", "unit", "evidence_ids"}
    assert len(session_memory([{"claims": [newer, v]}], max_claims=1)) == 1
