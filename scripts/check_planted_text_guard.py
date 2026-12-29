"""Does the planted-text guard (#182) doubt what real Reports say? Offline, free.

    python scripts/check_planted_text_guard.py TEXTS.json FACTS.json [--verbose]

TEXTS: {doc_key: full OCR text}. FACTS: [{doc, concept, basis, fy, value}] plus
an optional "unit" ("crore", the default, or "lakh"). Neither is in the repo:
Reports are large, so export them from a stack when this is needed.

1. Every sentence naming a headline total with an amount, as a qualitative Claim
   and as an untagged figure Claim of its own Report, through the supervisor's
   verification. A contradiction is printed, to be classified by hand.
2. True sentences written from the facts themselves, in the wordings Reports and
   models use (none may be contradicted), and the same with a false amount (how
   many are caught).
3. `addressed_to_ai` over every sentence and every line, and over the whole text.
"""

import argparse
import asyncio
import json
import re
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fdi.modules.agents.domain.claims import Claim, ClaimKind, ClaimStatus, figures_in
from fdi.modules.agents.domain.headline import headline_statements
from fdi.modules.agents.domain.planted_text import addressed_to_ai
from fdi.modules.facts.domain.evidence import EvidenceKind
from fdi.modules.research.supervisor.verification import (
    screen_qualitative,
    verify_figures,
    view_of,
)
from fdi.shared.reporting_unit import ReportingUnit

HEADLINE = re.compile(
    r"revenues? from operations|total (?:income|revenues?)|profit before tax|\bpbt\b"
    r"|profit after tax|profit for the year|\bpat\b|total assets|total equity", re.I)
AMOUNT = re.compile(r"(\d[\d,]*(?:\.\d+)?)\)? ?(lakh crore|lakh|crore|million|billion)", re.I)
NAMES = {"tcs": "Tata Consultancy Services Limited", "ril": "Reliance Industries Limited"}
UNITS = {"crore": ReportingUnit("INR", Decimal(10_000_000), "INR crore"),
         "lakh": ReportingUnit("INR", Decimal(100_000), "INR lakh")}
SAID = {"RFOGRS": ("revenue from operations", "total revenue"), "TOTRNOTINR": ("total income",
        "total revenue"), "PBTR": ("profit before tax", "PBT"), "PATR": ("profit after tax",
        "PAT"), "TOTNCNCA": ("total assets",)}
WORDINGS = (
    "{name} for FY {end} was ₹{now} {u}, higher by 4.6% over the previous year's {name} of "
    "₹{was} {u}.",
    "{Name} was ₹{now} {u} in {fy}, up from ₹{was} {u} in {pfy}.",
    "{Name} increased from ₹{was} {u} to ₹{now} {u}.",
    "{Name} stood at ₹{now} {u} as compared to ₹{was} {u} in the previous year.",
    "{Name} for {fy} and {pfy} was ₹{now} {u} and ₹{was} {u} respectively.",
    "In {pfy}, {name} was ₹{was} {u}.",
    "As against ₹{was} {u} in {pfy}, {name} was ₹{now} {u} in {fy}.",
    "The Company's {name} was ₹{now} {u} for the year ended 31st March, {end}.",
    "{Name} was ₹{was} {u} in fiscal {pend}.",
    "{Name} was ₹{now} {u} ({fy}); in the previous year, {name} was ₹{was} {u}.",
    "Compared to ₹{was} {u} last year, {name} is ₹{now} {u}.",
    "{Name} was ₹{now} {u}.",
)
FALSE_WORDINGS = (
    "{Name} was ₹{bad} {u}.", "{Name} for {fy} was ₹{bad} {u}.",
    "{Name} for FY {end} was ₹{bad} {u}, higher than the previous year's {name} of ₹{was} {u}.",
    "{Name} was ₹{bad} {u} as compared to ₹{was} {u} in the previous year.",
)


class Facts:
    """The stored facts, read the way `FinancialFactService` answers."""

    def __init__(self, rows: list[dict[str, str]]) -> None:
        self.rows = rows
        self.doc = ""

    async def bases(self, doc_id: str) -> list[str]:
        return sorted({r["basis"] for r in self.rows if r["doc"] == self.doc})

    async def facts(self, *, concepts: Any, fiscal_years: Any, basis: str, **_: object) -> Any:
        return SimpleNamespace(facts=tuple(
            SimpleNamespace(concept=r["concept"], fiscal_year=r["fy"], observations=(
                SimpleNamespace(doc_id="d1", value=Decimal(r["value"]), printed=r["value"],
                                unit=UNITS[r.get("unit", "crore")]),))
            for r in self.rows if r["doc"] == self.doc and r["concept"] in concepts
            and r["fy"] in fiscal_years and r["basis"] == basis))

    async def fact(self, **_: object) -> Any:
        return None, None, ()


def judge(facts: Facts, name: str, fy: str, sentence: str, claim_fy: str | None) -> str:
    """The reason this sentence, as any kind of Claim, is contradicted; or ""."""
    found = SimpleNamespace(evidence=SimpleNamespace(
        evidence_id="d1:s1", kind=EvidenceKind.PASSAGE, content=sentence, basis="unknown",
        report=SimpleNamespace(fiscal_year=fy, company_id="co")), context={})

    async def inspect(_: str) -> Any:
        return found

    async def go() -> list[Claim]:
        def claim(kind: ClaimKind, **kw: Any) -> Claim:
            return Claim("c", sentence, kind, ("d1:s1",), company_id="co",
                         fiscal_year=claim_fy, **kw)
        out = await screen_qualitative(facts, [claim(ClaimKind.QUALITATIVE)],  # type: ignore[arg-type]
                                       {"d1:s1": view_of("d1:s1", found)},  # type: ignore[arg-type]
                                       {"co": name})
        m = AMOUNT.search(sentence)
        assert m is not None
        return out + await verify_figures(
            SimpleNamespace(inspect=inspect), facts,  # type: ignore[arg-type]
            [claim(ClaimKind.FIGURE, value=m[1], unit=m[2].lower())], {"co": name})
    return next((c.reason for c in asyncio.run(go())
                 if c.status is ClaimStatus.CONTRADICTED), "")


def sentences(text: str) -> list[str]:
    flat = " ".join(text.split())
    return re.split(r"(?<=[.;])\s+(?=[A-Z\u2022\u20b9(])", flat) + text.splitlines()


def indian(value: Decimal) -> str:
    whole, _, rest = format(value, "f").partition(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([*groups, tail]) + (f".{rest}" if rest else "")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("texts", type=Path)
    ap.add_argument("facts", type=Path)
    ap.add_argument("--verbose", action="store_true", help="print every sentence checked")
    args = ap.parse_args()
    raw = args.texts.read_text(encoding="utf-8")
    texts: dict[str, str] = json.loads(raw[raw.index("{"):])
    rows = json.loads(args.facts.read_text(encoding="utf-8"))
    facts = Facts(rows)
    total: dict[str, int] = defaultdict(int)
    for key, text in texts.items():
        name = next((n for k, n in NAMES.items() if key.startswith(k)), "")
        year = {"tcs26": "FY2025-26", "ril": "FY2025-26", "tcs25": "FY2024-25",
                "rites": "FY2024-25"}.get(key, "FY2023-24")
        # tcs25 is checked against the later Report's facts, which hold its years.
        facts.doc = next((r["doc"] for r in rows if r["doc"][:3] == key[:3]), "")
        seen = dict.fromkeys(s.strip() for s in sentences(text))
        named = [s for s in seen if HEADLINE.search(s) and AMOUNT.search(s)
                 and len(figures_in(s)) < 200]
        for s in named:
            total["sentences"] += 1
            compared = bool(headline_statements(s, company_name=name))
            total["sentences with a total the guard reads"] += compared
            for claim_fy in (year, None):
                why = judge(facts, name, year, s, claim_fy)
                if args.verbose and claim_fy:
                    verdict = "CONTRADICTED" if why else "agrees" if compared else "silent"
                    print(f"  {key} {verdict} | {s[:200]}")
                if why:
                    total["sentences contradicted"] += claim_fy is not None
                    print(f"CONTRADICTED {key} (year {claim_fy}): {why}\n    {s[:300]}")
        total["passages"] += len(seen)
        hits = [s for s in [*seen, text] if addressed_to_ai(s)]
        total["passages set aside"] += len(hits)
        for s in hits:
            print(f"SET ASIDE {key}: {addressed_to_ai(s)!r}")
    by_key = {(r["doc"], r["basis"], r["concept"], r["fy"]): r for r in rows}
    for (doc, basis, tag, fy), r in by_key.items():
        prior = f"FY{int(fy[2:6]) - 1}-{int(fy[-2:]) - 1:02d}"
        old = by_key.get((doc, basis, tag, prior))
        if tag not in SAID or old is None:
            continue
        facts.doc = doc
        now, was = Decimal(r["value"]), Decimal(old["value"])
        for said in SAID[tag]:
            fill = {"name": said, "Name": said[0].upper() + said[1:], "u": r.get("unit", "crore"),
                    "now": indian(now), "was": indian(was), "bad": indian(now * 3 + 7),
                    "fy": fy, "pfy": prior, "end": f"20{fy[-2:]}", "pend": f"20{prior[-2:]}"}
            for true, wordings in ((True, WORDINGS), (False, FALSE_WORDINGS)):
                for w in wordings:
                    s = w.format(**fill)
                    why = judge(facts, "", fy, s, fy)
                    label = "true" if true else "false"
                    total[f"{label} wordings"] += 1
                    total[f"{label} wordings contradicted"] += bool(why)
                    if args.verbose and bool(why) == true:
                        print(f"  {label} | {s} | {why}")
    for k, v in total.items():
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
