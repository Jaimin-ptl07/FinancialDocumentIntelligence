"""Score a pipeline's output against the hand-keyed ground-truth corpus.

Reads BOTH output shapes -- today's extraction record (`extractions/{doc_id}/
v2/{hash}.json`) and the Phase 2+ FOG artifact -- so the Phase 6 cutover
comparison is apples to apples on one harness.

    uv run --directory backend python ../scripts/score_pipeline.py \\
        --gt-dir docs/groundtruth --extraction path/to/record.json \\
        --issuer TCS --basis consolidated

Two more inputs, for the Financial fact service (S5): `--reasoning` scores a
`fog_reason` artifact's arbitrated facts, and `--facts` scores what the fact
service stores for the same Report version (`fdi-facts export DOC_ID`). The
projection is lossless exactly when the two print the same table:

    fdi-facts export <doc_id> > facts.json
    ... score_pipeline.py --gt-dir docs/groundtruth --issuer TCS --reasoning fog_reason.json
    ... score_pipeline.py --gt-dir docs/groundtruth --issuer TCS --facts facts.json

An extraction record is ONE statement set, so its basis must be stated (by
`--basis` or by a `basis` key on the record) -- otherwise a consolidated run
would be credited against the standalone ground truth too. `--fog` needs no
flag: the FOG is keyed by basis and the region is selected per ground-truth
file.

`--unlabelled-as BASIS` scores ground truth keyed `unknown` (REMC: its one
statement set names no basis) against what the pipeline stored under BASIS.
`--detail` also lists every wrong and missed tag with both numbers.

Exit code is always 0: this is a measurement tool, not a gate. The number it
prints is the gate.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from fdi.modules.evaluation.domain.scoring import (
    GroundTruth,
    Score,
    facts_from_fog,
    parse_groundtruth,
    score_document,
)


def facts_from_extraction(record: Mapping[str, object]) -> dict[str, object]:
    """tag -> value out of an extraction record, skipping nulls and untagged
    fields. A null value means ABSENT; collapsing it to 0.0 would turn every
    missed field into a wrong one and destroy the precision signal."""
    out: dict[str, object] = {}
    fields = record.get("fields") if isinstance(record, Mapping) else None
    for field in fields if isinstance(fields, list) else []:
        if not isinstance(field, Mapping):
            continue
        tag = field.get("tag")
        value = field.get("value")
        if isinstance(tag, str) and tag and value is not None:
            out[tag] = value
    return out


def facts_from_reasoning(reasoning: Mapping[str, object], *, basis: str) -> dict[str, object]:
    """tag -> current value out of a `fog_reason` artifact's arbitrated facts
    for one basis -- the artifact side of the S5 lossless check."""
    bases = reasoning.get("bases") if isinstance(reasoning, Mapping) else None
    region = bases.get(basis) if isinstance(bases, Mapping) else None
    facts = region.get("facts") if isinstance(region, Mapping) else None
    if not isinstance(facts, Mapping):
        return {}
    return {
        str(tag): {"current": value, "prior": None}
        for tag, value in facts.items()
        if isinstance(value, int | float) and not isinstance(value, bool)
    }


def facts_from_service(export: Mapping[str, object], *, basis: str) -> dict[str, object]:
    """tag -> {current, prior} out of `fdi-facts export`, whose values are
    exact decimal strings -- the fact-service side of the S5 lossless check."""
    bases = export.get("bases") if isinstance(export, Mapping) else None
    region = bases.get(basis) if isinstance(bases, Mapping) else None
    out: dict[str, object] = {}
    for tag, cell in (region.items() if isinstance(region, Mapping) else []):
        if not isinstance(cell, Mapping) or cell.get("current") is None:
            continue
        prior = cell.get("prior")
        out[str(tag)] = {
            "current": float(str(cell["current"])),
            "prior": float(str(prior)) if prior is not None else None,
        }
    return out


def report(rows: Sequence[tuple[GroundTruth, Score]]) -> str:
    """A fixed-width table, one row per ground-truth file, plus a total."""
    if not rows:
        return "no ground truth scored"
    lines = [
        f"{'issuer':<8} {'basis':<13} {'statement':<16} "
        f"{'recall':>8} {'prec':>8} {'ok':>4} {'wrong':>6} {'miss':>5} {'fp':>4}",
        "-" * 82,
    ]
    t_correct = t_reported = t_committed = t_wrong = t_missed = t_fp = 0
    for gt, s in rows:
        lines.append(
            f"{gt.issuer:<8} {gt.basis:<13} {gt.statement:<16} "
            f"{s.recall:>7.1%} {s.precision:>7.1%} {s.correct:>4} "
            f"{s.wrong:>6} {s.missed:>5} {s.false_positive:>4}"
        )
        t_correct += s.correct
        t_reported += s.reported
        t_committed += s.committed
        t_wrong += s.wrong
        t_missed += s.missed
        t_fp += s.false_positive
    lines.append("-" * 82)
    recall = t_correct / t_reported if t_reported else 0.0
    precision = t_correct / t_committed if t_committed else 0.0
    lines.append(
        f"{'TOTAL':<8} {'':<13} {'':<16} {recall:>7.1%} {precision:>7.1%} "
        f"{t_correct:>4} {t_wrong:>6} {t_missed:>5} {t_fp:>4}"
    )
    return "\n".join(lines)


def extraction_basis(record: Mapping[str, object], override: str | None) -> str | None:
    """Which basis an extraction record speaks for, or None if it cannot say.

    An extraction record is ONE statement set. Scoring it against every ground
    truth in the directory credits a consolidated run against the standalone
    truth as well, and prints the result under a row labelled `standalone` --
    a number that does not respect its own label. `--basis` wins; otherwise the
    record must declare it. Unknown is unknown: guessing here would put a lie in
    the baseline the whole project is gated on."""
    if override:
        return override
    declared = record.get("basis") if isinstance(record, Mapping) else None
    return declared if isinstance(declared, str) and declared else None


def details(gt: GroundTruth, produced: Mapping[str, object], *, tolerance: float = 0.01
            ) -> list[str]:
    """One line per ground-truth tag the table counts as wrong or missed. A
    value that is there but is not a number (a string) scores as missed; it is
    printed as it was read, so it is not mistaken for silence."""
    lines: list[str] = []
    for tag, expected in gt.values.items():
        raw = produced.get(tag)
        current = raw.get("current") if isinstance(raw, Mapping) else raw
        number = isinstance(current, int | float) and not isinstance(current, bool)
        if number and abs(float(current) - expected) <= tolerance:  # type: ignore[arg-type]
            continue
        lines.append(f"{'WRONG ' if number else 'MISSED'} {gt.issuer} {gt.basis} "
                     f"{gt.statement} {tag}: expected {expected}, got {current!r}")
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gt-dir", required=True, type=Path)
    parser.add_argument("--extraction", type=Path, help="an extraction record JSON")
    parser.add_argument("--fog", type=Path, help="a FOG artifact JSON")
    parser.add_argument("--reasoning", type=Path, help="a fog_reason artifact JSON")
    parser.add_argument(
        "--facts", type=Path, help="a Financial fact service export (fdi-facts export)"
    )
    parser.add_argument("--issuer", help="score only this issuer")
    parser.add_argument(
        "--basis",
        help="the basis --extraction was produced for; required unless the "
             "record carries a `basis` key. --fog needs no flag: facts_from_fog "
             "selects the region per ground-truth file.",
    )
    parser.add_argument(
        "--unlabelled-as", metavar="BASIS",
        help="score ground truth keyed `unknown` against this basis",
    )
    parser.add_argument("--detail", action="store_true",
                        help="list every wrong and missed tag")
    args = parser.parse_args()

    # Read and parse ONCE, outside the loop: the previous version re-read and
    # re-parsed the same file for every ground-truth row it scored.
    produced_facts: dict[str, object] = {}
    record_basis: str | None = None
    fog: Mapping[str, object] | None = None
    reasoning: Mapping[str, object] | None = None
    service: Mapping[str, object] | None = None
    if args.extraction is not None:
        record = json.loads(args.extraction.read_text(encoding="utf-8"))
        produced_facts = facts_from_extraction(record)
        record_basis = extraction_basis(record, args.basis)
        if record_basis is None:
            print(
                "REFUSING to score: --extraction carries no basis and --basis "
                "was not given. Scoring one statement set against both bases' "
                "ground truth produces rows whose numbers do not match their "
                "labels."
            )
            return
    elif args.fog is not None:
        fog = json.loads(args.fog.read_text(encoding="utf-8"))
    elif args.reasoning is not None:
        reasoning = json.loads(args.reasoning.read_text(encoding="utf-8"))
    elif args.facts is not None:
        service = json.loads(args.facts.read_text(encoding="utf-8"))

    rows: list[tuple[GroundTruth, Score]] = []
    notes: list[str] = []
    for path in sorted(args.gt_dir.glob("*.json")):
        gt = parse_groundtruth(json.loads(path.read_text(encoding="utf-8")))
        if gt is None:
            print(f"SKIP malformed {path.name}")
            continue
        if args.issuer and gt.issuer != args.issuer:
            continue
        basis = args.unlabelled_as if gt.basis == "unknown" and args.unlabelled_as else gt.basis
        if record_basis is not None:
            if basis != record_basis:
                continue
            produced: Mapping[str, object] = produced_facts
        elif fog is not None:
            produced = facts_from_fog(fog, basis=basis)
        elif reasoning is not None:
            produced = facts_from_reasoning(reasoning, basis=basis)
        elif service is not None:
            produced = facts_from_service(service, basis=basis)
        else:
            produced = {}
        rows.append((gt, score_document(gt, produced)))
        notes.extend(details(gt, produced))

    print(report(rows))
    if args.detail and notes:
        print("\n".join(notes))


if __name__ == "__main__":
    main()
