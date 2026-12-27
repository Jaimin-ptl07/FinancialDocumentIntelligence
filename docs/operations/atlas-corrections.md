# Corrections with approval (Atlas)

Why and how: [ADR-0029](../adr/0029-corrections-need-permission-from-atlas.md). Off by default.

## Turn it on

1. Run Atlas: see [its deployment guide](https://github.com/Jaimin-ptl07/Atlas/blob/main/docs/operations/deployment.md).
2. In Atlas, create a project, the agent **`fdi`**, an API key, and an operator who will approve. Then set a policy for `financial_field.update`, or every correction is denied. This one always asks:

   ```json
   [{"decision": "require_approval", "reason": "An analyst checks every correction against its source.", "approval_ttl_seconds": 86400}]
   ```

3. Set `FDI_ATLAS_ENDPOINT` and `FDI_ATLAS_API_KEY` in `.env`, and recreate `api` and `outbox-relay`. Only the relay talks to Atlas, but the API has to know that approval is needed.

## What people see

The Invitee saves a correction and sees "Correction to 1,420 is waiting for approval" under the unchanged value. The operator approves in Atlas's console. Within about 5 seconds the value changes; the page shows it on its next load. A refusal shows its reason, and the value can be corrected again.

## When something is stuck

`SELECT id, status, reason, action_id, checked_at FROM value_correction WHERE status = 'waiting'`

| Sign | Cause |
|---|---|
| `action_id` is empty | Atlas never answered. Look for `correction.atlas_unavailable` in the logs of `outbox-relay` |
| `checked_at` is old or empty | The relay does not run, or it has no Atlas settings |
| Otherwise | Open `action_id` in Atlas's console. It waits for an approver, or for a person to settle an unknown outcome |

## Turn it off

Unset both variables and recreate the two services. Corrections that still wait would then wait forever and hide the review buttons of their values, so end them:

```sql
UPDATE value_correction SET status = 'refused', reason = 'Approval was turned off' WHERE status = 'waiting';
```

## Test it against a real Atlas

FDI's tests use a fake Atlas. This runs the same tests, and one that kills the process, against a real server. It needs a checkout of Atlas and an empty PostgreSQL 17 database for it:

```bash
ATLAS_DATABASE_URL=postgresql+psycopg_async://atlas:atlas@localhost:5432/atlas_pilot \
  scripts/test_with_atlas.sh ../Atlas
```
