# Corrections of Extracted values need permission from Atlas

- Status: accepted for a pilot, off by default
- Date: 2026-12-27

An Invitee's correction of an Extracted value took effect at once, and feeds Report views, totals, Financial facts and agent answers. Nobody else had to agree. [Atlas](https://github.com/Jaimin-ptl07/Atlas) decides whether a consequential action may run, asks a person where its policy says so, and records what happened. This is its first integration.

## Decision

- **With `FDI_ATLAS_ENDPOINT` and `FDI_ATLAS_API_KEY` set, a correction runs as the Atlas action `financial_field.update`.** Unset, nothing changes. Setting only one is refused at boot, so half a configuration cannot mean "no approval needed".
- **Only corrections.** Accepting and rejecting put no new number into FDI and stay immediate.
- **The request is stored first**, in `value_correction` (migration `0040`), with exactly what the approver sees: field, current and new value, Report, page and quote. Atlas refuses the same request with other content. One correction per value waits at a time.
- **The change and its proof are one transaction**: the `value_review` row, its Audit event, and `value_correction.review_id`. FDI's database and Atlas share no transaction, so if FDI dies between its commit and its report, Atlas asks for a lookup and `review_id` is the answer.
- **A lookup that finds nothing closes the door.** It raises `value_correction.epoch`, and a process that started before it can no longer save. "It did not happen" therefore stays true.
- **A value reviewed again meanwhile is left alone.** The approver agreed to replace a value that is no longer there.
- **Only the outbox relay talks to Atlas**, every 5 seconds, in its own task so that a slow Atlas cannot hold up the queue. The route stores the request and answers. So one request still writes one Audit event (ADR-0018): `extracted_value.correction_requested` when asked, `extracted_value.reviewed` when it takes effect.

## Considered options

- **A second outbox for completion events.** The Atlas blueprint proposed it. The lookup reads the same transaction's result, and there is one mechanism less to run.
- **Repeat the save after the approval.** No relay work, but the Invitee has to come back for it.
- **FDI's own Approvals (S8).** They belong to an Agent run and resume it. A correction has no run.

## Consequences

- With Atlas configured, `POST /extracted-values/{id}/review` answers a correction with 202: the value is unchanged and `correction` holds the request, later its refusal and reason. Even one that the policy allows at once takes up to 5 seconds.
- While Atlas is unreachable, corrections wait. Nothing else is affected.
- Atlas stores the values, the note, a quote of up to 1,000 characters, and the Invitee's id, not their email. Run it where Report content may be.
- The person who corrects can also be the approver, if they have an account in both. Atlas cannot see that they are the same.
- `atlas-sdk` is not on PyPI. It is pinned to one commit's archive on GitHub, so an image build needs GitHub.
