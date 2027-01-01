"""documents: Report intake, artifact storage keys and reads, the stage framework
(stage contract, registry, DAG resolver, `run_stage`) and the document-level
stages (OCR through the structure graph), with their pure domain in `domain/`.

The public API of this module: what other modules use, and nothing more. Never ORM
models (`StageStatus`, a StrEnum in `models`, is not one), never routers (the
composition root imports `router` directly). The pure domain types are public
through `fdi.modules.documents.domain`.

The names load on first use (PEP 562), not when the package is imported. A lower
module's repository reads `fdi.modules.documents.models` for an Option-1 join
(audit's `repositories.log` summarises Reports and backfills their events).
Importing that file runs this `__init__` first. If `__init__` loaded the stage
framework and the repositories eagerly, they would import usage (and through it
llmops) and the artifact store while audit is still half-initialised: an import
cycle. Loading lazily keeps `import fdi.modules.documents.models` light, and the
public names stay the same.
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Request dependencies (artifact store, stage resolver, step dispatcher).
    from fdi.modules.documents.dependencies import (
        DispatcherDep,
        ReportStatusesDep,
        ResolverDep,
        StoreDep,
    )

    # Where a Report's stored results are (the Company side erases them).
    from fdi.modules.documents.domain.keys import artifact_prefix
    from fdi.modules.documents.domain.lanes import Lanes

    # The stage lifecycle states (a StrEnum, not an ORM class; R11.1): the company
    # registry reads a Report's readiness from its latest stage-run statuses.
    from fdi.modules.documents.models import StageStatus

    # The stage framework: other modules' stages register into REGISTRY and run
    # with a StageContext; the worker and the company registry resolve and run them.
    from fdi.modules.documents.pipeline.effects import LeaseCheck, effect_access, is_effect
    from fdi.modules.documents.pipeline.failed_calls import FailedCalls
    from fdi.modules.documents.pipeline.failures import (
        BreakerRules,
        FailureKind,
        RetryRules,
        StepFailure,
    )
    from fdi.modules.documents.pipeline.filling import can_be_filled
    from fdi.modules.documents.pipeline.registry import REGISTRY
    from fdi.modules.documents.pipeline.resolver import DagResolver
    from fdi.modules.documents.pipeline.run import run_stage
    from fdi.modules.documents.pipeline.stage import StageContext

    # Repositories: the stage-run registry (with its usage-cost reads) and intake.
    from fdi.modules.documents.repositories.documents import DocumentRepository
    from fdi.modules.documents.repositories.registry import RegistryRepository

    # What a person is told about a Report's processing, and its Retry.
    from fdi.modules.documents.schemas import ProcessingOut

    # Services: intake, the source-file key, artifact reads, processing requests and
    # sending the steps they queue.
    from fdi.modules.documents.services.artifacts import read_artifact, read_artifacts
    from fdi.modules.documents.services.batches import (
        BatchRefused,
        NoSuchBatch,
        add_reports,
        add_upload_to_batch,
        check_batch_open,
    )
    from fdi.modules.documents.services.dispatching import (
        DispatchLimits,
        StepDispatcher,
        close_open_steps,
        dispatch_due,
        repair_runs,
        sweep_lost_steps,
    )
    from fdi.modules.documents.services.intake import (
        delete_source,
        document_key,
        intake_document,
    )
    from fdi.modules.documents.services.outages import stop_waiting_steps
    from fdi.modules.documents.services.processing import (
        HeldByBatch,
        NoSuchRun,
        ReportBusy,
        RequestedRun,
        request_processing,
    )
    from fdi.modules.documents.services.processing_health import (
        processing_backlog,
        services_away,
        stopped_lately,
    )
    from fdi.modules.documents.services.report_facts import steps_of_report
    from fdi.modules.documents.services.report_retry import NothingToRetry, retry_processing
    from fdi.modules.documents.services.report_statuses import ReportStatuses, StatusSettings
    from fdi.modules.documents.services.status import public_failure

    # Stages other modules run directly (the company registry re-runs basis).
    from fdi.modules.documents.stages.basis import BasisStage

_EXPORTS: dict[str, str] = {
    "DispatcherDep": "fdi.modules.documents.dependencies",
    "ResolverDep": "fdi.modules.documents.dependencies",
    "StoreDep": "fdi.modules.documents.dependencies",
    "artifact_prefix": "fdi.modules.documents.domain.keys",
    "StageStatus": "fdi.modules.documents.models",
    "LeaseCheck": "fdi.modules.documents.pipeline.effects",
    "effect_access": "fdi.modules.documents.pipeline.effects",
    "is_effect": "fdi.modules.documents.pipeline.effects",
    "FailedCalls": "fdi.modules.documents.pipeline.failed_calls",
    "BreakerRules": "fdi.modules.documents.pipeline.failures",
    "FailureKind": "fdi.modules.documents.pipeline.failures",
    "RetryRules": "fdi.modules.documents.pipeline.failures",
    "StepFailure": "fdi.modules.documents.pipeline.failures",
    "REGISTRY": "fdi.modules.documents.pipeline.registry",
    "DagResolver": "fdi.modules.documents.pipeline.resolver",
    "run_stage": "fdi.modules.documents.pipeline.run",
    "StageContext": "fdi.modules.documents.pipeline.stage",
    "DocumentRepository": "fdi.modules.documents.repositories.documents",
    "RegistryRepository": "fdi.modules.documents.repositories.registry",
    "read_artifact": "fdi.modules.documents.services.artifacts",
    "BatchRefused": "fdi.modules.documents.services.batches",
    "NoSuchBatch": "fdi.modules.documents.services.batches",
    "add_reports": "fdi.modules.documents.services.batches",
    "add_upload_to_batch": "fdi.modules.documents.services.batches",
    "check_batch_open": "fdi.modules.documents.services.batches",
    "Lanes": "fdi.modules.documents.domain.lanes",
    "DispatchLimits": "fdi.modules.documents.services.dispatching",
    "StepDispatcher": "fdi.modules.documents.services.dispatching",
    "close_open_steps": "fdi.modules.documents.services.dispatching",
    "dispatch_due": "fdi.modules.documents.services.dispatching",
    "repair_runs": "fdi.modules.documents.services.dispatching",
    "sweep_lost_steps": "fdi.modules.documents.services.dispatching",
    "delete_source": "fdi.modules.documents.services.intake",
    "document_key": "fdi.modules.documents.services.intake",
    "intake_document": "fdi.modules.documents.services.intake",
    "stop_waiting_steps": "fdi.modules.documents.services.outages",
    "processing_backlog": "fdi.modules.documents.services.processing_health",
    "services_away": "fdi.modules.documents.services.processing_health",
    "stopped_lately": "fdi.modules.documents.services.processing_health",
    "HeldByBatch": "fdi.modules.documents.services.processing",
    "NoSuchRun": "fdi.modules.documents.services.processing",
    "ReportBusy": "fdi.modules.documents.services.processing",
    "RequestedRun": "fdi.modules.documents.services.processing",
    "request_processing": "fdi.modules.documents.services.processing",
    "ReportStatusesDep": "fdi.modules.documents.dependencies",
    "can_be_filled": "fdi.modules.documents.pipeline.filling",
    "NothingToRetry": "fdi.modules.documents.services.report_retry",
    "retry_processing": "fdi.modules.documents.services.report_retry",
    "steps_of_report": "fdi.modules.documents.services.report_facts",
    "ProcessingOut": "fdi.modules.documents.schemas",
    "ReportStatuses": "fdi.modules.documents.services.report_statuses",
    "StatusSettings": "fdi.modules.documents.services.report_statuses",
    "read_artifacts": "fdi.modules.documents.services.artifacts",
    "public_failure": "fdi.modules.documents.services.status",
    "BasisStage": "fdi.modules.documents.stages.basis",
}


def __getattr__(name: str) -> object:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """The public names even before first use (`dir()` would otherwise miss them)."""
    return sorted(set(globals()) | set(__all__))


__all__ = [
    # dependencies
    "DispatcherDep",
    "ResolverDep",
    "StoreDep",
    # stage lifecycle states (a StrEnum)
    "StageStatus",
    # stage framework
    "REGISTRY",
    "BreakerRules",
    "DagResolver",
    "FailureKind",
    "LeaseCheck",
    "RetryRules",
    "StageContext",
    "StepFailure",
    "FailedCalls",
    "effect_access",
    "is_effect",
    "run_stage",
    # repositories
    "DocumentRepository",
    "RegistryRepository",
    # services
    "BatchRefused",
    "DispatchLimits",
    "HeldByBatch",
    "NoSuchBatch",
    "NoSuchRun",
    "ReportBusy",
    "RequestedRun",
    "StepDispatcher",
    "add_reports",
    "add_upload_to_batch",
    "artifact_prefix",
    "check_batch_open",
    "close_open_steps",
    "delete_source",
    "dispatch_due",
    "document_key",
    "intake_document",
    "read_artifact",
    "repair_runs",
    "request_processing",
    "stop_waiting_steps",
    "sweep_lost_steps",
    # what an operator is alerted to
    "Lanes",
    "processing_backlog",
    "services_away",
    "stopped_lately",
    # a Report's status and its Retry
    "NothingToRetry",
    "ProcessingOut",
    "ReportStatuses",
    "ReportStatusesDep",
    "StatusSettings",
    "can_be_filled",
    "public_failure",
    "read_artifacts",
    "retry_processing",
    "steps_of_report",
    # stages
    "BasisStage",
]
