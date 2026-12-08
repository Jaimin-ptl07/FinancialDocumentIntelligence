"""Registry promotion, local -> prod (registry R5, #121; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.8):
`export_approved` writes the versions approved on `local` -- with their
evidence -- as a JSON bundle, and `import_approved` makes them live on
`prod` at the same name, number and hash (`fdi-agent registry-export` /
`registry-import`).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from functools import partial
from typing import Any, Final

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.audit import record_audit
from fdi.modules.audit.domain.events import MAX_DETAILS_BYTES, ActorKind, AuditPath
from fdi.modules.llmops.domain.gate import MAX_PROMPT_CHARS
from fdi.modules.llmops.domain.model_config import validate_model_config
from fdi.modules.llmops.models import LlmEvalRun, ModelConfigRow, PromptVersionRow
from fdi.modules.llmops.repository import LlmRegistryRepository, RegistryKind
from fdi.modules.llmops.services.registry.gate import require_admin, swap_live
from fdi.modules.llmops.services.registry.resolver import notify
from fdi.modules.llmops.services.registry.rules import (
    draft_fingerprint,
    name_of,
    operation_for,
    subject_of,
)
from fdi.modules.llmops.services.registry.seed import SEED_LOCK_KEY
from fdi.platform.config import Settings, get_settings
from fdi.shared.llm.call import Operation, prompt_hash

# --- promotion: local -> prod (R5 Task 5.3, spec sec 5.8) -------------------

PROMOTED: Final = "llm_registry.promoted"
BUNDLE_FORMAT: Final = 1
_PRICE_PLACES: Final = Decimal("0.0001")  # llm_model_config's Numeric(10, 4)
# The promoted Audit event's evidence summary lists at most this many drops
# and regressed items (with their totals), so it always fits the event's
# details bound (`fdi.modules.audit.domain.events.MAX_DETAILS_BYTES`); the full block is on
# the row (`promotion_evidence`).
MAX_SUMMARY_ITEMS: Final = 20


class PromotionRefused(Exception):
    """A bundle that cannot be imported, and why. Raised before anything is
    written, so an import is all or nothing."""


@dataclass(slots=True)
class ImportReport:
    """What an import did, as labels like `prompt synthesize v3`, and
    `notes`: where live here was deliberately left as it was (no live
    version in the bundle for a name, or the source's live version already
    here but not live), for the operator to read."""

    imported: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _version_hash(kind: RegistryKind, row: Any) -> str:
    """A version's identity across environments: a prompt's text hash; a
    model config's `draft_fingerprint` (it has no hash column)."""
    return str(row.hash) if kind == "prompt" else draft_fingerprint("model", row)


def _price_text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


async def export_approved(
    session: AsyncSession, since: datetime | None, *, settings: Settings | None = None
) -> dict[str, Any]:
    """The versions approved in this environment (`since`: an approval time,
    inclusive) as a JSON-safe promotion bundle (spec sec 5.8):

        {"format": 1, "exported_at", "source_env", "versions": [
            {kind, name_or_op, version, status, text | config, hash,
             approved_by_email, approved_at, note,
             eval: {id, verdict, scores, versions} | null}]}

    Live and retired versions of origin screen, code or import, oldest
    approval first; never a seed row (each environment seeds itself).
    `status` is the version's status HERE (`live` or `retired`): after a
    local rollback the live version is not the last approved, and the
    importer makes the `live` one live. `eval`
    is the approving eval's evidence, null for a review-only approval; for
    a version imported here it is the evidence it was imported with
    (`promotion_evidence`), so the evidence survives a second hop."""
    repo = LlmRegistryRepository(session)
    rows = await repo.approved_versions(since)
    user_ids = {r.approved_by for r in rows if r.approved_by is not None}
    emails = await repo.emails_of(user_ids) if user_ids else {}
    eval_ids = {r.eval_run_id for r in rows if r.eval_run_id is not None}
    evals = {e.id: e for e in (await session.scalars(
        select(LlmEvalRun).where(LlmEvalRun.id.in_(eval_ids)))).all()} if eval_ids else {}
    versions: list[dict[str, Any]] = []
    for row in rows:
        assert row.approved_at is not None  # `approved_versions` selects approved rows
        kind: RegistryKind = "prompt" if isinstance(row, PromptVersionRow) else "model"
        entry: dict[str, Any] = {"kind": kind, "name_or_op": name_of(kind, row),
                                 "version": row.version, "status": row.status}
        if isinstance(row, PromptVersionRow):
            entry["text"] = row.text
        else:
            entry["config"] = {
                "deployment": row.deployment, "model": row.model,
                "temperature": float(row.temperature),
                "input_usd_per_mtok": _price_text(row.input_usd_per_mtok),
                "output_usd_per_mtok": _price_text(row.output_usd_per_mtok)}
        evidence: dict[str, Any] | None = None
        if row.eval_run_id is not None:
            run = evals.get(row.eval_run_id)
            evidence = {"id": row.eval_run_id,
                        "verdict": run.verdict if run else None,
                        "scores": run.scores if run else None,
                        "versions": run.versions if run else None}
        elif row.promotion_evidence is not None:
            # Imported here: its eval ran elsewhere, so pass its evidence on.
            evidence = dict(row.promotion_evidence)
        entry |= {
            "hash": _version_hash(kind, row),
            "approved_by_email": emails.get(row.approved_by) if row.approved_by else None,
            "approved_at": row.approved_at.isoformat(), "note": row.note, "eval": evidence}
        versions.append(entry)
    return {"format": BUNDLE_FORMAT, "exported_at": datetime.now(UTC).isoformat(),
            "source_env": (settings or get_settings()).env, "versions": versions}


@dataclass(frozen=True, slots=True)
class _Incoming:
    kind: RegistryKind
    name: str
    version: int
    hash: str
    row: PromptVersionRow | ModelConfigRow  # built from the entry, not yet in the session
    entry: Mapping[str, Any]

    @property
    def label(self) -> str:
        return f"{self.kind} {self.name} v{self.version}"


async def import_approved(
    session: AsyncSession, bundle: Mapping[str, Any], *, user_id: str | None
) -> ImportReport:
    """Make a bundle's versions live here, in bundle order (spec sec 5.8;
    allowed in prod -- that is what it is for). Prod does not re-run the
    eval: the bundle carries the evidence, recorded on the
    `llm_registry.promoted` Audit event each new version writes (actor
    `system`; `user_id` names the importer, who must be an admin, or None).

    Each version keeps its name, NUMBER and hash. The importer never
    renumbers: prod's rows are only ever seed or import, so the numbers
    agree unless the environments drifted, and the hash check is the guard.

    * Already here with the same hash (config fingerprint for a model):
      skipped, so importing a bundle twice is a no-op.
    * Here with a DIFFERENT hash: `PromotionRefused`, and nothing at all is
      written (every check runs before the first write).
    * New: inserted with origin `import` -- live (retiring the current live
      row) when it is its name's TARGET, else retired.

    Each name's target is the entry exported with `status` "live" (the
    version live in the source environment -- after a local rollback, not
    the last one approved). A bundle whose entries carry `status` and has
    no live entry for a name (a `--since` export that left the live version
    out) has NO target for it: its entries go in retired and live here is
    unchanged (a note says so) -- never promote a version the source rolled
    back from. Only an older bundle without any `status` falls back to the
    name's last entry in bundle order. When the target is already here
    (skipped), the new entries of that name are inserted retired and live
    here is left as it is: an import never re-makes an existing version
    live (that is a rollback, a separate act prod allows); when that
    version is not live here, a note says to roll back to match.

    A version here with the same hash that never went live (a draft or a
    discarded draft) is refused too: skipping it would report it promoted
    while it is not live.

    The full eval evidence goes on the row (`promotion_evidence`); the Audit
    event carries `evidence_summary` of it, which always fits its bound.
    `approved_by` is the local account with `approved_by_email`, if any; the
    email is on the Audit event either way. A model config must pass
    `validate_model_config`. NOTIFYs once when anything was imported.
    Flushes, never commits: the caller owns the transaction."""
    if user_id is not None:
        await require_admin(session, user_id, "import")
    # Serialise with seeding and with another import (each inserts rows).
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": SEED_LOCK_KEY})
    incoming = _parse_bundle(bundle)
    repo = LlmRegistryRepository(session)
    report = ImportReport()
    new: list[_Incoming] = []
    here: dict[str, str] = {}  # label -> status here, of the versions already here
    for item in incoming:
        existing = (await repo.prompt_version(item.name, item.version) if item.kind == "prompt"
                    else await repo.model_version(item.name, item.version))
        if existing is None:
            new.append(item)
            continue
        have = _version_hash(item.kind, existing)
        if have != item.hash:
            raise PromotionRefused(
                f"{item.label} conflicts: this environment's v{item.version} has hash {have}, "
                f"the bundle's has {item.hash}. The environments have drifted; nothing was "
                "imported. The importer never renumbers a version: resolve the drift by hand")
        if existing.status not in ("live", "retired"):
            raise PromotionRefused(
                f"{item.label} is here with the same hash but as a {existing.status} version, "
                "never approved here; nothing was imported. Discard or resolve it by hand")
        report.skipped.append(item.label)
        here[item.label] = existing.status

    with_status = any("status" in i.entry for i in incoming)
    target: dict[tuple[str, str], _Incoming | None] = {}
    for i in incoming:
        key = (i.kind, i.name)
        if i.entry.get("status") == "live":
            target[key] = i
        elif not with_status:
            target[key] = i  # an old bundle: the last entry of each name
        else:
            target.setdefault(key, None)
    for (kind, name), chosen in target.items():
        if chosen is None:
            report.notes.append(f"{kind} {name}: no live version in the bundle; live here "
                                "unchanged")
        elif here.get(chosen.label, "live") != "live":
            report.notes.append(
                f"{chosen.label} is live on the source but {here[chosen.label]} here; live "
                "here unchanged -- roll back here to match")
    emails = {str(i.entry["approved_by_email"]) for i in new if i.entry.get("approved_by_email")}
    approvers = await repo.user_ids_by_email(emails) if emails else {}
    source = bundle.get("source_env")
    for item in new:
        live = target[(item.kind, item.name)] is item
        email = item.entry.get("approved_by_email")
        row = item.row
        row.approved_by = approvers.get(email) if isinstance(email, str) else None
        row.created_by = user_id
        evidence = item.entry.get("eval")
        row.promotion_evidence = dict(evidence) if isinstance(evidence, Mapping) else None
        current = (await repo.live_prompts() if item.kind == "prompt"
                   else await repo.live_models()).get(item.name)
        previous = current.version if current is not None and live else None
        await swap_live(session, partial(repo.insert_imported, row, live=live))
        record_audit(
            session, action=PROMOTED, path=AuditPath.REGISTRY, subject_type=subject_of(item.kind),
            subject_id=row.id, user_id=user_id, actor_kind=ActorKind.SYSTEM,
            summary=f"Promoted {item.label} from {source or 'another environment'}"
                    + ((f" (was v{previous})" if previous is not None else "") if live
                       else ", retired: not the version live on the source"),
            details={"kind": item.kind, "name": item.name, "version": item.version,
                     "hash": item.hash, "status": "live" if live else "retired",
                     "previous_live": previous,
                     # Clipped so these and the evidence summary always fit
                     # the details bound together (`SUMMARY_BUDGET_BYTES`).
                     "approved_by_email": _clip_summary(email, 320),
                     "approved_at": _clip_summary(item.entry.get("approved_at"), 40),
                     "note": _clip_summary(item.entry.get("note"), 300),
                     "source_env": _clip_summary(source, 40),
                     "exported_at": _clip_summary(bundle.get("exported_at"), 40),
                     "eval": evidence_summary(evidence)},
        )
        report.imported.append(item.label)
    if report.imported:
        await notify(session)
    return report


def _parse_bundle(bundle: Mapping[str, Any]) -> list[_Incoming]:
    """Every entry of `bundle`, checked and built into an unsaved row;
    `PromotionRefused` on the first problem."""
    fmt = bundle.get("format") if isinstance(bundle, Mapping) else None
    if fmt != BUNDLE_FORMAT:
        raise PromotionRefused(
            f"unknown bundle format {fmt!r}: this FDI reads format {BUNDLE_FORMAT}")
    entries = bundle.get("versions")
    if not isinstance(entries, list):
        raise PromotionRefused("the bundle has no versions list")
    out: list[_Incoming] = []
    seen: set[tuple[str, str, int]] = set()
    for index, entry in enumerate(entries):
        try:
            item = _parse_entry(entry)
        except PromotionRefused as exc:
            raise PromotionRefused(f"entry {index}: {exc}") from None
        except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError) as exc:
            raise PromotionRefused(f"entry {index}: malformed ({exc!r})") from None
        key = (item.kind, item.name, item.version)
        if key in seen:
            raise PromotionRefused(f"{item.label} appears twice in the bundle")
        seen.add(key)
        out.append(item)
    return out


def _parse_entry(entry: Mapping[str, Any]) -> _Incoming:
    kind = entry["kind"]
    name = entry["name_or_op"]
    version = entry["version"]
    digest = entry["hash"]
    if kind not in ("prompt", "model"):
        raise PromotionRefused(f"unknown kind {kind!r}")
    if not isinstance(name, str) or not isinstance(digest, str):
        raise PromotionRefused("name_or_op and hash must be strings")
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        raise PromotionRefused(f"bad version {version!r}")
    approved_at = datetime.fromisoformat(entry["approved_at"])
    if approved_at.tzinfo is None:
        raise PromotionRefused(f"approved_at {entry['approved_at']!r} has no UTC offset")
    evidence = entry.get("eval")
    if evidence is not None and not isinstance(evidence, Mapping):
        raise PromotionRefused("eval must be an object or null")
    note = entry.get("note")
    if note is not None and not isinstance(note, str):
        raise PromotionRefused("note must be a string")
    status = entry.get("status")
    if status is not None and status not in ("live", "retired"):
        raise PromotionRefused(f"bad status {status!r}: live or retired")
    label = f"{kind} {name} v{version}"
    row: PromptVersionRow | ModelConfigRow
    if kind == "prompt":
        body = entry["text"]
        if not isinstance(body, str) or not body.strip():
            raise PromotionRefused(f"{label} has no text")
        if len(body) > MAX_PROMPT_CHARS:
            raise PromotionRefused(
                f"{label}: the text is over {MAX_PROMPT_CHARS:,} characters")
        if prompt_hash(body) != digest:
            raise PromotionRefused(f"{label}: the hash does not match its text")
        row = PromptVersionRow(prompt_name=name, text=body, hash=digest)
        if operation_for("prompt", row) is None:
            raise PromotionRefused(f"{label} serves no known operation")
    else:
        if name not in {op.value for op in Operation}:
            raise PromotionRefused(f"{label} serves no known operation")
        config = entry["config"]
        prices = [None if config[k] is None else Decimal(str(config[k])).quantize(_PRICE_PLACES)
                  for k in ("input_usd_per_mtok", "output_usd_per_mtok")]
        row = ModelConfigRow(operation=name, deployment=config["deployment"],
                             model=config["model"], temperature=config["temperature"],
                             input_usd_per_mtok=prices[0], output_usd_per_mtok=prices[1])
        if problems := validate_model_config(row):
            raise PromotionRefused(f"{label}: the model config cannot go live: "
                                   + "; ".join(problems))
        if draft_fingerprint("model", row) != digest:
            raise PromotionRefused(f"{label}: the hash does not match its config")
    row.id = str(uuid.uuid4())
    row.version = version
    row.note = note
    row.approved_at = approved_at
    row.status = "retired"
    row.origin = "import"
    return _Incoming(kind, name, version, digest, row, entry)


def evidence_summary(evidence: object) -> dict[str, Any] | None:
    """The part of an eval evidence block an Audit event can always hold
    (the full block is on the row, `promotion_evidence`): the eval id,
    whether it passed, the drops and regressed items (with their totals),
    the versions both sides ran, and each side's per-kind scores -- never
    the per-item results or reasons. None for no evidence.

    Bounded BY CONSTRUCTION to `SUMMARY_BUDGET_BYTES`: at most
    `MAX_SUMMARY_ITEMS` drops, regressed items and kinds (a FOG eval's kinds
    are its issuers, unbounded) -- the kinds named by a drop first, then by
    name, with `per_kind_truncated` counting the rest -- and fewer when
    long names would still overflow; strings clipped to
    `SUMMARY_STRING_CHARS`; `versions` dropped (`versions_truncated`) only
    when it alone does not fit."""
    if not isinstance(evidence, Mapping):
        return None
    verdict = evidence.get("verdict")
    verdict = verdict if isinstance(verdict, Mapping) else {}
    scores = evidence.get("scores")
    scores = scores if isinstance(scores, Mapping) else {}
    drops = [_clip_summary(d) for d in _as_list(verdict.get("drops"))]
    regressed = [_clip_summary(r) for r in _as_list(verdict.get("regressed_items"))]
    sides: dict[str, Mapping[str, Any]] = {}
    for side in ("live", "draft"):
        detail = scores.get(side)
        if isinstance(detail, Mapping) and isinstance(detail.get("per_kind"), Mapping):
            sides[side] = detail["per_kind"]
    every = sorted({str(k) for per in sides.values() for k in per})
    raw_drops = [str(d) for d in _as_list(verdict.get("drops"))]
    flagged = {k for k in every if any(d.startswith((f"{k}.", f"{k} missing"))
                                       for d in raw_drops)}
    ordered = [k for k in every if k in flagged] + [k for k in every if k not in flagged]
    versions = evidence.get("versions")
    if _json_bytes(versions) > SUMMARY_BUDGET_BYTES // 4:
        versions = None
    summary: dict[str, Any] = {}
    for limit in (MAX_SUMMARY_ITEMS, 10, 5, 2, 1, 0):
        kept = ordered[:limit]
        summary = {
            "eval_id": _clip_summary(evidence.get("id"), 64),
            "passed": _clip_summary(verdict.get("passed"), 16),
            "drops": drops[:limit], "drops_total": len(drops),
            "regressed_items": regressed[:limit], "regressed_total": len(regressed),
            "versions": versions,
            "per_kind": {side: {k: per[k] for k in kept if k in per}
                         for side, per in sides.items()}}
        if len(every) > len(kept):
            summary["per_kind_truncated"] = len(every) - len(kept)
        if versions is not evidence.get("versions"):
            summary["versions_truncated"] = True
        if _json_bytes(summary) <= SUMMARY_BUDGET_BYTES:
            break
    return summary


# The summary's share of the Audit event's details bound: the event's other
# details (note and strings clipped to 1,000 chars, an email, ids) take the rest.
SUMMARY_BUDGET_BYTES: Final = MAX_DETAILS_BYTES - 2_560
SUMMARY_STRING_CHARS: Final = 200


def _as_list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _clip_summary(value: object, limit: int = SUMMARY_STRING_CHARS) -> object:
    """`value` as a JSON scalar of at most `limit` characters."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _json_bytes(value: object) -> int:
    """Serialised size, measured as the Audit bound measures it."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                          default=str).encode("utf-8"))
