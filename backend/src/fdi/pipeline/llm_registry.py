"""The prompt and model registry's pipeline module (registry R1, #117; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.1, 5.9).

`seed_registry` is the deploy step (`fdi-agent seed-registry`, beside
`alembic upgrade head`). It is idempotent and never changes what is live:

* a prompt name with no rows becomes `live` at the code's own version
  (v0 included) with identical text; an Operation with no model config gets
  a v1 `live` one from today's settings -- so deploying changes nothing;
* an in-code prompt whose text differs from EVERY registry version of its
  name (any status) becomes a `draft` with origin `code`; an existing code
  draft is replaced in place, a screen draft is discarded and noted.

Each code draft and each discard writes an Audit event (actor `system`).
The caller owns the transaction.

R2 (#118, spec sec 5.2) adds the resolver: `LlmRegistry.pin()` returns the
live versions (cached `refresh_seconds`, invalidated by a Postgres NOTIFY on
`fdi_llm_registry`), falling back to the in-code prompts and the settings
model when the registry is unreadable -- never to a draft.

R4 (#120, spec sec 5.5) adds the gate: `approve` (a draft goes live only on
its latest eval having passed on fresh evidence, or on review alone for a
review-only operation), `rollback` (a retired version, no eval) and
`discard`. Each writes an Audit event; approve and rollback NOTIFY. They
flush, never commit: the caller owns the transaction.

R5 (#121, spec sec 5.8) adds promotion: `export_approved` writes the versions
approved on `local` -- with their evidence -- as a JSON bundle, and
`import_approved` makes them live on `prod` at the same name, number and
hash (`fdi-agent registry-export` / `registry-import`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import partial
from types import MappingProxyType
from typing import Any, Final, Literal, Protocol

import structlog
from sqlalchemy import ColumnElement, Interval, func, literal, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.llm_gate import (
    EVAL_FOR,
    MAX_PROMPT_CHARS,
    PROMPT_OPERATION,
    is_stale,
    prompts_of,
)
from fdi.infrastructure.db.listener import PgListener
from fdi.modules.audit.domain.events import MAX_DETAILS_BYTES, ActorKind, AuditPath
from fdi.modules.audit.repositories.events import record_audit
from fdi.modules.identity.models import AppUser
from fdi.platform.config import Settings, get_settings
from fdi.platform.db.llm_registry_repository import LlmRegistryRepository, RegistryKind
from fdi.platform.db.models import LlmEvalRun, ModelConfigRow, PromptVersionRow
from fdi.shared.llm.call import ModelChoice, Operation, Prompt, prompt_hash

log = structlog.get_logger(__name__)

# Serialises concurrent seeds (two `migrate` runs, a seed beside a boot).
SEED_LOCK_KEY = 7_117_117
MAX_CODE_REVISION = 40  # llm_prompt_version.code_revision is varchar(40)
PROMPT_SUBJECT = "llm_prompt_version"
MODEL_SUBJECT: Final = "llm_model_config"
CODE_DRAFT = "llm_registry.code_draft"
DRAFT_DISCARDED = "llm_registry.draft_discarded"


@dataclass(slots=True)
class SeedReport:
    seeded_prompts: list[str] = field(default_factory=list)
    seeded_models: list[str] = field(default_factory=list)
    code_drafts: list[str] = field(default_factory=list)


def resolve_code_revision(option: str | None, settings: Settings) -> str | None:
    """`--code-revision`, else the build's git sha (`FDI_RELEASE`)."""
    revision = option or settings.release
    return revision[:MAX_CODE_REVISION] if revision else None


async def seed_registry(
    session: AsyncSession,
    settings: Settings,
    prompts: Sequence[Prompt],
    *,
    code_revision: str | None,
) -> SeedReport:
    """Seed the live versions from code and turn changed code prompts into
    drafts (every in-code Prompt: `prompts`, the catalogue the composition
    root assembles from each module's `PROMPTS`).

    In prod (spec sec 5.8: no drafting there; promoted versions keep their
    name, number and hash) only missing names/operations are seeded; a prompt
    whose code differs from the registry is logged, never drafted."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": SEED_LOCK_KEY})
    repo = LlmRegistryRepository(session)
    report = SeedReport()
    for prompt in prompts:
        history = await repo.prompt_history(prompt.name)
        if not history:
            await repo.seed_live_prompt(
                prompt.name, prompt.version, prompt.text, code_revision=code_revision)
            report.seeded_prompts.append(prompt.name)
        elif all(row.hash != prompt.hash for row in history):
            if settings.env == "prod":
                live = next((row for row in history if row.status == "live"), None)
                log.warning("llm_registry.prod_code_drift", prompt=prompt.name,
                            code_hash=prompt.hash, live_hash=live.hash if live else None)
                continue
            await _code_draft(session, repo, prompt, code_revision)
            report.code_drafts.append(prompt.name)
    prices = (Decimal(str(settings.llm_input_cost_per_mtok_usd)),
              Decimal(str(settings.llm_output_cost_per_mtok_usd)))
    for op in Operation:
        if not await repo.model_history(op.value):
            await repo.seed_live_model(
                op.value, 1, deployment=settings.gpt_deployment, model=settings.gpt_model,
                temperature=0.0, prices=prices)
            report.seeded_models.append(op.value)
    return report


async def _code_draft(
    session: AsyncSession, repo: LlmRegistryRepository, prompt: Prompt,
    code_revision: str | None,
) -> None:
    note: str | None = None
    existing = await repo.draft_prompt(prompt.name)
    if existing is not None and existing.origin == "code":
        note = existing.note  # a replace in place keeps "replaces screen draft vN"
    if existing is not None and existing.origin != "code":
        await repo.discard_draft("prompt", existing.id)
        note = f"replaces {existing.origin} draft v{existing.version}"
        record_audit(
            session, action=DRAFT_DISCARDED, path=AuditPath.REGISTRY,
            subject_type=PROMPT_SUBJECT, subject_id=existing.id, user_id=None,
            actor_kind=ActorKind.SYSTEM,
            summary=f"Discarded the {existing.origin} draft v{existing.version} of "
                    f"prompt {prompt.name}: the code changed it",
            details={"prompt_name": prompt.name, "version": existing.version,
                     "origin": existing.origin, "code_revision": code_revision},
        )
    updated = existing is not None
    row = await repo.create_prompt_draft(
        prompt.name, prompt.text, origin="code", user_id=None, note=note,
        code_revision=code_revision)
    record_audit(
        session, action=CODE_DRAFT, path=AuditPath.REGISTRY,
        subject_type=PROMPT_SUBJECT, subject_id=row.id, user_id=None,
        actor_kind=ActorKind.SYSTEM,
        summary=f"Prompt {prompt.name} changed in code: draft v{row.version} "
                f"{'updated' if updated else 'created'}",
        details={"prompt_name": prompt.name, "version": row.version, "hash": row.hash,
                 "code_revision": code_revision},
    )


def operation_for(kind: RegistryKind, row: Any) -> Operation | None:
    """The Operation a registry row serves: a model config's own; a prompt's
    by `PROMPT_OPERATION` (None for a name no operation uses)."""
    if kind == "model":
        return Operation(row.operation)
    return PROMPT_OPERATION.get(row.prompt_name)


def draft_fingerprint(kind: RegistryKind, row: Any) -> str:
    """What makes eval evidence stale when it changes (spec sec 5.4): a
    prompt draft's text hash; a model draft's (deployment, model,
    temperature, prices), hashed -- model drafts are edited in place and have
    no hash of their own. The eval job records it; approval recomputes it."""
    if kind == "prompt":
        return str(row.hash)
    fields = [row.deployment, row.model, float(row.temperature),
              None if row.input_usd_per_mtok is None else str(row.input_usd_per_mtok),
              None if row.output_usd_per_mtok is None else str(row.output_usd_per_mtok)]
    return hashlib.sha256(json.dumps(fields).encode("utf-8")).hexdigest()[:12]


# --- model-config rules and prices (R3) -----------------------------------

MAX_TEMPERATURE = 2.0  # Azure OpenAI's chat-completions range is 0..2
# An Azure OpenAI deployment name: letters, digits, `.`, `_`, `-`, at most 64
# characters (llm_model_config.deployment is varchar(64)), starting with a
# letter or digit. The API checks it at save (422); this module at approval,
# rollback and import.
DEPLOYMENT_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
DEPLOYMENT_PROBLEM: Final = ("deployment must be 1-64 letters, digits, '.', '_' or '-', "
                             "starting with a letter or digit")


def validate_model_config(row: Any) -> list[str]:
    """What stops a model config (a `ModelConfigRow` or anything shaped like
    one) from being approved; empty when nothing does (spec sec 10.2: prices
    are required, so the ledger and the spend cap never price a call at 0).
    Pure: R4 calls it at approval."""
    problems: list[str] = []
    prices = (row.input_usd_per_mtok, row.output_usd_per_mtok)
    if any(p is None for p in prices):
        problems.append("prices are required")
    elif any(p < 0 for p in prices):
        problems.append("prices must not be negative")
    if not (row.deployment or "").strip():
        problems.append("deployment is required")
    elif re.fullmatch(DEPLOYMENT_PATTERN[1:-1], row.deployment) is None:
        problems.append(DEPLOYMENT_PROBLEM)
    if not (row.model or "").strip():
        problems.append("model is required")
    temperature = row.temperature
    if temperature is None or not 0 <= float(temperature) <= MAX_TEMPERATURE:
        problems.append("temperature must be between 0 and 2")
    return problems


def live_model_prices(
    live: Mapping[str, Any], settings: Settings
) -> dict[str, tuple[float, float]]:
    """{model: (input, output) USD per 1M tokens} for every model a call
    may be made with now: each live config's model at its prices (a missing
    price at the settings one, as the resolver does), plus the settings model
    when an Operation has no live config. Two configs of one model at
    different prices keep the dearer of each (logged). This is what
    `fdi-agent setup-langfuse` gives Langfuse."""
    fallback = (settings.llm_input_cost_per_mtok_usd, settings.llm_output_cost_per_mtok_usd)
    out: dict[str, tuple[float, float]] = {}
    for op in Operation:
        row = live.get(op.value)
        if row is None:
            out.setdefault(settings.gpt_model, fallback)
            continue
        price = (
            float(row.input_usd_per_mtok) if row.input_usd_per_mtok is not None else fallback[0],
            float(row.output_usd_per_mtok) if row.output_usd_per_mtok is not None
            else fallback[1],
        )
        have = out.get(row.model)
        if have is not None and have != price:
            log.warning("llm_registry.model_priced_twice", model=row.model,
                        prices=[have, price])
            price = (max(have[0], price[0]), max(have[1], price[1]))
        out[row.model] = price
    return out


# --- the resolver (R2) ---------------------------------------------------

NOTIFY_CHANNEL = "fdi_llm_registry"
DEFAULT_REFRESH_SECONDS: Final = 30.0
STALE_CACHE_FACTOR = 10  # a failed refresh may serve a cache up to 10x refresh_seconds old
# The longest a worker's resolver (at the default refresh) may keep pinning a
# model config after it was retired: its refresh window, stretched to the
# stale-cache limit when refreshes fail. The spend cap keeps pricing a config
# retired this recently (`fdi.pipeline.spend.admit_spend`).
RETIRED_PRICE_WINDOW_SECONDS: Final = STALE_CACHE_FACTOR * DEFAULT_REFRESH_SECONDS
LISTEN_CONNECT_TIMEOUT = 5.0
LISTEN_CLOSE_TIMEOUT = 2.0

# Where a pin's versions came from: the registry's rows, the resolver's stale
# cache during an outage, or the in-code prompts and settings model.
PinSource = Literal["registry", "stale_cache", "code_fallback"]


@dataclass(frozen=True)
class PinnedVersions:
    """One consistent set of prompt and model versions a run pins at start.

    `off_seed_prompts` / `off_seed_models` name the prompts and operations
    pinned to a registry row whose origin is NOT `seed` (an approved screen,
    code or import version). Everything else -- a seed row, or no row at all
    (the code fallback, a runtime without a registry) -- is the seed, which
    keeps stage artifact keys byte-identical to the pre-registry ones. The
    resolver's OUTAGE fallback marks everything off-seed (its code text may not
    be what the seed row holds), so it never writes under a seed key.

    `source` says where the versions came from (not part of equality).

    Not picklable (read-only maps); persist `as_record()` only."""

    prompts: Mapping[str, Prompt]
    models: Mapping[str, ModelChoice]
    off_seed_prompts: frozenset[str] = frozenset()
    off_seed_models: frozenset[str] = frozenset()
    source: PinSource = field(default="registry", compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "prompts", MappingProxyType(dict(self.prompts)))
        object.__setattr__(self, "models", MappingProxyType(dict(self.models)))
        object.__setattr__(self, "off_seed_prompts", frozenset(self.off_seed_prompts))
        object.__setattr__(self, "off_seed_models", frozenset(self.off_seed_models))

    def prompt(self, name: str) -> Prompt:
        return self.prompts[name]

    def model(self, op: Operation) -> ModelChoice | None:
        return self.models.get(op.value)

    def prompt_or(self, code: Prompt) -> Prompt:
        """The pinned version of `code`'s prompt, or `code` itself when the
        pin does not name it."""
        return self.prompts.get(code.name, code)

    def off_seed_material(self, code: Prompt, op: Operation) -> str:
        """Cache-key material for a stage calling `op` with `code`'s prompt
        (spec sec 5.3): "" while BOTH the prompt and `op`'s model config are
        pinned to seed rows (or to no row), so a seeded deploy -- and a
        rollback to the seed -- keeps every artifact key byte-identical; else
        `"<prompt hash>:<model version>"`. Seed-ness is the pinned ROW's
        origin, never a comparison with the code: an approved version whose
        text the code later catches up with must still re-key."""
        if code.name not in self.off_seed_prompts and op.value not in self.off_seed_models:
            return ""
        model = self.model(op)
        model_version = model.version if model is not None else 1
        return f"{self.prompt_or(code).hash}:{model_version}"

    def as_record(self) -> dict[str, object]:
        return {
            "prompts": {n: p.version for n, p in self.prompts.items()},
            "models": {op: m.version for op, m in self.models.items()},
            "hashes": {n: p.hash for n, p in self.prompts.items()},
            "source": self.source,
        }


@dataclass(frozen=True)
class Overrides:
    """Draft row ids to evaluate, keyed by prompt name / operation value."""

    prompt_ids: Mapping[str, str]
    model_ids: Mapping[str, str]


class RegistrySource(Protocol):
    """What the resolver reads (`LlmRegistryRepository` implements it)."""

    async def live_prompts(self) -> Mapping[str, Any]: ...
    async def live_models(self) -> Mapping[str, Any]: ...
    async def prompt_by_id(self, row_id: str) -> Any: ...
    async def model_by_id(self, row_id: str) -> Any: ...
    async def prompt_version(self, name: str, version: int) -> Any: ...
    async def model_version(self, op: str, version: int) -> Any: ...
    async def code_draft_prompt_names(self) -> list[str]: ...


SessionFactory = Callable[[], AbstractAsyncContextManager[Any]]
SourceFactory = Callable[[Any], RegistrySource]


def fallback_versions(settings: Settings, prompts: Sequence[Prompt]) -> PinnedVersions:
    """The in-code prompts (`prompts`, the composed catalogue) and the
    settings model: what the seed writes."""
    choice = ModelChoice(
        version=1, deployment=settings.gpt_deployment, model=settings.gpt_model,
        temperature=0.0, input_usd_per_mtok=settings.llm_input_cost_per_mtok_usd,
        output_usd_per_mtok=settings.llm_output_cost_per_mtok_usd)
    return PinnedVersions(
        prompts={p.name: p for p in prompts},
        models={op.value: choice for op in Operation},
        source="code_fallback",
    )


def degraded_versions(fallback: PinnedVersions) -> PinnedVersions:
    """What an OUTAGE serves: `fallback`'s code prompts and settings model,
    every entry marked off-seed (the code text may differ from the seed row
    it stands in for, so it must never write under a seed key), and model
    config version 0 so the ledger never claims a registry version."""
    models = {op: replace(m, version=0) for op, m in fallback.models.items()}
    return PinnedVersions(
        fallback.prompts, models,
        off_seed_prompts=frozenset(fallback.prompts),
        off_seed_models=frozenset(models) | frozenset(op.value for op in Operation),
        source="code_fallback")


def _versions(value: object) -> dict[str, int]:
    """A record's `{name: version}` map; anything else (an older record's
    shape) is empty."""
    if not isinstance(value, Mapping):
        return {}
    return {str(k): v for k, v in value.items() if isinstance(v, int) and not isinstance(v, bool)}


def _mark(off_seed: set[str], key: str, row: Any) -> None:
    """Record whether the row `key` is pinned to is a seed row (spec sec 5.3:
    seed-ness is the row's origin; a row without one counts as the seed)."""
    if getattr(row, "origin", "seed") == "seed":
        off_seed.discard(key)
    else:
        off_seed.add(key)


def raw_dsn(database_url: str) -> str:
    """The asyncpg DSN of a SQLAlchemy URL: the same URL with the plain
    `postgresql` driver, rendered with its password."""
    return make_url(database_url).set(drivername="postgresql").render_as_string(
        hide_password=False)


async def notify(session: AsyncSession) -> None:
    """Tell every resolver the registry changed; delivered on commit."""
    await session.execute(text("SELECT pg_notify(:c, '')"), {"c": NOTIFY_CHANNEL})


def _price(value: Any, fallback: float | None, side: str, op: str) -> float:
    if value is not None:
        return float(value)
    log.warning("llm_registry.missing_price", operation=op, side=side)
    return fallback if fallback is not None else 0.0


class LlmRegistry:
    """Resolves the versions a run pins. `pin()` serves live versions from a
    cache (refresh_seconds, or until a NOTIFY); `pin_with_overrides` is the
    eval job's way to pin named drafts and never touches the cache.

    The LISTEN connection starts in the background (at most one start at a
    time, a retry at most once per refresh window) so `pin()` never waits on
    it; a failed registry read is remembered for one refresh window.

    One running event loop at a time per instance; not thread-safe. Worker
    processes that run `asyncio.run` per task should pass `listen_dsn=None`
    (polling only); the LISTEN connection (`fdi.infrastructure.db.listener`)
    belongs to a task of the loop that started it and is closed when that
    task ends. The API process, one long-lived loop, listens."""

    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        refresh_seconds: float = DEFAULT_REFRESH_SECONDS,
        fallback: PinnedVersions,
        listen_dsn: str | None = None,
        source_factory: SourceFactory = LlmRegistryRepository,
    ) -> None:
        self._sessions = session_factory
        self._refresh = refresh_seconds
        self._fallback = fallback  # per-name fill-ins where the registry has no row
        self._degraded_fallback = degraded_versions(fallback)  # an outage's answer
        self._listen_dsn = listen_dsn
        self._source_factory = source_factory
        self._cache: PinnedVersions | None = None
        self._cached_at = 0.0
        self._valid = False
        self._generation = 0
        self._lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._listener: PgListener | None = None  # made on the loop it runs on
        self._closed = False
        self._warned_polling_only = False
        self._warned_code_drafts = False
        self._retry_after = 0.0
        self._outage = False
        self._last_error = ""
        self._warned_fallback = False
        self._warned_settings_drift = False

    # --- public ----------------------------------------------------------

    async def pin(self) -> PinnedVersions:
        self._bind_loop()
        self._kick_listener()
        if self._fresh():
            assert self._cache is not None
            return self._cache
        if self._outage and time.monotonic() < self._retry_after:
            return self._degraded()
        async with self._lock:
            if self._fresh():
                assert self._cache is not None
                return self._cache
            if self._outage and time.monotonic() < self._retry_after:
                return self._degraded()
            generation = self._generation
            try:
                pinned = await self._load_live(first_pin_checks=True)
            except Exception as exc:  # noqa: BLE001 - any registry failure falls back
                self._retry_after = time.monotonic() + self._refresh
                result = self._degraded()
                if not self._outage:  # one warning per failure episode
                    self._outage = True
                    self._last_error = repr(exc)
                    self._warn_unreadable(result)
                return result
            if self._outage:
                self._outage = False
                self._warned_fallback = False
                log.info("llm_registry.recovered")
            self._cache, self._cached_at = pinned, time.monotonic()
            self._valid = generation == self._generation  # a NOTIFY raced the read
            self._warn_settings_drift(pinned)
            return pinned

    async def pin_with_overrides(self, overrides: Overrides) -> PinnedVersions:
        self._bind_loop()
        live = await self._load_live(first_pin_checks=False)
        prompts = dict(live.prompts)
        models = dict(live.models)
        off_prompts, off_models = set(live.off_seed_prompts), set(live.off_seed_models)
        async with self._sessions() as session:
            source = self._source_factory(session)
            for name, row_id in overrides.prompt_ids.items():
                prow = await source.prompt_by_id(row_id)
                if prow is None or prow.status != "draft" or prow.prompt_name != name:
                    raise ValueError(f"{row_id} is not a draft of prompt {name}")
                prompts[name] = Prompt(prow.prompt_name, prow.version, prow.text)
                _mark(off_prompts, name, prow)
            for op, row_id in overrides.model_ids.items():
                mrow = await source.model_by_id(row_id)
                if mrow is None or mrow.status != "draft" or mrow.operation != op:
                    raise ValueError(f"{row_id} is not a draft model config of {op}")
                models[op] = self._choice(mrow)
                _mark(off_models, op, mrow)
        return PinnedVersions(prompts, models, frozenset(off_prompts), frozenset(off_models))

    async def pin_from_record(self, record: Mapping[str, object]) -> PinnedVersions:
        """Re-pin a run from the `as_record()` it stored (spec sec 5.2: resumes
        keep the pin): the exact (name, version) and (operation, version) rows,
        whatever their status now -- never what is live -- provided each
        prompt row still has the recorded hash (a row whose text changed is
        never served; the code prompt is, when it has that hash).

        A prompt or model recorded from the code fill-in (no registry row; the
        code hash or the settings model's version) is served from it again. One
        the registry can no longer give as recorded is served from the code
        fallback, marked off-seed, with a warning; a registry
        that cannot be read gives the outage fallback. Never touches the cache;
        a record without `source` (older runs) is fine."""
        self._bind_loop()
        prompts = dict(self._fallback.prompts)
        models = dict(self._fallback.models)
        off_prompts: set[str] = set()
        off_models: set[str] = set()
        missing: list[str] = []
        raw_hashes = record.get("hashes")
        hashes = ({str(k): v for k, v in raw_hashes.items() if isinstance(v, str)}
                  if isinstance(raw_hashes, Mapping) else {})
        try:
            async with self._sessions() as session:
                source = self._source_factory(session)
                for name, version in _versions(record.get("prompts")).items():
                    want = hashes.get(name)
                    prow = await source.prompt_version(name, version)
                    if prow is not None and (want is None or prow.hash == want):
                        prompts[name] = Prompt(name, prow.version, prow.text)
                        _mark(off_prompts, name, prow)
                        continue
                    code = self._fallback.prompts.get(name)
                    if code is not None and want is not None and code.hash == want:
                        prompts[name] = code  # the recorded text, from the code
                        continue
                    missing.append(f"prompt {name} v{version}"
                                   + (" (hash mismatch)" if prow is not None else ""))
                    off_prompts.add(name)
                for op, version in _versions(record.get("models")).items():
                    mrow = await source.model_version(op, version)
                    base = self._fallback.models.get(op)
                    if mrow is None and base is not None and base.version == version:
                        continue  # recorded from the settings fill-in: serve it again
                    if mrow is None:
                        missing.append(f"model {op} v{version}")
                        off_models.add(op)
                        continue
                    models[op] = self._choice(mrow)
                    _mark(off_models, op, mrow)
        except Exception as exc:  # noqa: BLE001 - an unreadable registry falls back
            log.warning("llm_registry.repin_unreadable_using_code_fallback", error=repr(exc))
            return self._degraded_fallback
        if missing:
            log.warning("llm_registry.repin_missing_using_code_fallback", missing=missing)
        return PinnedVersions(prompts, models, frozenset(off_prompts), frozenset(off_models))

    def start_listening(self) -> None:
        """Start the LISTEN connection now (in the background) rather than at
        the first `pin()`: the API process calls it at startup."""
        self._bind_loop()
        self._kick_listener()

    @property
    def listening(self) -> bool:
        """True while the LISTEN connection is up (NOTIFYs are observed)."""
        return self._listener is not None and self._listener.listening

    def on_notify(self) -> None:
        self._generation += 1
        self._valid = False

    async def close(self) -> None:
        self._bind_loop()
        self._closed = True  # no reconnect after close
        listener, self._listener = self._listener, None
        if listener is not None:
            await listener.close()

    # --- internals -------------------------------------------------------

    def _bind_loop(self) -> None:
        """The lock and the LISTEN connection belong to one event loop, and the
        workers run `asyncio.run` per task: on a new loop drop them (the cache is
        plain data and stays) so a listener starts on the loop that is running."""
        loop = asyncio.get_running_loop()
        if loop is self._loop:
            return
        if self._loop is not None:
            if self._listener is not None:
                log.debug("llm_registry.listener_dropped_with_its_loop")
            self._lock = asyncio.Lock()
            self._valid = False  # NOTIFYs between loops went unobserved
            self._listener = None
        self._loop = loop

    def _fresh(self) -> bool:
        return (self._valid and self._cache is not None
                and time.monotonic() - self._cached_at < self._refresh)

    def _choice(self, row: Any) -> ModelChoice:
        base = self._fallback.models.get(row.operation)
        return ModelChoice(
            version=row.version, deployment=row.deployment, model=row.model,
            temperature=float(row.temperature),
            input_usd_per_mtok=_price(
                row.input_usd_per_mtok, base.input_usd_per_mtok if base else None, "input",
                row.operation),
            output_usd_per_mtok=_price(
                row.output_usd_per_mtok, base.output_usd_per_mtok if base else None, "output",
                row.operation),
        )

    async def _load_live(self, *, first_pin_checks: bool) -> PinnedVersions:
        async with self._sessions() as session:
            source = self._source_factory(session)
            prows = await source.live_prompts()
            mrows = await source.live_models()
            code_drafts: list[str] = []
            if first_pin_checks and not self._warned_code_drafts:
                code_drafts = await source.code_draft_prompt_names()
        prompts = dict(self._fallback.prompts)
        off_prompts: set[str] = set()
        for name, prow in prows.items():
            if prow.status != "live":
                log.warning("llm_registry.non_live_row_skipped", prompt=name,
                            status=prow.status)
                continue
            prompts[name] = Prompt(name, prow.version, prow.text)
            _mark(off_prompts, name, prow)
        models = dict(self._fallback.models)
        off_models: set[str] = set()
        for op, mrow in mrows.items():
            if mrow.status != "live":
                log.warning("llm_registry.non_live_row_skipped", operation=op,
                            status=mrow.status)
                continue
            models[op] = self._choice(mrow)
            _mark(off_models, op, mrow)
        if first_pin_checks:
            self._warned_code_drafts = True
            if code_drafts:
                log.warning("llm_registry.pending_code_drafts", prompts=code_drafts)
        return PinnedVersions(prompts, models, frozenset(off_prompts), frozenset(off_models))

    def _degraded(self) -> PinnedVersions:
        """The stale cache (<= 10x refresh old) or else the outage fallback
        (code prompts and settings model, all off-seed)."""
        cache = self._cache
        if cache is not None and (
            time.monotonic() - self._cached_at <= STALE_CACHE_FACTOR * self._refresh
        ):
            return replace(cache, source="stale_cache")
        if cache is not None and self._outage and not self._warned_fallback:
            self._warn_unreadable(self._degraded_fallback)  # the cache just went too old
        return self._degraded_fallback

    def _warn_unreadable(self, served: PinnedVersions) -> None:
        cache = self._cache
        hashes = {
            name: {"code": p.hash,
                   "live": cache.prompts[name].hash if cache and name in cache.prompts else None}
            for name, p in self._fallback.prompts.items()
        }
        log.warning(
            "llm_registry.unreadable_serving_cache" if served.source == "stale_cache"
            else "llm_registry.unreadable_using_code_fallback",
            error=self._last_error, hashes=hashes)
        if served.source == "code_fallback":
            self._warned_fallback = True

    def _warn_settings_drift(self, pinned: PinnedVersions) -> None:
        """Once per resolver (one per worker process): FDI_GPT_DEPLOYMENT /
        FDI_GPT_MODEL no longer choose the model -- they seed new operations
        and serve an outage -- so say which live configs they disagree with."""
        if self._warned_settings_drift:
            return
        self._warned_settings_drift = True
        drifted = sorted(
            op for op, m in pinned.models.items()
            if (fb := self._fallback.models.get(op)) is not None
            and (m.deployment, m.model) != (fb.deployment, fb.model))
        if drifted:
            base = next(iter(self._fallback.models.values()), None)
            log.warning(
                "llm_registry.settings_drift", operations=drifted,
                settings_deployment=base.deployment if base else None,
                settings_model=base.model if base else None,
                hint="FDI_GPT_DEPLOYMENT/FDI_GPT_MODEL only seed new operations and "
                     "serve an outage; change the live model in the registry")

    def _kick_listener(self) -> None:
        """Start the LISTEN connection in the background, never awaited here
        (at most one start at a time, a retry at most once per refresh
        window; connecting invalidates the cache once)."""
        if self._listen_dsn is None:
            if not self._warned_polling_only:
                self._warned_polling_only = True
                log.info("llm_registry.polling_only")
            return
        if self._closed:
            return
        if self._listener is None:
            self._listener = PgListener(
                self._listen_dsn, NOTIFY_CHANNEL, self.on_notify,
                retry_seconds=self._refresh, connect_timeout=LISTEN_CONNECT_TIMEOUT,
                close_timeout=LISTEN_CLOSE_TIMEOUT, name="llm_registry")
        self._listener.kick()


# --- the gate: approve, roll back, discard (R4) ----------------------------

APPROVED: Final = "llm_registry.approved"
ROLLED_BACK: Final = "llm_registry.rolled_back"
DISCARDED: Final = "llm_registry.discarded"
CONCURRENT: Final = "live changed concurrently"


class GateRefused(Exception):
    """The registry gate refused a change of live (spec sec 5.5); `reason`
    says why, in words the admin screen can show. There is no override."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class NotAdmin(PermissionError):
    """The user may not change the registry (an admin-only act; a 403, where
    `GateRefused` is a 409)."""


# The partial unique indexes that allow one live row per name (migration 0034).
ONE_LIVE_INDEXES: Final = frozenset(
    {"uq_llm_prompt_version_one_live", "uq_llm_model_config_one_live"})


# The ONE prod refusal (spec sec 5.8): the gate functions and the drafting
# and eval routes all answer with it.
PROD_REFUSAL: Final = "drafting is done on local; promote with registry-export/import"
# The longest one eval may take, from its row's `created_at` (R4 final review
# I2): items x the per-item wait could otherwise hold a job slot and both
# agent slots for a day. A full S1 eval (about 100 items, two runs each,
# minutes per run) fits in 4 hours. The ONE source of the deadline (Task
# 5.0): the worker fails an eval that runs past it (`llm_eval.run_eval`),
# `start_eval` reaps a row still queued or running past it -- and stops
# counting it as the eval in flight -- and the gate reads such a row as
# failed with `ABANDONED`, never as still running.
EVAL_DEADLINE_SECONDS: Final = 4 * 3_600.0
ABANDONED: Final = "abandoned (deadline passed)"
# An eval run in one of these is not finished (yet).
UNFINISHED: Final = ("queued", "running")


def eval_past_deadline() -> ColumnElement[bool]:
    """SQL: the `llm_eval_run` row was created more than
    `EVAL_DEADLINE_SECONDS` ago (by the database clock)."""
    return LlmEvalRun.created_at <= func.now() - literal(
        timedelta(seconds=EVAL_DEADLINE_SECONDS), Interval)


def _refuse_in_prod(settings: Settings | None) -> None:
    """Spec sec 5.8: prod takes rollbacks and promotions only; approving or
    discarding a draft happens in local and is promoted."""
    if (settings or get_settings()).env == "prod":
        raise GateRefused(PROD_REFUSAL)


async def approve(
    session: AsyncSession,
    *,
    kind: RegistryKind,
    row_id: str,
    user_id: str,
    note: str | None,
    settings: Settings | None = None,
) -> None:
    """Make the draft `row_id` live (spec sec 5.5), retiring the previous live
    row, when the gate allows it; else `GateRefused`. `NotAdmin` when the
    user is not an admin, `LookupError` when no such row exists.

    Refused when the row is not a draft; a model config fails
    `validate_model_config` (review-only operations too); or the draft's
    operation has an eval (`EVAL_FOR`) and the draft's LATEST eval run is
    missing, still running, or did not pass, or its evidence is stale
    (`is_stale`, spec sec 5.4: live's prompt or model versions for the
    operation, or the draft's fingerprint, changed since the eval recorded
    them). A review-only operation approves without an eval.

    The draft row and the operation's live rows are locked (FOR UPDATE)
    while the evidence is checked, and live is read twice: a concurrent
    approval or rollback that moved live while this waited is refused by
    that double read ("live changed concurrently"), or seen as stale. The
    one-live index is the last line only when the name has no live row at
    all (nothing to lock) -- either way, never two live rows.

    Writes the `llm_registry.approved` Audit event and NOTIFYs the resolvers
    (delivered on commit). Flushes, never commits: the caller owns the
    transaction, so the new live row, its Audit event and the NOTIFY commit
    together. Refused in prod (`PROD_REFUSAL`, spec sec 5.8)."""
    await _require_admin(session, user_id, "approve")
    _refuse_in_prod(settings)
    row = await _locked_row(session, kind, row_id)
    if row is None:
        raise LookupError(f"no {kind} version {row_id}")
    if row.status != "draft":
        raise GateRefused(f"only a draft can be approved; this version is {row.status}")
    _check_model_config(kind, row)
    op = operation_for(kind, row)
    if op is None:
        raise GateRefused(f"{kind} {_name(kind, row)!r} serves no known operation")
    live_now = await _live_versions(session, op)
    eval_run_id: str | None = None
    if EVAL_FOR.get(op) is not None:
        gate = await _eval_gate(session, kind, row, op, live_now)
        if gate.problem is not None:
            raise GateRefused(gate.problem)
        eval_run_id = gate.eval_id
    name = _name(kind, row)
    previous = live_now.get(f"{kind}:{name}")
    repo = LlmRegistryRepository(session)
    await _swap(session, lambda: repo.make_live(
        kind, row.id, user_id=user_id, eval_run_id=eval_run_id))
    record_audit(
        session, action=APPROVED, path=AuditPath.REGISTRY, subject_type=_subject(kind),
        subject_id=row.id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"Approved {kind} {name} v{row.version}"
                + (f" (was v{previous})" if previous is not None else "")
                + (f" on eval {eval_run_id}" if eval_run_id else ", review only"),
        details={"kind": kind, "name": name, "operation": op.value,
                 "versions": {"approved": row.version, "previous_live": previous},
                 "eval_run_id": eval_run_id, "note": note},
    )
    await notify(session)


async def rollback(
    session: AsyncSession,
    *,
    kind: RegistryKind,
    name_or_op: str,
    version: int,
    user_id: str,
) -> None:
    """Make the RETIRED `version` of prompt `name_or_op` (kind "prompt") or of
    operation `name_or_op`'s model config (kind "model") live again, retiring
    the current live row. No eval (spec sec 5.5: it was live before); a model
    config is still checked by `validate_model_config` first. `GateRefused`
    when refused (not retired, a bad model config, a name no operation uses,
    a concurrent change), `NotAdmin` for a non-admin, `LookupError` when
    there is no such version.

    Writes `llm_registry.rolled_back` and NOTIFYs; flushes, never commits
    (the caller owns the transaction)."""
    await _require_admin(session, user_id, "roll back")
    if kind == "prompt":
        row: PromptVersionRow | ModelConfigRow | None = (await session.scalars(
            select(PromptVersionRow).where(PromptVersionRow.prompt_name == name_or_op,
                                           PromptVersionRow.version == version)
            .with_for_update().execution_options(populate_existing=True))).first()
    else:
        row = (await session.scalars(
            select(ModelConfigRow).where(ModelConfigRow.operation == name_or_op,
                                         ModelConfigRow.version == version)
            .with_for_update().execution_options(populate_existing=True))).first()
    if row is None:
        raise LookupError(f"no {kind} {name_or_op} v{version}")
    if row.status != "retired":
        raise GateRefused(
            f"only a retired version can be rolled back to; v{version} is {row.status}")
    _check_model_config(kind, row)
    op = operation_for(kind, row)
    if op is None:
        raise GateRefused(f"{kind} {name_or_op!r} serves no known operation")
    live_now = await _live_versions(session, op)
    previous = live_now.get(f"{kind}:{name_or_op}")
    repo = LlmRegistryRepository(session)
    target = row.id
    await _swap(session, lambda: repo.rollback(kind, target, user_id=user_id))
    record_audit(
        session, action=ROLLED_BACK, path=AuditPath.REGISTRY, subject_type=_subject(kind),
        subject_id=row.id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"Rolled {kind} {name_or_op} back to v{version}"
                + (f" (was v{previous})" if previous is not None else ""),
        details={"kind": kind, "name": name_or_op,
                 "versions": {"restored": version, "previous_live": previous}},
    )
    await notify(session)


async def discard(
    session: AsyncSession,
    *,
    kind: RegistryKind,
    row_id: str,
    user_id: str,
    settings: Settings | None = None,
) -> None:
    """Discard the draft `row_id` (kept as `discarded`, so its number is never
    reused). Keyed by row id, as `approve` is: a draft is one row. Refused
    (`GateRefused`) for a row that is not a draft, `NotAdmin` for a
    non-admin;
    `LookupError` when there is no such row. Writes `llm_registry.discarded`.
    No NOTIFY: a draft is never served, so live did not change. Flushes,
    never commits (the caller owns the transaction). Refused in prod
    (`PROD_REFUSAL`, spec sec 5.8)."""
    await _require_admin(session, user_id, "discard")
    _refuse_in_prod(settings)
    row = await _locked_row(session, kind, row_id)
    if row is None:
        raise LookupError(f"no {kind} version {row_id}")
    if row.status != "draft":
        raise GateRefused(f"only a draft can be discarded; this version is {row.status}")
    await LlmRegistryRepository(session).discard_draft(kind, row.id)
    name = _name(kind, row)
    record_audit(
        session, action=DISCARDED, path=AuditPath.REGISTRY, subject_type=_subject(kind),
        subject_id=row.id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"Discarded the {kind} {name} draft v{row.version}",
        details={"kind": kind, "name": name, "version": row.version, "origin": row.origin},
    )


def _subject(kind: RegistryKind) -> str:
    return PROMPT_SUBJECT if kind == "prompt" else MODEL_SUBJECT


def _name(kind: RegistryKind, row: Any) -> str:
    return str(row.prompt_name if kind == "prompt" else row.operation)


async def _require_admin(session: AsyncSession, user_id: str, what: str) -> None:
    user = await session.get(AppUser, user_id)
    if user is None or not user.is_admin:
        raise NotAdmin(f"only an admin may {what} a registry version")


async def _locked_row(session: AsyncSession, kind: RegistryKind, row_id: str
                      ) -> PromptVersionRow | ModelConfigRow | None:
    """The row, locked FOR UPDATE and re-read (a concurrent change that
    committed while this waited is what is checked)."""
    if kind == "prompt":
        return (await session.scalars(
            select(PromptVersionRow).where(PromptVersionRow.id == row_id)
            .with_for_update().execution_options(populate_existing=True))).first()
    return (await session.scalars(
        select(ModelConfigRow).where(ModelConfigRow.id == row_id)
        .with_for_update().execution_options(populate_existing=True))).first()


def _check_model_config(kind: RegistryKind, row: Any) -> None:
    if kind == "model" and (problems := validate_model_config(row)):
        raise GateRefused("the model config cannot go live: " + "; ".join(problems))


@dataclass(frozen=True)
class GateStatus:
    """Where a draft stands at the gate, read without locks and without
    raising (R5's `GET /operations`, R6's screen). `approve` decides with the
    same logic (`_eval_gate`) under its locks.

    `eval_needed`: the operation is gated by an eval (`EVAL_FOR`); False for
    a review-only one. `latest_eval_*`: the draft's latest eval run, if any.
    `passed`: that run passed. `fresh`: its evidence still matches live and
    the draft (None when there is no finished run to judge). `problems`:
    why `approve` would refuse now -- empty when it would approve."""

    eval_needed: bool
    latest_eval_id: str | None
    latest_eval_status: str | None
    passed: bool
    fresh: bool | None
    problems: tuple[str, ...]

    @property
    def approvable(self) -> bool:
        return not self.problems


@dataclass(frozen=True)
class _EvalGate:
    eval_id: str | None
    status: str | None
    passed: bool
    fresh: bool | None
    problem: str | None


async def gate_status(session: AsyncSession, kind: RegistryKind, row: Any, *,
                      settings: Settings | None = None) -> GateStatus:
    """`approve`'s verdict on `row`, as data (see `GateStatus`). Reads only:
    no locks, no NOTIFY, never raises for a refusal. In prod `approve`
    refuses every draft (`PROD_REFUSAL`, spec sec 5.8), so the problems
    say so first -- the eval half is still reported, for the screen."""
    problems: list[str] = []
    if (settings or get_settings()).env == "prod":
        problems.append(PROD_REFUSAL)
    if row.status != "draft":
        problems.append(f"only a draft can be approved; this version is {row.status}")
    if kind == "model" and (config := validate_model_config(row)):
        problems.append("the model config cannot go live: " + "; ".join(config))
    op = operation_for(kind, row)
    if op is None:
        problems.append(f"{kind} {_name(kind, row)!r} serves no known operation")
        return GateStatus(False, None, None, False, None, tuple(problems))
    if EVAL_FOR.get(op) is None:
        return GateStatus(False, None, None, False, None, tuple(problems))
    gate = await _eval_gate(session, kind, row, op,
                            await _read_live_versions(session, op, lock=False))
    if gate.problem is not None:
        problems.append(gate.problem)
    return GateStatus(True, gate.eval_id, gate.status, gate.passed, gate.fresh,
                      tuple(problems))


async def _live_versions(session: AsyncSession, op: Operation) -> dict[str, int]:
    """Live's versions for `op` now, flat (`prompt:<name>`, `model:<op>`), as
    the eval job records them (`llm_eval_run.versions["live_versions"]`).
    The rows stay locked until the caller's transaction ends.

    Read twice: a lock wait on a row another transaction is moving off live
    returns without the row that took its place (it was not live in that
    statement's snapshot), so a second read, after the wait, sees what is
    live now. When the two differ, live moved under us: `GateRefused`."""
    first = await _read_live_versions(session, op)
    now = await _read_live_versions(session, op)
    if now != first:
        raise GateRefused(CONCURRENT)
    return now


async def _read_live_versions(session: AsyncSession, op: Operation, *,
                              lock: bool = True) -> dict[str, int]:
    pstmt = select(PromptVersionRow).where(
        PromptVersionRow.prompt_name.in_(prompts_of(op)), PromptVersionRow.status == "live"
    ).order_by(PromptVersionRow.prompt_name)
    prompts = await session.scalars(pstmt.with_for_update() if lock else pstmt)
    flat = {f"prompt:{r.prompt_name}": r.version for r in prompts}
    mstmt = select(ModelConfigRow).where(
        ModelConfigRow.operation == op.value, ModelConfigRow.status == "live")
    models = await session.scalars(mstmt.with_for_update() if lock else mstmt)
    flat |= {f"model:{r.operation}": r.version for r in models}
    return flat


async def _eval_gate(session: AsyncSession, kind: RegistryKind, row: Any, op: Operation,
                     live_now: Mapping[str, int]) -> _EvalGate:
    """The draft's latest eval run judged against `live_now`: `problem` is
    why it does not let the draft through (None when it passed on evidence
    that is still fresh). The one implementation of the eval half of the
    gate -- `approve` raises the problem, `gate_status` reports it.

    A run still queued or running past `EVAL_DEADLINE_SECONDS` is dead (its
    worker is gone; `start_eval` reaps it): it reads as failed with
    `ABANDONED`, never as still running."""
    found = (await session.execute(
        select(LlmEvalRun, eval_past_deadline().label("dead"))
        .where(LlmEvalRun.draft_row_id == row.id, LlmEvalRun.kind == kind)
        .order_by(LlmEvalRun.created_at.desc(), LlmEvalRun.id.desc()).limit(1))).first()
    if found is None:
        return _EvalGate(None, None, False, None,
                         f"no eval of this draft: {op.value} is gated by an eval; run one")
    latest, dead = found
    if latest.status in UNFINISHED:
        if not dead:
            return _EvalGate(latest.id, latest.status, False, None, "eval still running")
        return _EvalGate(latest.id, "failed", False, None,
                         f"the latest eval did not pass ({ABANDONED}); there is no override")
    verdict = latest.verdict or {}
    passed = latest.status == "passed" and verdict.get("passed") is True
    recorded = latest.versions or {}
    then = recorded.get("live_versions")
    fingerprint = recorded.get("draft_fingerprint")
    if not isinstance(then, Mapping) or not isinstance(fingerprint, str):
        fresh = False
        stale_why = ("the eval evidence is stale: the eval recorded no versions; "
                     "run a fresh eval")
    else:
        eval_versions = {str(k): v for k, v in then.items() if isinstance(v, int)}
        fresh = not is_stale(eval_versions, live_now, fingerprint, draft_fingerprint(kind, row))
        stale_why = ("the eval evidence is stale: live or the draft changed since "
                     "the eval; run a fresh eval")
    if not passed:
        drops = verdict.get("drops")
        why = latest.error or ("; ".join(str(d) for d in drops)
                               if isinstance(drops, list) and drops else "regressed")
        return _EvalGate(latest.id, latest.status, False, fresh,
                         f"the latest eval did not pass ({why}); there is no override")
    if not fresh:
        return _EvalGate(latest.id, latest.status, True, False, stale_why)
    return _EvalGate(latest.id, latest.status, True, True, None)


async def _swap(session: AsyncSession, change: Callable[[], Awaitable[None]]) -> None:
    """Run a repository change of live in a savepoint: a concurrent change
    that the one-live index catches becomes `GateRefused`, and the caller's
    transaction stays usable. Any other integrity error is re-raised."""
    try:
        async with session.begin_nested():
            await change()
    except IntegrityError as exc:
        if _constraint_name(exc) not in ONE_LIVE_INDEXES:
            raise
        log.warning("llm_registry.live_changed_concurrently", error=repr(exc.orig))
        raise GateRefused(CONCURRENT) from exc


def _constraint_name(exc: IntegrityError) -> str | None:
    """The violated constraint's name: on the driver error the DBAPI adapter
    wraps (asyncpg's `constraint_name`), or on the adapter itself."""
    for err in (exc.orig, getattr(exc.orig, "__cause__", None)):
        name = getattr(err, "constraint_name", None)
        if isinstance(name, str):
            return name
    return None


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
    rows = await LlmRegistryRepository(session).approved_versions(since)
    user_ids = {r.approved_by for r in rows if r.approved_by is not None}
    emails = {u.id: u.email for u in (await session.scalars(
        select(AppUser).where(AppUser.id.in_(user_ids)))).all()} if user_ids else {}
    eval_ids = {r.eval_run_id for r in rows if r.eval_run_id is not None}
    evals = {e.id: e for e in (await session.scalars(
        select(LlmEvalRun).where(LlmEvalRun.id.in_(eval_ids)))).all()} if eval_ids else {}
    versions: list[dict[str, Any]] = []
    for row in rows:
        assert row.approved_at is not None  # `approved_versions` selects approved rows
        kind: RegistryKind = "prompt" if isinstance(row, PromptVersionRow) else "model"
        entry: dict[str, Any] = {"kind": kind, "name_or_op": _name(kind, row),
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
        await _require_admin(session, user_id, "import")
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
    approvers = {u.email: u.id for u in (await session.scalars(
        select(AppUser).where(AppUser.email.in_(emails)))).all()} if emails else {}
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
        await _swap(session, partial(repo.insert_imported, row, live=live))
        record_audit(
            session, action=PROMOTED, path=AuditPath.REGISTRY, subject_type=_subject(item.kind),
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
