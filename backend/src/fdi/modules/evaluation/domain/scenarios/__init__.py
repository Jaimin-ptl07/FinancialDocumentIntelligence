"""Layer 7: user query simulation and scenario-based agent evaluation.

Realistic user conversations -- single questions, multi-intent requests,
multi-turn threads, ambiguity, out-of-scope asks, adversarial phrasing -- run
through the real Conversations API and scored per turn and per scenario.

    models     the versioned, validated scenario schema and dataset loader
    observe    an API turn (job result + agent run + tasks) as a TurnObservation
    scoring    deterministic per-turn and per-scenario evaluators
    report     aggregation by category / complexity / persona / turn mode,
               failure analysis, report.json
    generate   the exploratory (never gate-eligible) scenario generator

Everything here is pure (`domain` law): no I/O, no clock, deterministic.
The HTTP runner, journal and CLI live in `scripts/eval_user_scenarios.py`.

What this layer REUSES rather than re-implements: numeric / unit / sign /
citation / unanswerable / adversarial scoring is `fdi.modules.evaluation.domain.answer_scoring`
(each gold-bearing turn intent is an S1 `BenchmarkItem` scored by
`score_run`); gold validation is `fdi.modules.evaluation.domain.benchmark`;
latency and spend are `fdi.modules.evaluation.domain.cost`; run-to-run diff
is `fdi.modules.research.domain.report_diff`; the optional judge is
`fdi.modules.evaluation.domain.judge`.
"""
