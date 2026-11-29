---
status: accepted
---

# Uploading into a Company is an assertion, checked against the CIN

UX2 (#83, epic #90) moves uploading inside a Company: an Invitee opens a Company and adds its annual reports. Until now a Report found its Company only from the CIN it prints (ADR-0003), or from an Invitee confirming it afterwards (S2.3). An upload into a Company carries a third source -- the Invitee's word -- before any stage has run, and it can disagree with the CIN the Report turns out to print.

## Decisions

- **One intake path.** `POST /api/v1/companies/{id}/reports` wraps `intake_document`, the same as the legacy `POST /documents` (checksum dedup, content-addressed store, next version of a `doc_key`). `fdi.pipeline.filings.upload_into_company` adds only which `doc_key` the upload takes and, inside intake's own transaction, the assertion and its Audit event. It then queues the `ocr` stage, as the legacy screen did with a second request.
- **The Invitee's word is a link method of its own, `asserted_by_invitee`.** The Report is filed under the Company at once (`linked`), with an `assert_company` row in `report_link_change`. A Fiscal year given at upload is the Invitee's (`confirmed_by_invitee`, never overwritten by a re-read); without one, the issuer stage reads it.
- **Resolving checks the assertion, and never re-files on its own.** When the issuer stage has run, `CompanyRegistry.resolve_report`:
  - the printed CIN **is** the Company's -> method becomes `cin`, as if filed by CIN;
  - **no confident CIN** printed -> the Invitee's word stands;
  - **another** CIN printed -> `awaiting_confirmation`, **still under the Company it was uploaded into**, with a `cin_mismatch` change (attributed to the uploading Invitee, whose assertion is disputed) and one `report.link_disputed` Audit event (`actor_kind = system`). Both are written once, when the dispute arises, not on every re-read. The candidates are that Company first, then the one the printed CIN belongs to.
  - It is settled by the existing S2.3 flow (`PUT /reports/{id}/company`), which makes it `confirmed_by_invitee`.
- **A disputed Report is shown, not used.** It stays in its Company's Filings with the awaiting-confirmation banner, but `CompanyRegistry.report_documents` (the Retrieval scope, S4) leaves it out, and the Financial fact projection skips it ("awaiting confirmation of its Company"). A dispute that only hid the Report would be silent; one that kept using it would put another issuer's figures under this Company.
- **Versions follow Company, Fiscal year and type (S2.6).** An upload with a Fiscal year takes the `doc_key` of the Report standing for that year and type in the Company's history, else `company/{id}/{FY}/{type}`; `replaces=<doc_id>` names the Report outright. So the same Company + year + type is the next version of that Report, not a second one. Without a Fiscal year the key is `company/{id}/{filename}`, and S2.6's history rule still shows one Report per year once the year is read.
- **The same bytes again** are the same Report: 200 and nothing queued when it is already this Company's; 409 when it is filed elsewhere or under no Company (confirm or correct that Report instead).

## Considered options

- **Re-file the Report under the CIN's Company automatically.** Rejected: the acceptance is that a mismatch "does not silently re-link", and the Invitee may be right (a subsidiary's report, a misprinted CIN).
- **Leave a disputed Report under no Company**, as an ambiguous one is. Rejected: it would vanish from the Company the Invitee just uploaded it into, which is exactly where the banner has to be.
- **Reuse `confirmed_by_invitee` for the upload.** Rejected: re-reading never touches that method, so a mismatch could never be detected.

## Consequences

- `link_method` has a third value; the column is free text, so no migration. The only migration in #83 is `company.sector` (0029).
- A Report uploaded into a Company has an Audit trail of `report.uploaded` (with `company_id`), then possibly `report.link_disputed` and `report.link_confirmed` / `report.link_corrected`.
- Report types are a closed list in `fdi.pipeline.companies.REPORT_TYPES` (one, `annual_report`, for now), mirrored by `frontend/lib/filings.ts`.
