"""The registry's resolver (registry R2, #118; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.2):
`LlmRegistry.pin()` returns the live versions (cached `refresh_seconds`,
invalidated by a Postgres NOTIFY on `fdi_llm_registry`), falling back to the
in-code prompts and the settings model when the registry is unreadable --
never to a draft.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Final, Literal, Protocol

import structlog
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.config import Settings
from fdi.infrastructure.db.listener import PgListener
from fdi.modules.llmops.repository import LlmRegistryRepository
from fdi.shared.llm.call import ModelChoice, Operation, Prompt

log = structlog.get_logger(__name__)

# --- the resolver (R2) ---------------------------------------------------

NOTIFY_CHANNEL = "fdi_llm_registry"
DEFAULT_REFRESH_SECONDS: Final = 30.0
STALE_CACHE_FACTOR = 10  # a failed refresh may serve a cache up to 10x refresh_seconds old
# The longest a worker's resolver (at the default refresh) may keep pinning a
# model config after it was retired: its refresh window, stretched to the
# stale-cache limit when refreshes fail. The spend cap keeps pricing a config
# retired this recently (`fdi.modules.usage.service.admit_spend`).
RETIRED_PRICE_WINDOW_SECONDS: Final = STALE_CACHE_FACTOR * DEFAULT_REFRESH_SECONDS
# The longest one registry read may take, its waits on Postgres included. The
# engine sets no statement timeout, so without it a read behind a table lock or
# a dead connection never returns (#174).
READ_TIMEOUT: Final = 10.0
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
    it; a failed registry read is remembered for one refresh window. No read
    takes longer than `read_timeout`: one that does has failed.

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
        read_timeout: float = READ_TIMEOUT,
        source_factory: SourceFactory = LlmRegistryRepository,
    ) -> None:
        self._sessions = session_factory
        self._refresh = refresh_seconds
        self._read_timeout = read_timeout
        self._fallback = fallback  # per-name fill-ins where the registry has no row
        self._degraded_fallback = degraded_versions(fallback)  # an outage's answer
        self._listen_dsn = listen_dsn
        self._source_factory = source_factory
        self._cache: PinnedVersions | None = None
        self._cached_at = 0.0
        self._valid = False
        self._generation = 0
        self._lock = asyncio.Lock()
        self._abandoned: set[asyncio.Future[Any]] = set()  # reads given up on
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
                pinned = await self._bounded(self._load_live(first_pin_checks=True))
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
        """The live versions with the named drafts in place. Raises when a
        draft is not one, or the registry cannot be read (`TimeoutError` when
        it does not answer in time): never a fallback."""
        self._bind_loop()
        return await self._bounded(self._load_overrides(overrides))

    async def _load_overrides(self, overrides: Overrides) -> PinnedVersions:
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

        async def read() -> None:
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

        try:
            await self._bounded(read())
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

    async def _bounded[T](self, read: Coroutine[Any, Any, T]) -> T:
        """`read`'s answer, or `TimeoutError` after `read_timeout`. A read
        given up on is cancelled but not waited for (`asyncio.timeout` would
        wait): on a dead connection the driver's clean-up hangs as the read
        did. Its task ends with its clean-up, or with the loop."""
        task = asyncio.ensure_future(read)
        try:
            await asyncio.wait({task}, timeout=self._read_timeout)
            if task.done():
                return task.result()
            raise TimeoutError(f"no answer from the registry in {self._read_timeout:g}s")
        finally:
            if not task.done():
                self._abandoned.add(task)  # the loop holds tasks only weakly
                task.add_done_callback(self._forget)
                task.cancel()

    def _forget(self, task: asyncio.Future[Any]) -> None:
        self._abandoned.discard(task)
        if not task.cancelled():
            task.exception()  # retrieved: never "exception was never retrieved"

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
