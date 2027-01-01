"""The company registry: the one interface to Companies and the Reports filed
under them (ADR-0003).

The worker (after the issuer stage), the backfill and the API all call
`CompanyRegistry`; none of them touch the company tables. Identification
itself is `fdi.modules.companies.domain.issuer` (pure) materialised by the issuer stage; this
module only acts on its verdict:

* a confident CIN that is already known -> file the Report under it;
* a confident CIN that is new -> create the Company, then file the Report;
* anything else (no CIN, no clear winner, no issuer artifact) -> leave the
  Report under NO Company and say why. A Company is never created on a
  guess, nor from a name alone (design §6.1).

Resolving also records the Report's metadata from the same artifact (S2.2):
its Fiscal year and period, report type, link status and link method (`cin`).
`linked` means filed on a confident CIN (or by an Invitee);
`awaiting_confirmation` means the Report prints something about its issuer --
CINs with no clear winner, or company names but no CIN -- and waits, with
those candidates and the reason, for an Invitee; `unidentified` means it
prints neither. Neither of the last two is ever under a Company unless an
Invitee put it there. Statement bases are never stored: `company_reports`
reads them from the basis segmentation each time ("bases present").

An Invitee may also upload a Report INTO a Company (UX2, #83:
`assert_upload`): the Report is filed under it at once, link method
`asserted_by_invitee`. Resolving it later checks that word against the CIN
the Report prints: the same CIN confirms it (method `cin`); no confident CIN
leaves the Invitee's word standing; a different CIN puts the Report into
awaiting confirmation under the Company it was uploaded to -- never silently
re-filed -- with a `cin_mismatch` change and a `report.link_disputed` Audit
event.

One Report stands for a Company, Fiscal year and type, and another never
takes its place unasked (#183, ADR-0020). A Report that resolves onto a year
another one already holds awaits confirmation under that Company: shown, not
used. Filing it there anyway -- `link_report`, `correct_fiscal_year`, or an
upload that states the year -- raises `ReportExists` unless the call names the
Report it `replaces`. A new version of the same Report (same `doc_key`) asks
nothing, and Reports already filed are never re-judged.

An Invitee confirms or corrects a Report's Company (`link_report`) and
Fiscal year (`correct_fiscal_year`) here too (S2.3). Either is marked
`confirmed_by_invitee` and logged with who and when (append-only), and
resolving the Report again -- re-processing, backfill -- never overwrites it.

An application service over companies' repositories and pure domain, like
`fdi.modules.companies.services.crossdoc`.
"""

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.audit import record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.companies.domain.issuer import fiscal_year_period
from fdi.modules.companies.domain.names import (
    IDENTIFIER_KINDS,
    identifier_key,
    is_same_name,
    matches_initialism,
    matches_query,
    misspelling_distance,
    normalize_cin,
    normalize_identifier,
)
from fdi.modules.companies.models import Company, CompanyChange, CompanyIdentifier, ReportLinkChange
from fdi.modules.companies.repositories.companies import CompanyRepository
from fdi.modules.companies.services.reports import (
    AWAITING_CONFIRMATION,
    CHANGE_ASSERT,
    CHANGE_CIN_MISMATCH,
    CHANGE_REPLACE,
    LINK_METHOD_ASSERTED,
    LINK_METHOD_CIN,
    LINK_METHOD_INVITEE,
    LINKED,
    REPORT_TYPE_ANNUAL,
    REPORT_TYPES,
    ChangeView,
    CinCandidate,
    CompanyResolution,
    CompanySummary,
    CompanyView,
    ExistingReport,
    IdentifierView,
    LinkCandidates,
    ReportLink,
    ReportView,
    cin_candidates,
    iso_date,
    link_status_for,
    name_candidates,
    processing_status,
    str_or_none,
)
from fdi.modules.companies.stages.issuer import ISSUER_STAGE, IssuerStage
from fdi.modules.documents import (
    REGISTRY,
    BasisStage,
    DagResolver,
    RegistryRepository,
    StageStatus,
    read_artifact,
    read_artifacts,
    steps_of_report,
)
from fdi.modules.documents.domain.basis import bases_present
from fdi.modules.documents.models import Document

# Where an upload's Processing run starts.
FIRST_STAGE: Final = "ocr"

# --- hand curation and finding a Company (S2.4) ------------------------------


class CompanyCurationError(Exception):
    """A manual change the registry refused; the message says why."""


class InvalidCompanyInput(CompanyCurationError):
    """A malformed CIN, name or identifier."""


class CompanyConflict(CompanyCurationError):
    """The CIN or (type, value) identifier already belongs to a Company."""


class ReportExists(CompanyConflict):
    """The Company already has a Report for this Fiscal year and type, and the
    caller did not say that the new one replaces it (ADR-0020)."""

    def __init__(self, company_name: str, existing: ExistingReport) -> None:
        self.existing = existing
        super().__init__(
            f"{_already_filed(company_name, existing)}. Confirm that this one replaces it, "
            "or give this one another Company or Fiscal year"
        )


class UnknownCompany(CompanyCurationError):
    """A Report cannot be filed under a Company that does not exist."""


def _existing(doc: Document) -> ExistingReport:
    return ExistingReport(doc_id=doc.id, filename=doc.filename,
                          fiscal_year=doc.fiscal_year or "", version=doc.version,
                          uploaded_at=doc.created_at)


def _already_filed(company_name: str, existing: ExistingReport) -> str:
    return (f"{company_name} already has a Report for {existing.fiscal_year}: "
            f"{existing.filename or existing.doc_id}")


def _waits_behind(company_name: str, existing: ExistingReport) -> str:
    """Why a Report whose place is taken awaits confirmation."""
    return (f"{_already_filed(company_name, existing)}. It stays in use until you confirm "
            "that this one replaces it, or correct this one's Company or Fiscal year.")


def _identifier_view(row: CompanyIdentifier) -> IdentifierView:
    return IdentifierView(id=row.id, kind=row.kind, value=row.value)


def _change_view(change: CompanyChange, email: str) -> ChangeView:
    return ChangeView(
        action=change.action, invitee_id=change.invitee_id, invitee_email=email,
        at=change.at, detail=dict(change.detail),
    )


def _report_change_view(change: ReportLinkChange, email: str) -> ChangeView:
    return ChangeView(
        action=change.action, invitee_id=change.invitee_id, invitee_email=email,
        at=change.at, detail=dict(change.detail),
    )


def _clean_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not cleaned:
        raise InvalidCompanyInput("a Company needs a name")
    return cleaned


def _clean_cin(cin: str) -> str:
    canonical = normalize_cin(cin)
    if canonical is None:
        raise InvalidCompanyInput(f"{cin!r} is not a 21-character CIN")
    return canonical


def _company_view(company: Company) -> CompanyView:
    return CompanyView(id=company.id, cin=company.cin, name=company.name, sector=company.sector)


def _clean_sector(sector: str | None) -> str | None:
    cleaned = " ".join(sector.split()) if sector is not None else ""
    return cleaned or None


class _Unset:
    """`update_company`'s "leave the sector as it is" (None clears it)."""


UNSET = _Unset()


class CompanyRegistry:
    """The caller owns the transaction: `resolve_report` flushes, the caller
    commits."""

    def __init__(self, session: AsyncSession, store: ArtifactStore) -> None:
        self._s = session
        self._store = store
        self._companies = CompanyRepository(session)

    async def resolve_report(
        self, doc_id: str, *, issuer: Mapping[str, object] | None = None
    ) -> ReportLink:
        """File one Report under its Company from its issuer artifact: `issuer`, or
        else the latest one stored.
        Idempotent: resolving an already-filed Report files it again under
        the same Company."""
        if issuer is None:
            issuer = await read_artifact(
                RegistryRepository(self._s), self._store, doc_id, ISSUER_STAGE)
        if issuer is None:
            return ReportLink(
                doc_id=doc_id, company_id=None, cin=None, created_company=False,
                reason="the issuer stage has not run",
            )
        link_status = link_status_for(issuer)
        await self._companies.lock_report(doc_id)
        before = await self._companies.report(doc_id)
        if before is None:
            return ReportLink(
                doc_id=doc_id, company_id=None, cin=None, created_company=False,
                reason="there is no such Report",
            )
        # Where it is filed already. Read now: `before` is the live row, which
        # the coverage below rewrites.
        place = (before.company_id, before.fiscal_year)
        settled = place if before.link_status != AWAITING_CONFIRMATION else None
        # What an Invitee set is theirs: the writes below skip a Fiscal year
        # or a link made `confirmed_by_invitee`, in the UPDATE itself, so a
        # resolution racing an Invitee's confirm cannot undo it either.
        await self._companies.set_report_coverage(
            doc_id,
            fiscal_year=str_or_none(issuer.get("fiscal_year")),
            period_start=iso_date(issuer.get("period_start")),
            period_end=iso_date(issuer.get("period_end")),
            report_type=before.report_type or REPORT_TYPE_ANNUAL,
            fiscal_year_method=None,
            keep_method=LINK_METHOD_INVITEE,
        )
        doc = await self._companies.report(doc_id)
        if doc is None:
            return ReportLink(
                doc_id=doc_id, company_id=None, cin=None, created_company=False,
                reason="there is no such Report",
            )
        fiscal_year = doc.fiscal_year
        if doc.link_method == LINK_METHOD_INVITEE:
            return await self._keep_filed(doc, settled)
        if doc.link_method == LINK_METHOD_ASSERTED and doc.company_id is not None:
            return await self._check_assertion(doc, issuer, settled)
        reason = str(issuer.get("reason", ""))
        cin = issuer.get("cin")
        name = issuer.get("issuer_name")
        if not isinstance(cin, str) or not isinstance(name, str):
            # No confident issuer: filed under no Company, whatever an
            # earlier resolution filed it under.
            if not await self._companies.set_report_link(
                doc_id, company_id=None, link_status=link_status, link_method=None,
                keep_method=LINK_METHOD_INVITEE,
            ):
                return await self._kept_now(doc_id)
            return ReportLink(
                doc_id=doc_id, company_id=None, cin=None, created_company=False,
                reason=reason, link_status=link_status, fiscal_year=fiscal_year,
                candidates=(
                    await self._candidates(issuer)
                    if link_status == AWAITING_CONFIRMATION else None
                ),
            )
        company, created = await self._companies.get_or_create_by_cin(cin=cin, name=name)
        waits = await self._waits(doc, company, settled)
        link_status = LINKED if waits is None else AWAITING_CONFIRMATION
        if not await self._companies.set_report_link(
            doc_id, company_id=company.id, link_status=link_status,
            link_method=LINK_METHOD_CIN, keep_method=LINK_METHOD_INVITEE,
        ):
            return await self._kept_now(doc_id)
        return ReportLink(
            doc_id=doc_id, company_id=company.id, cin=cin, created_company=created,
            reason=waits or reason, link_status=link_status, fiscal_year=fiscal_year,
            candidates=(await self._candidates(issuer, asserted=company)
                        if waits is not None else None),
        )

    # --- one Report per Company, Fiscal year and type (#183, ADR-0020) ------

    async def _standing(
        self, company_id: str, *, doc_id: str | None, doc_key: str | None,
        fiscal_year: str | None, report_type: str | None,
    ) -> Document | None:
        """The OTHER Report that holds this place in the Company's history,
        or None when it is free -- or held by a version of the same Report
        (same `doc_key`), which a new version replaces unasked (S2.6)."""
        if fiscal_year is None:
            return None
        current = await self._companies.current_report(
            company_id, fiscal_year=fiscal_year,
            report_type=report_type or REPORT_TYPE_ANNUAL, without=doc_id,
        )
        if current is None or (current.doc_key or current.id) == (doc_key or doc_id):
            return None
        return current

    async def _standing_against(
        self, doc: Document, company_id: str, fiscal_year: str | None
    ) -> Document | None:
        return await self._standing(
            company_id, doc_id=doc.id, doc_key=doc.doc_key, fiscal_year=fiscal_year,
            report_type=doc.report_type,
        )

    async def _waits(
        self, doc: Document, company: Company, settled: tuple[str | None, str | None] | None
    ) -> str | None:
        """Why resolving this Report must not file it under `company` yet:
        another Report holds its Fiscal year there. None when it may be filed,
        and for a Report already filed in this very place -- one that clashed
        before #183 is left as it is. Locks the Company: of two Reports
        for one year resolving at once, the second sees the first."""
        await self._companies.lock_for_update(company.id)
        if settled == (company.id, doc.fiscal_year):
            return None
        standing = await self._standing_against(doc, company.id, doc.fiscal_year)
        if standing is None:
            return None
        existing = _existing(standing)
        reason = _waits_behind(company.name, existing)
        if doc.link_status != AWAITING_CONFIRMATION:
            # Recorded once, when it starts to wait -- not on every re-read.
            record_audit(
                self._s, action="report.link_disputed", path=AuditPath.FILINGS,
                subject_type="report", subject_id=doc.id, company_id=company.id,
                user_id=None, actor_kind=ActorKind.SYSTEM,
                summary=f"Report {doc.filename or doc.id} awaits confirmation: "
                        f"{_already_filed(company.name, existing)}",
                details={"company_id": company.id, "fiscal_year": existing.fiscal_year,
                         "existing_report_id": existing.doc_id},
            )
        return reason

    async def _keep_filed(
        self, doc: Document, settled: tuple[str | None, str | None] | None
    ) -> ReportLink:
        """A Report an Invitee filed keeps its Company. But when they filed it
        before its Fiscal year was read, the year may turn out to be taken:
        then it waits there, like any other."""
        company = await self._companies.get(doc.company_id) if doc.company_id else None
        if company is None:
            return self._kept(doc)
        waits = await self._waits(doc, company, settled)
        link_status = LINKED if waits is None else AWAITING_CONFIRMATION
        if link_status == doc.link_status and waits is None:
            return self._kept(doc)
        await self._companies.set_report_link(
            doc.id, company_id=company.id, link_status=link_status,
            link_method=LINK_METHOD_INVITEE,
        )
        return ReportLink(
            doc_id=doc.id, company_id=company.id, cin=None, created_company=False,
            reason=waits or "filed by an Invitee", link_status=link_status,
            fiscal_year=doc.fiscal_year,
        )

    async def _replace(self, doc: Document, standing: Document, *, invitee_id: str) -> None:
        """Record that an Invitee confirmed `doc` replaces `standing`: from
        this moment it is the newer of the two (`CompanyRepository._history`)."""
        await self._companies.record_report_change(
            doc.id, invitee_id=invitee_id, action=CHANGE_REPLACE,
            detail={"replaces": standing.id, "fiscal_year": standing.fiscal_year,
                    "company_id": standing.company_id},
        )

    async def _check_assertion(
        self, doc: Document, issuer: Mapping[str, object],
        settled: tuple[str | None, str | None] | None,
    ) -> ReportLink:
        """Check the Company an Invitee uploaded the Report into against the
        CIN it prints (UX2, #83). Never re-files it on its own."""
        asserted = await self._companies.get(doc.company_id) if doc.company_id else None
        if asserted is None:  # the FK makes this unreachable; be explicit anyway
            return self._kept(doc)
        cin = issuer.get("cin")
        name = issuer.get("issuer_name")
        if not isinstance(cin, str) or not isinstance(name, str):
            # Nothing confident printed to contradict the Invitee: their word
            # stands (and a dispute an earlier reading raised is cleared).
            waits = await self._waits(doc, asserted, settled)
            link_status = LINKED if waits is None else AWAITING_CONFIRMATION
            if not await self._companies.set_report_link(
                doc.id, company_id=asserted.id, link_status=link_status,
                link_method=LINK_METHOD_ASSERTED, keep_method=LINK_METHOD_INVITEE,
            ):
                return await self._kept_now(doc.id)
            return ReportLink(
                doc_id=doc.id, company_id=asserted.id, cin=None, created_company=False,
                reason=waits or ("uploaded into this Company by an Invitee; the Report "
                                 "prints no CIN that says otherwise"),
                link_status=link_status, fiscal_year=doc.fiscal_year,
            )
        if cin == asserted.cin:
            # The printed CIN confirms the Invitee's word: filed as by CIN.
            waits = await self._waits(doc, asserted, settled)
            link_status = LINKED if waits is None else AWAITING_CONFIRMATION
            if not await self._companies.set_report_link(
                doc.id, company_id=asserted.id, link_status=link_status,
                link_method=LINK_METHOD_CIN, keep_method=LINK_METHOD_INVITEE,
            ):
                return await self._kept_now(doc.id)
            return ReportLink(
                doc_id=doc.id, company_id=asserted.id, cin=cin, created_company=False,
                reason=waits or str(issuer.get("reason", "")), link_status=link_status,
                fiscal_year=doc.fiscal_year,
            )
        # The Report prints another issuer's CIN: it waits, under the Company
        # it was uploaded into, for an Invitee to confirm or correct it.
        was_disputed = doc.link_status == AWAITING_CONFIRMATION
        if not await self._companies.set_report_link(
            doc.id, company_id=asserted.id, link_status=AWAITING_CONFIRMATION,
            link_method=LINK_METHOD_ASSERTED, keep_method=LINK_METHOD_INVITEE,
        ):
            return await self._kept_now(doc.id)
        other = await self._companies.get_by_cin(cin)
        reason = _disagreement(asserted, cin, other)
        if not was_disputed:
            # Recorded once, when the dispute arises -- not on every re-read.
            detail: dict[str, object] = {
                "company_id": asserted.id, "printed_cin": cin,
                "printed_company_id": other.id if other is not None else None,
            }
            invitee = await self._companies.asserted_by(doc.id)
            if invitee is not None:
                await self._companies.record_report_change(
                    doc.id, invitee_id=invitee, action=CHANGE_CIN_MISMATCH, detail=detail
                )
            record_audit(
                self._s, action="report.link_disputed", path=AuditPath.FILINGS,
                subject_type="report", subject_id=doc.id, company_id=asserted.id,
                user_id=None, actor_kind=ActorKind.SYSTEM,
                summary=f"Report {doc.filename or doc.id} awaits confirmation: {reason}",
                details=detail,
            )
        return ReportLink(
            doc_id=doc.id, company_id=asserted.id, cin=cin, created_company=False,
            reason=reason, link_status=AWAITING_CONFIRMATION, fiscal_year=doc.fiscal_year,
            candidates=await self._candidates(issuer, asserted=asserted),
        )

    @staticmethod
    def _kept(doc: Document) -> ReportLink:
        return ReportLink(
            doc_id=doc.id, company_id=doc.company_id, cin=None, created_company=False,
            reason="filed by an Invitee; resolving the Report again leaves it there",
            link_status=doc.link_status, fiscal_year=doc.fiscal_year,
        )

    async def _kept_now(self, doc_id: str) -> ReportLink:
        """The link write was skipped: an Invitee filed the Report while this
        resolution ran (or the Report has since gone)."""
        doc = await self._companies.report(doc_id)
        if doc is None:
            return ReportLink(
                doc_id=doc_id, company_id=None, cin=None, created_company=False,
                reason="there is no such Report",
            )
        return self._kept(doc)

    async def _candidates(
        self, issuer: Mapping[str, object], *, asserted: Company | None = None
    ) -> LinkCandidates:
        """The Report's printed CINs and names, and the registry's Companies
        that one of them belongs to -- by CIN, or by name or alias, spelling
        aside. Suggestions only: nothing here files the Report. For a Report
        uploaded into a Company whose CIN it contradicts, the confident CIN
        it prints is a candidate too, and that Company comes first."""
        cins = cin_candidates(issuer)
        printed = issuer.get("cin")
        if isinstance(printed, str) and all(c.cin != printed for c in cins):
            cins = (CinCandidate(cin=printed, name=str_or_none(issuer.get("issuer_name")),
                                 page=None), *cins)
        names = name_candidates(issuer)
        printed_cins = {c.cin for c in cins}
        printed_names = [*names, *(c.name for c in cins if c.name is not None)]
        companies = tuple(
            _company_view(company)
            for company, known_as in await self._names()
            if company.cin in printed_cins
            or any(is_same_name(p, k) for p in printed_names for k in known_as)
        )
        if asserted is not None:
            companies = (
                _company_view(asserted), *(c for c in companies if c.id != asserted.id)
            )
        return LinkCandidates(cins=cins, names=names, companies=companies)

    async def report(self, doc_id: str) -> ReportView | None:
        """One Report as an Invitee sees it; None when there is no such
        Report."""
        doc = await self._companies.report(doc_id)
        return (await self._report_views([doc]))[0] if doc is not None else None

    async def reports_awaiting_confirmation(self) -> list[ReportView]:
        """Every Report waiting for an Invitee, newest upload first."""
        return await self._report_views(
            await self._companies.reports_by_link_status(AWAITING_CONFIRMATION))

    # --- an Invitee confirms or corrects a Report (S2.3) --------------------

    async def link_report(
        self, doc_id: str, *, company_id: str, invitee_id: str, replaces: str | None = None
    ) -> ReportView | None:
        """File a Report under `company_id` by an Invitee's word: confirming
        it (it was under no Company, or already under this one) or correcting
        it (it was under another). Its link method becomes
        `confirmed_by_invitee`, which re-resolving the Report never
        overwrites. When that Company already has a Report for this one's
        Fiscal year, `replaces` must name it -- the Invitee was told -- or
        `ReportExists` is raised and nothing changes. None when there is no
        such Report; raises `UnknownCompany` when there is no such Company."""
        await self._companies.lock_report(doc_id)
        doc = await self._companies.report(doc_id)
        if doc is None:
            return None
        company = await self._companies.get(company_id)
        if company is None:
            raise UnknownCompany(f"no Company {company_id}")
        await self._companies.lock_for_update(company_id)
        previous = doc.company_id
        standing = await self._standing_against(doc, company_id, doc.fiscal_year)
        if standing is not None:
            if replaces == standing.id:
                await self._replace(doc, standing, invitee_id=invitee_id)
            elif previous != company_id or doc.link_status == AWAITING_CONFIRMATION:
                raise ReportExists(company.name, _existing(standing))
            # else: confirmed where it is already filed. It takes no new place.
        await self._companies.set_report_link(
            doc_id, company_id=company_id, link_status=LINKED, link_method=LINK_METHOD_INVITEE
        )
        detail: dict[str, object]
        if previous is None or previous == company_id:
            action, detail = "confirm", {"company_id": company_id}
        else:
            action, detail = "correct_company", {"company_id": [previous, company_id]}
        await self._companies.record_report_change(
            doc_id, invitee_id=invitee_id, action=action, detail=detail
        )
        return await self.report(doc_id)

    async def correct_fiscal_year(
        self, doc_id: str, *, fiscal_year: str, invitee_id: str, replaces: str | None = None
    ) -> ReportView | None:
        """Set a Report's Fiscal year by an Invitee's word ("FY2024-25"): its
        period follows (April 2024 - March 2025), so does its place in its
        Company's history, and re-resolving the Report never overwrites it.
        Moving a filed Report onto a year another one holds raises
        `ReportExists` unless `replaces` names that one. A Report awaiting
        confirmation replaces nothing by a new year: it is filed when the year
        is free (and was all it waited for), else it goes on waiting. None
        when there is no such Report; raises `InvalidCompanyInput` for a label
        that is not one Fiscal year."""
        period = fiscal_year_period(fiscal_year)
        if period is None:
            raise InvalidCompanyInput(f"{fiscal_year!r} is not a Fiscal year like FY2024-25")
        await self._companies.lock_report(doc_id)
        doc = await self._companies.report(doc_id)
        if doc is None:
            return None
        label, start, end = period
        previous = doc.fiscal_year
        company = await self._companies.get(doc.company_id) if doc.company_id else None
        if company is not None:
            await self._companies.lock_for_update(company.id)
            standing = await self._standing_against(doc, company.id, label)
            replacing = standing is not None and replaces == standing.id
            if doc.link_status == AWAITING_CONFIRMATION:
                if (standing is None or replacing) and not await self._disputed(doc, company):
                    if standing is not None:
                        await self._replace(doc, standing, invitee_id=invitee_id)
                    await self._companies.set_report_link(
                        doc_id, company_id=company.id, link_status=LINKED,
                        link_method=doc.link_method,
                    )
            elif standing is not None:
                if replacing:
                    await self._replace(doc, standing, invitee_id=invitee_id)
                elif label != previous:
                    raise ReportExists(company.name, _existing(standing))
        await self._companies.set_report_coverage(
            doc_id, fiscal_year=label, period_start=start, period_end=end,
            report_type=doc.report_type or REPORT_TYPE_ANNUAL,
            fiscal_year_method=LINK_METHOD_INVITEE,
        )
        await self._companies.record_report_change(
            doc_id, invitee_id=invitee_id, action="correct_fiscal_year",
            detail={"fiscal_year": [previous, label]},
        )
        return await self.report(doc_id)

    async def _disputed(self, doc: Document, company: Company) -> bool:
        """Does the Report, uploaded into `company`, print another's CIN?"""
        if doc.link_method != LINK_METHOD_ASSERTED:
            return False
        issuer = await read_artifact(
            RegistryRepository(self._s), self._store, doc.id, ISSUER_STAGE) or {}
        return _contradicting_cin(issuer, company) is not None

    async def report_changes(self, doc_id: str) -> list[ChangeView]:
        """Every manual change to the Report's link, oldest first."""
        return [
            _report_change_view(c, email)
            for c, email in await self._companies.report_changes(doc_id)
        ]

    # --- hand curation (S2.4): every change records the acting Invitee -----

    async def create_company(
        self, *, name: str, cin: str, invitee_id: str, sector: str | None = None,
        aliases: tuple[str, ...] = (),
    ) -> CompanyView:
        """A Company entered by hand, ready for its Reports: one later
        ingested that prints this CIN is filed under it, not under a new
        Company. Its aliases (UX2) are added as identifiers in the same
        transaction. Raises `CompanyConflict` when the CIN or an alias is
        taken -- the caller then rolls the whole Company back."""
        clean_name, clean_cin = _clean_name(name), _clean_cin(cin)
        clean_sector = _clean_sector(sector)
        # Validate every alias before writing anything.
        keyed: dict[str, str] = {}
        for alias in aliases:
            canonical, key = (normalize_identifier("alias", alias),
                              identifier_key("alias", alias))
            if canonical is None or key is None:
                raise InvalidCompanyInput(f"{alias!r} is not a valid alias")
            keyed.setdefault(key, canonical)
        company = await self._companies.create(
            cin=clean_cin, name=clean_name, sector=clean_sector
        )
        if company is None:
            raise CompanyConflict(f"a Company with CIN {clean_cin} already exists")
        detail: dict[str, object] = {"name": clean_name, "cin": clean_cin}
        if clean_sector is not None:
            detail["sector"] = clean_sector
        await self._companies.record_change(
            company.id, invitee_id=invitee_id, action="create", detail=detail,
        )
        for key, canonical in keyed.items():
            row = await self._companies.add_identifier(
                company.id, kind="alias", value=canonical, key=key
            )
            if row is None:
                raise CompanyConflict(f"the alias {canonical!r} already belongs to a Company")
            await self._companies.record_change(
                company.id, invitee_id=invitee_id, action="add_identifier",
                detail={"type": "alias", "value": canonical},
            )
        return _company_view(company)

    async def update_company(
        self, company_id: str, *, invitee_id: str, name: str | None = None,
        cin: str | None = None, sector: str | None | _Unset = UNSET,
    ) -> CompanyView | None:
        """Rename a Company, correct its CIN or set its sector (None clears
        it); None when it does not exist. Raises `CompanyConflict` when the
        CIN belongs to another Company."""
        company = await self._companies.get(company_id)
        if company is None:
            return None
        new_name = company.name if name is None else _clean_name(name)
        new_cin = company.cin if cin is None else _clean_cin(cin)
        new_sector = company.sector if isinstance(sector, _Unset) else _clean_sector(sector)
        detail: dict[str, object] = {
            label: [old, new]
            for label, old, new in (
                ("name", company.name, new_name), ("cin", company.cin, new_cin),
                ("sector", company.sector, new_sector),
            )
            if old != new
        }
        if not detail:
            return _company_view(company)
        if not await self._companies.update(
            company, cin=new_cin, name=new_name, sector=new_sector
        ):
            raise CompanyConflict(f"a Company with CIN {new_cin} already exists")
        await self._companies.record_change(
            company_id, invitee_id=invitee_id, action="update", detail=detail
        )
        return _company_view(company)

    async def identifiers(self, company_id: str) -> list[IdentifierView]:
        return [_identifier_view(i) for i in await self._companies.identifiers(company_id)]

    async def add_identifier(
        self, company_id: str, *, kind: str, value: str, invitee_id: str
    ) -> IdentifierView | None:
        """Add an NSE symbol, BSE code, ISIN or alias; None when the Company
        does not exist. Raises `CompanyConflict` when any Company already has
        that (type, value) -- spelling aside, for aliases."""
        if kind not in IDENTIFIER_KINDS:
            raise InvalidCompanyInput(f"{kind!r} is not one of {', '.join(IDENTIFIER_KINDS)}")
        canonical, key = normalize_identifier(kind, value), identifier_key(kind, value)
        if canonical is None or key is None:
            raise InvalidCompanyInput(f"{value!r} is not a valid {kind}")
        if await self._companies.get(company_id) is None:
            return None
        row = await self._companies.add_identifier(
            company_id, kind=kind, value=canonical, key=key
        )
        if row is None:
            raise CompanyConflict(f"the {kind} {canonical!r} already belongs to a Company")
        await self._companies.record_change(
            company_id, invitee_id=invitee_id, action="add_identifier",
            detail={"type": kind, "value": canonical},
        )
        return _identifier_view(row)

    async def remove_identifier(
        self, company_id: str, identifier_id: str, *, invitee_id: str
    ) -> bool:
        """False when the Company has no such identifier."""
        row = await self._companies.remove_identifier(company_id, identifier_id)
        if row is None:
            return False
        await self._companies.record_change(
            company_id, invitee_id=invitee_id, action="remove_identifier",
            detail={"type": row.kind, "value": row.value},
        )
        return True

    async def changes(self, company_id: str) -> list[ChangeView]:
        """Every manual change to the Company, oldest first."""
        return [_change_view(c, email) for c, email in await self._companies.changes(company_id)]

    async def _names(self) -> list[tuple[Company, list[str]]]:
        """Each Company with every name it answers to: its registered name,
        its CIN and each identifier's value. The registry holds one row per
        issuer, so matching runs here through `fdi.modules.companies.domain.names` rather
        than as SQL re-implementing its spelling rules."""
        by_company: dict[str, list[str]] = {}
        for ident in await self._companies.identifiers():
            by_company.setdefault(ident.company_id, []).append(ident.value)
        return [
            (c, [c.name, c.cin, *by_company.get(c.id, [])]) for c in await self._companies.all()
        ]

    async def search(self, query: str) -> list[CompanyView]:
        """Companies whose name, CIN, alias or exchange identifier contains
        `query` as whole words, or whose name `query` abbreviates ("TCS" for
        Tata Consultancy Services) -- exact matches first, then whole words,
        then abbreviations, by name within each."""
        hits: list[tuple[int, Company]] = []
        for company, names in await self._names():
            if any(is_same_name(query, n) for n in names):
                hits.append((0, company))
            elif any(matches_query(query, n) for n in names):
                hits.append((1, company))
            elif any(matches_initialism(query, n) for n in names):
                hits.append((2, company))
        hits.sort(key=lambda hit: hit[0])  # stable: name order within each group
        return [_company_view(company) for _, company in hits]

    async def resolve_company(self, query: str) -> CompanyResolution:
        """Resolve a Company name, alias, identifier or CIN to the one Company
        it names, with that Company's Reports by Fiscal year -- the call
        agents (S4-S8) scope a question with, so it never depends on a
        `doc_key`. A Report awaiting confirmation is not among them: nothing
        is researched from it yet. Exact names only, spelling aside: "Reliance" alone is a
        search, not a resolution -- and so is an abbreviation ("TCS"), which
        `search` answers with every Company whose initials it is. The Reports
        are `company_reports`' own, so its ordering is the only one there is.
        A name nothing matches may still be a typo: its `near_misses` are the
        resolution's `suggestions`."""
        exact = [
            company for company, names in await self._names()
            if any(is_same_name(query, n) for n in names)
        ]
        if len(exact) == 1:
            company = _company_view(exact[0])
            return CompanyResolution(
                query=query, company=company,
                reports=[r for r in await self.company_reports(company.id)
                         if r.link_status != AWAITING_CONFIRMATION],
                candidates=[company],
            )
        candidates = [_company_view(c) for c in exact] if exact else await self.search(query)
        suggestions = [] if candidates else await self.near_misses(query)
        return CompanyResolution(query=query, company=None, candidates=candidates,
                                 suggestions=suggestions)

    async def near_misses(self, query: str) -> list[CompanyView]:
        """Companies whose name or alias `query` nearly spells ("reliane
        industries"), nearest first, by name within a distance -- what to ask
        back as "Did you mean ...?" when nothing matches. Never a match (#136)."""
        hits: list[tuple[int, Company]] = []
        for company, names in await self._names():
            distances = [d for d in (misspelling_distance(query, n) for n in names)
                         if d is not None]
            if distances:
                hits.append((min(distances), company))
        hits.sort(key=lambda hit: hit[0])  # stable: name order within each distance
        return [_company_view(company) for _, company in hits]

    async def list_companies(self) -> list[CompanyView]:
        return [_company_view(c) for c in await self._companies.all()]

    async def summarise(self, companies: list[CompanyView]) -> list[CompanySummary]:
        """Each Company with its Report count, newest Fiscal year and last
        activity -- one query for them all, whatever their number."""
        rows = await self._companies.summaries()
        out: list[CompanySummary] = []
        for c in companies:
            row = rows.get(c.id)
            out.append(CompanySummary(
                company=c,
                report_count=row["report_count"] if row else 0,
                latest_fiscal_year=row["latest_fiscal_year"] if row else None,
                last_activity_at=row["last_activity_at"] if row else None,
            ))
        return out

    # --- uploading a Report into a Company (UX2, #83) ------------------------

    async def version_key(
        self, company_id: str, *, filename: str, fiscal_year: str | None,
        report_type: str, replaces: str | None = None,
    ) -> str:
        """The `doc_key` an upload into a Company takes: that of the Report it
        `replaces`, so that it becomes its next version (S2.6); else one of
        its own. Never another Report's unasked, however alike their year or
        filename: that would replace it silently (ADR-0020). Raises
        `InvalidCompanyInput` when `replaces` is not one of this Company's
        Reports, or the Fiscal year is malformed."""
        if replaces is not None:
            doc = await self._companies.report(replaces)
            if doc is None or doc.company_id != company_id:
                raise InvalidCompanyInput(f"{replaces} is not a Report of this Company")
            return doc.doc_key or doc.id
        own = uuid.uuid4().hex[:8]
        if fiscal_year is not None:
            label = self.fiscal_year_label(fiscal_year)
            return f"company/{company_id}/{label}/{report_type}/{own}"
        return f"company/{company_id}/{own}/{filename}"

    async def check_place(
        self, company_id: str, *, doc_key: str, fiscal_year: str | None, report_type: str,
        doc_id: str | None = None,
    ) -> None:
        """Raise `ReportExists` when another Report already holds the Fiscal
        year and type an upload states -- unless `doc_key` makes it that
        Report's next version."""
        if fiscal_year is None:
            return
        standing = await self._standing(
            company_id, doc_id=doc_id, doc_key=doc_key,
            fiscal_year=self.fiscal_year_label(fiscal_year), report_type=report_type,
        )
        if standing is not None:
            company = await self._companies.get(company_id)
            raise ReportExists(company.name if company is not None else company_id,
                               _existing(standing))

    @staticmethod
    def check_report_type(report_type: str) -> None:
        if report_type not in REPORT_TYPES:
            raise InvalidCompanyInput(f"{report_type!r} is not one of {', '.join(REPORT_TYPES)}")

    @staticmethod
    def fiscal_year_label(fiscal_year: str) -> str:
        """"FY2024-25" for any spelling `fiscal_year_period` accepts; raises
        `InvalidCompanyInput` otherwise."""
        period = fiscal_year_period(fiscal_year)
        if period is None:
            raise InvalidCompanyInput(f"{fiscal_year!r} is not a Fiscal year like FY2024-25")
        return period[0]

    async def assert_upload(
        self, doc_id: str, *, company_id: str, invitee_id: str,
        fiscal_year: str | None, report_type: str,
    ) -> None:
        """File a just-uploaded Report under the Company an Invitee uploaded
        it into, as their assertion (`asserted_by_invitee`), with the report
        type and -- when they gave one -- the Fiscal year (theirs from then
        on, `confirmed_by_invitee`). Logged as an `assert_company` change.
        Runs in the upload's own transaction; the caller commits. Raises
        `ReportExists` as `check_place`: asked again under the Company's lock,
        for of two uploads for one year at once only the first may be filed."""
        self.check_report_type(report_type)
        doc = await self._companies.report(doc_id)
        await self._companies.lock_for_update(company_id)
        await self.check_place(
            company_id, doc_id=doc_id, doc_key=(doc.doc_key if doc is not None else None)
            or doc_id, fiscal_year=fiscal_year, report_type=report_type,
        )
        await self._companies.set_report_link(
            doc_id, company_id=company_id, link_status=LINKED,
            link_method=LINK_METHOD_ASSERTED,
        )
        detail: dict[str, object] = {"company_id": company_id, "report_type": report_type}
        if fiscal_year is not None:
            period = fiscal_year_period(fiscal_year)
            if period is None:
                raise InvalidCompanyInput(f"{fiscal_year!r} is not a Fiscal year like FY2024-25")
            label, start, end = period
            await self._companies.set_report_coverage(
                doc_id, fiscal_year=label, period_start=start, period_end=end,
                report_type=report_type, fiscal_year_method=LINK_METHOD_INVITEE,
            )
            detail["fiscal_year"] = label
        else:
            await self._companies.set_report_coverage(
                doc_id, fiscal_year=None, period_start=None, period_end=None,
                report_type=report_type, fiscal_year_method=None,
            )
        await self._companies.record_report_change(
            doc_id, invitee_id=invitee_id, action=CHANGE_ASSERT, detail=detail
        )

    async def get_company(self, company_id: str) -> CompanyView | None:
        company = await self._companies.get(company_id)
        return _company_view(company) if company is not None else None

    async def company_reports(self, company_id: str) -> list[ReportView]:
        """A Company's Reports, newest Fiscal year first, each dated Fiscal
        year once (a re-upload under another `doc_key` stands in for the
        older one; S2.6) -- `CompanyRepository.latest_documents` is the only
        place the order and that rule are decided."""
        return await self._report_views(await self._companies.latest_documents(company_id))

    async def report_documents(self, company_id: str) -> list[Document]:
        """The Document versions behind `company_reports` -- same rule, same
        order -- without building views: what the Retrieval service (S4)
        resolves a Company scope to. Reads no artifacts. A Report awaiting
        confirmation (it prints another's CIN, or another Report holds its
        Fiscal year) is listed by `company_reports` but never researched as
        this Company's until an Invitee confirms it."""
        return [
            d for d in await self._companies.latest_documents(company_id)
            if d.link_status != AWAITING_CONFIRMATION
        ]

    async def _report_views(self, docs: Sequence[Document]) -> list[ReportView]:
        """The number of queries does not depend on how many Reports there are, but for
        those that await confirmation: each is compared with what its Company has."""
        registry, ids = RegistryRepository(self._s), [doc.id for doc in docs]
        records = _Records(
            artifacts=await read_artifacts(
                registry, self._store, ids, (BasisStage.name, IssuerStage.name)),
            statuses=await registry.latest_statuses(ids),
            plans=await registry.processing_plans(ids),
            last_changes=await self._companies.last_report_changes(ids),
            pages=await registry.page_counts(ids),
        )
        return [await self._report_view(doc, records) for doc in docs]

    async def _report_view(self, doc: Document, records: "_Records") -> ReportView:
        basis = records.artifacts.get((doc.id, BasisStage.name))
        issuer = records.artifacts.get((doc.id, IssuerStage.name)) or {}
        latest = records.statuses[0].get(doc.id, {})
        stages = _stages_of(records.plans.get(doc.id, []))
        last_change = records.last_changes.get(doc.id)
        manual_link = doc.link_method == LINK_METHOD_INVITEE
        awaiting = doc.link_status == AWAITING_CONFIRMATION
        link_reason = None if manual_link else str_or_none(issuer.get("reason"))
        company: Company | None = None
        existing: ExistingReport | None = None
        if awaiting and doc.company_id is not None:
            company = await self._companies.get(doc.company_id)
        if company is not None:
            # Read as things stand now, so a reason that has gone is not shown.
            reasons: list[str] = []
            printed = (_contradicting_cin(issuer, company)
                       if doc.link_method == LINK_METHOD_ASSERTED else None)
            if printed is not None:
                reasons.append(_disagreement(
                    company, printed, await self._companies.get_by_cin(printed)))
            standing = await self._standing_against(doc, company.id, doc.fiscal_year)
            if standing is not None:
                existing = _existing(standing)
                reasons.append(_waits_behind(company.name, existing))
            link_reason = "; ".join(reasons) or (
                f"{company.name} had another Report for {doc.fiscal_year or 'its Fiscal year'} "
                "when this one was read; it no longer stands there. Confirm this one to file it.")
        elif doc.link_method == LINK_METHOD_ASSERTED and doc.company_id is not None:
            link_reason = "uploaded into this Company by an Invitee"
        failed = sorted(s for s, status in latest.items() if status == StageStatus.FAILED)
        return ReportView(
            company_id=doc.company_id,
            link_reason=link_reason,
            candidates=(
                await self._candidates(issuer, asserted=company) if awaiting else None
            ),
            existing_report=existing,
            uploaded_at=doc.created_at,
            stages_done=sum(1 for stage, status in latest.items()
                            if stage in stages and status == StageStatus.DONE),
            stages_total=len(stages),
            failed_stage=failed[0] if failed else None,
            fiscal_year_method=doc.fiscal_year_method,
            last_change=_report_change_view(*last_change) if last_change else None,
            doc_id=doc.id, doc_key=doc.doc_key, version=doc.version, filename=doc.filename,
            fiscal_year=doc.fiscal_year,
            fiscal_year_confidence=str_or_none(issuer.get("fiscal_year_confidence")),
            fiscal_year_reason=str_or_none(issuer.get("fiscal_year_reason")),
            period_start=doc.period_start,
            period_end=doc.period_end, report_type=doc.report_type,
            link_status=doc.link_status, link_method=doc.link_method,
            bases_present=tuple(bases_present(basis)) if basis is not None else (),
            processing_status=processing_status(
                latest, succeeded=[s for d, s in records.statuses[1] if d == doc.id]),
            page_count=records.pages.get(doc.id),
        )


@dataclass(frozen=True)
class _Records:
    """What `_report_view` reads of every Report at once, by Report."""

    artifacts: Mapping[tuple[str, str], Mapping[str, object]]
    statuses: tuple[Mapping[str, Mapping[str, str]], Collection[tuple[str, str]]]
    plans: Mapping[str, Sequence[Sequence[str]]]
    last_changes: Mapping[str, tuple[ReportLinkChange, str]]
    pages: Mapping[str, int]


def _stages_of(plans: Sequence[Sequence[str]]) -> set[str]:
    return steps_of_report(DagResolver(REGISTRY.all()), plans)


def _contradicting_cin(issuer: Mapping[str, object], company: Company) -> str | None:
    """The CIN the Report confidently prints when it is not `company`'s."""
    cin = issuer.get("cin")
    if not isinstance(cin, str) or not isinstance(issuer.get("issuer_name"), str):
        return None
    return cin if cin != company.cin else None


def _disagreement(asserted: Company, printed_cin: str, other: Company | None) -> str:
    """Why a Report uploaded into `asserted` awaits confirmation."""
    whose = f" of {other.name}" if other is not None else ", which no Company has yet"
    return (f"uploaded into {asserted.name} ({asserted.cin}), but the Report prints "
            f"the CIN {printed_cin}{whose}")
