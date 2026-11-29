---
status: accepted
---

# Research chat: answers stream only after the answer policy, and a Conversation is about several Companies

UX3 (#84, epic #90) rebuilds Research as a Claude-web-style chat. It needs three things the S7 Conversation lacked: an answer that types in progressively, a scope of more than one Company, and a history list that searches and pages. ADR-0012 constrains all three: only verified Claims reach an answer, and nothing unverified may be shown as fact.

## Decisions

### Streaming: hold back until the policy passes, then stream the stored text

The supervisor writes its answer in `synthesize`, AFTER every Claim was verified. One model call writes the text from the verified Claims, and the answer policy (`fdi.core.answer_policy.enforce`) then checks it. If the text holds a figure that is not a verified Claim's, the policy throws the text away and renders the verified Claims deterministically. So there are two candidate texts, and only the policy knows which one survives.

- **We stream the policy-passed text, not the model's tokens.** Right after `enforce`, `synthesize` cuts the surviving text into `answer.delta` Run events: `{answer_id, index, count, kind, text}`.
  - The pieces join back to exactly the text the Conversation stores.
  - A clarification or refusal streams the same way.
  - Only runs in a Conversation stream. `/ask` jobs do not.
- **`answer.completed`** is written in the same transaction as the assistant message (`AgentRunner._finish_done`). Its stored payload stays flat (`message_id`, `kind`, and counts of verified, not-verified and cited). The Conversation's event endpoint attaches the stored message to it when serving it: text, Claims, not-verified list and citations. The client then replaces the streamed text with the message, which is a fact, without another round trip.
- **Retries.** A retried or resumed `synthesize` streams again under a new `answer_id`. Each attempt's pieces are written in one transaction, so a newer attempt's events all follow the older one's. The client keeps only the latest attempt (`lib/answerStream.ts`).
- **The client still marks streamed text as unfinished.** The text is policy-passed, but its Claims and citations are not attached until `answer.completed`. Until then it is drawn as "being written": a dotted rule, no reference marks, and no verified ticks. If the run fails or is cancelled before the message is stored, the streamed text is withdrawn and the run's notice shows instead.

**Why not provisional deltas from the model, replaced on completion?**
- The provisional text is exactly what the policy exists to discard. ADR-0012's hallucinated-figure test is a writer restating a contradicted figure.
- Streaming it would put that figure on screen, and in `agent_event`, even if only for seconds. "Provisional" is a flag, and ADR-0012 already rejected "show it flagged" because a flag is easy to miss.
- Token streaming would also need a streaming model client, through the S10 model-call policy, for one call per run.

**The cost of this choice.** The first words appear only after the writer call returns, not during it. What the Invitee waits through is the activity (plan, tools, verification), which the stream already shows, and #85 makes that inline. The answer then arrives in a few quick pieces, before `record` and any report-writing finish.

### Bounded storage

- `fdi.core.research_chat.answer_chunks` cuts on whitespace, so a figure such as `2,67,021` or a mark such as `[1]` is never split. Each piece is at least 160 characters, and there are never more than 24 deltas per answer: the size per piece grows for a long answer.
- An answer therefore costs `agent_event` one more copy of its text plus at most 24 rows. Without the cap, it would be one row per token.
- **A finished run's deltas are not replayed.** For a run in a terminal status, the Conversation event endpoint filters `answer.delta` out in SQL (`AgentRunRepository.events(exclude_types=...)`). `answer.completed` carries the whole message, so reopening a finished Conversation sends no deltas.
- Deltas age out with every other Run event under S10's activity retention (`summarise_activity`).
- The `answer.delta` text is the one deliberate exception to "event payloads never carry model prose" (`fdi.core.agent_runtime`). It is the same text the Conversation stores, after the policy.

### Multi-Company scope

- **Migration 0028** adds `conversation.company_ids`, a `varchar[]` with a GIN index, at most 10 entries, backfilled from `company_id`.
  - `company_id` stays as the scope's first Company, for every reader that knows only one: audit events, Research sessions, the run's own `company_id`.
  - The API accepts `company_ids` and still accepts the single `company_id`.
  - `PATCH /conversations/{id}` changes the scope and records `conversation.scope_changed`.
  - The array elements are not foreign keys, because Postgres has none for arrays. A Company that disappears is skipped when the supervisor resolves the scope.
- **The supervisor honours the scope.** Posting a question puts `company_ids` into the run's params, and `scope` resolves them.
  - A Company named in the question is resolved within the pinned Companies. A name that matches only Companies outside them becomes a clarification ("outside this conversation's scope … add it"), never a guess.
  - With no Company named, every pinned Company is in scope.
- **The tools honour the scope.**
  - The run's scope is `restricted` when the Conversation pinned it. Before any gate or Approval, a tool call that names a Company, a Report or an Evidence outside the pinned Companies is refused: it is recorded as a failed call, `outside_scope`, and nothing is read.
  - With several Companies in scope, a search that names no Company reads only their Reports (`ToolEnv.scope_doc_ids`), never every Report FDI holds.
  - A Claim that names no Company takes it from the Reports of its Evidence, so the `company` check still has a Company to check against.
- **Behaviour change.** A single-Company Conversation is now a restriction too. Before, the Company was only a hint, and a question naming another Company switched to it. Runs created before this change carry no `company_ids` and keep the hint behaviour.

### The list and titles

- **Search and pages.** `GET /conversations` takes `q`, a case-insensitive contains-search over the title and every message's text, with LIKE wildcards escaped. It also takes `company_id` (`company_ids @> [id]`, the Company's Research tab) and an opaque keyset `cursor` on `(updated_at desc, id)`, returned as `next_cursor`. The search is a per-Invitee ILIKE without a trigram index. Add one if an Invitee's history ever makes it slow.
- **Auto-titles.** A Conversation created without a title is `title_source = 'default'`. Its first question becomes the title, cut at a word boundary within 80 characters (`auto_title`). That happens inside the message-posting transaction, and the existing `conversation.message_posted` event records it as `details.auto_title`, keeping one Audit event per request (ADR-0018). A title the Invitee gave or changed is never replaced.
  - **Truncation, not a model call.** It is deterministic, free and instant, and needs no S10 policy budget. A model-written title can replace it later behind the policy, falling back to this.

## Consequences

- The Conversation event stream now interleaves run events with `answer.*`, in order, which #85's activity block builds on. Its event ids stay `{run_id}:{seq}`. Resume (`Last-Event-ID`) is unchanged, and a resumed stream skips no answer pieces while the run is live.
- `answer.delta` and `answer.completed` are part of the event contract. `answer.completed`'s `message` is an API-side enrichment, not stored.
- A Research report asked for from an answer ("Open as research report") goes through the Conversation's Research session (ADR-0013). The session is created if the Conversation has none.
