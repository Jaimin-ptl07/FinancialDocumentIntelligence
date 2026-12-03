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
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from decimal import Decimal
from types import MappingProxyType
from typing import Any, Literal, Protocol

import asyncpg
import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.audit import ActorKind, AuditPath
from fdi.core.llm_call import ModelChoice, Operation, Prompt
from fdi.pipeline import agent_prompts
from fdi.platform.config import Settings
from fdi.platform.db.audit_repository import record_audit
from fdi.platform.db.llm_registry_repository import LlmRegistryRepository

log = structlog.get_logger(__name__)

# Serialises concurrent seeds (two `migrate` runs, a seed beside a boot).
SEED_LOCK_KEY = 7_117_117
MAX_CODE_REVISION = 40  # llm_prompt_version.code_revision is varchar(40)
PROMPT_SUBJECT = "llm_prompt_version"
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
    *,
    code_revision: str | None,
) -> SeedReport:
    """Seed the live versions from code and turn changed code prompts into
    drafts (every in-code Prompt, read from `agent_prompts.ALL_PROMPTS` at call time).

    In prod (spec sec 5.8: no drafting there; promoted versions keep their
    name, number and hash) only missing names/operations are seeded; a prompt
    whose code differs from the registry is logged, never drafted."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": SEED_LOCK_KEY})
    repo = LlmRegistryRepository(session)
    report = SeedReport()
    for prompt in agent_prompts.ALL_PROMPTS:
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
            session, action=DRAFT_DISCARDED, path=AuditPath.RESEARCH,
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
        session, action=CODE_DRAFT, path=AuditPath.RESEARCH,
        subject_type=PROMPT_SUBJECT, subject_id=row.id, user_id=None,
        actor_kind=ActorKind.SYSTEM,
        summary=f"Prompt {prompt.name} changed in code: draft v{row.version} "
                f"{'updated' if updated else 'created'}",
        details={"prompt_name": prompt.name, "version": row.version, "hash": row.hash,
                 "code_revision": code_revision},
    )


# --- model-config rules and prices (R3) -----------------------------------

MAX_TEMPERATURE = 2.0  # Azure OpenAI's chat-completions range is 0..2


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
STALE_CACHE_FACTOR = 10  # a failed refresh may serve a cache up to 10x refresh_seconds old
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


def fallback_versions(settings: Settings) -> PinnedVersions:
    """The in-code prompts and the settings model: what the seed writes."""
    choice = ModelChoice(
        version=1, deployment=settings.gpt_deployment, model=settings.gpt_model,
        temperature=0.0, input_usd_per_mtok=settings.llm_input_cost_per_mtok_usd,
        output_usd_per_mtok=settings.llm_output_cost_per_mtok_usd)
    return PinnedVersions(
        prompts={p.name: p for p in agent_prompts.ALL_PROMPTS},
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
    """The asyncpg DSN of a SQLAlchemy URL (drop the `+asyncpg` driver)."""
    return database_url.replace("+asyncpg", "", 1)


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
    (polling only); the LISTEN connection belongs to a task of the loop that
    started it and is closed when that task ends."""

    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        refresh_seconds: float = 30.0,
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
        self._listener: Any = None
        self._listen_task: asyncio.Task[None] | None = None
        self._next_listen_at = 0.0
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

    def on_notify(self) -> None:
        self._generation += 1
        self._valid = False

    async def close(self) -> None:
        self._bind_loop()
        self._closed = True  # no reconnect after close
        task, self._listen_task = self._listen_task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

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
            self._listen_task = None
            self._next_listen_at = 0.0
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
        """Start the LISTEN connection in the background, never awaited here."""
        if self._listen_dsn is None:
            if not self._warned_polling_only:
                self._warned_polling_only = True
                log.info("llm_registry.polling_only")
            return
        if self._closed or self._listener is not None:
            return
        if self._listen_task is not None and not self._listen_task.done():
            return
        now = time.monotonic()
        if now < self._next_listen_at:
            return
        self._next_listen_at = now + self._refresh
        self._listen_task = asyncio.get_running_loop().create_task(self._start_listener())

    async def _start_listener(self) -> None:
        """Own the LISTEN connection for its whole life: connect, then wait until
        cancelled (close(), or asyncio.run's shutdown) or the connection drops,
        and always release the socket in `finally`."""
        assert self._listen_dsn is not None
        conn: Any = None
        try:
            conn = await asyncio.wait_for(
                asyncpg.connect(self._listen_dsn), LISTEN_CONNECT_TIMEOUT)
            await conn.add_listener(NOTIFY_CHANNEL, self._on_listen)
            if self._closed:
                return
            lost: asyncio.Future[None] = asyncio.get_running_loop().create_future()

            def on_lost(*_a: object) -> None:
                if not lost.done():
                    lost.set_result(None)

            conn.add_termination_listener(on_lost)
            self._listener = conn
            self.on_notify()  # anything changed before LISTEN began is not cached
            await lost
            if not self._closed:
                log.warning("llm_registry.listen_dropped")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - polling still bounds staleness
            log.warning("llm_registry.listen_failed", error=repr(exc))
        finally:
            if self._listener is conn:
                self._listener = None
            if conn is not None:
                await self._release(conn)

    @staticmethod
    async def _release(conn: Any) -> None:
        """Close the connection, or terminate it when closing hangs or fails."""
        try:
            await asyncio.wait_for(asyncio.shield(conn.close()), LISTEN_CLOSE_TIMEOUT)
        except BaseException:  # noqa: BLE001 - incl. a cancel while closing
            with contextlib.suppress(Exception):
                conn.terminate()

    def _on_listen(self, *_args: object) -> None:
        self.on_notify()
