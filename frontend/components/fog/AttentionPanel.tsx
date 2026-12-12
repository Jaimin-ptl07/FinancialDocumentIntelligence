/** The two shapes of "look at this": tags multiple sources disagree about,
 *  and labels nothing mapped at all.
 *
 *  Presentational only. Contested tags are ordered widest-disagreement-first
 *  by `readContested` already; this just names the winner and the losers so
 *  the spread is legible rather than a bare number. Unmapped reason codes
 *  render as prose -- `model_call_failed` (a swallowed outage) must never
 *  read the same as `model_said_unmapped` (an honest refusal); an
 *  unrecognised code renders as-is rather than being hidden. */

import type { Contested, Unmapped } from "@/lib/fog";
import { formatInr } from "@/lib/format";

const REASON_PROSE: Record<string, string> = {
  model_call_failed: "model call failed",
  model_said_unmapped: "model declined to map",
  no_client: "no model configured",
  no_candidate: "no candidate concept",
  no_candidate_left: "no candidate concept",
};

function reasonProse(reason: string): string {
  return REASON_PROSE[reason] ?? reason;
}

function money(value: number | null): string {
  return value === null ? "—" : formatInr(value);
}

export function AttentionPanel({
  contested,
  unmapped,
}: {
  contested: Contested[];
  unmapped: Unmapped[];
}) {
  if (contested.length === 0 && unmapped.length === 0) {
    return <p className="p-4 text-sm text-fg-muted">Nothing contested, nothing unmapped.</p>;
  }

  return (
    <div className="flex flex-col">
      {contested.length > 0 && (
        <section className="border-b border-line p-4 last:border-b-0">
          <h3 className="text-sm font-semibold text-fg">Contested</h3>
          <p className="mt-0.5 text-xs text-fg-muted">Sources disagree; the widest spread is first.</p>
          <ul className="mt-2">
            {contested.map((c) => (
              <li key={c.tag} className="border-t border-line py-2.5 first:border-t-0">
                <div className="flex items-baseline justify-between gap-3">
                  <span className="font-mono text-sm font-medium text-fg">{c.tag}</span>
                  <span className="tabular text-xs text-fg-muted">spread {money(c.spread)}</span>
                </div>
                <div className="mt-1 flex items-baseline justify-between gap-3 text-sm text-fg">
                  <span className="font-medium">{c.winnerLabel}</span>
                  <span className="tabular shrink-0">{money(c.winnerValue)}</span>
                </div>
                {c.losers.length > 0 && (
                  <ul className="mt-1">
                    {c.losers.map((l, i) => (
                      <li key={`${c.tag}-${i}`} className="flex items-baseline justify-between gap-3 text-xs text-fg-muted">
                        <span>{l.label}</span>
                        <span className="tabular shrink-0">{money(l.value)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {unmapped.length > 0 && (
        <section className="border-b border-line p-4 last:border-b-0">
          <h3 className="text-sm font-semibold text-fg">Unmapped</h3>
          <p className="mt-0.5 text-xs text-fg-muted">Lines no concept was assigned to, by why.</p>
          <ul className="mt-2">
            {unmapped.map((u) => (
              <li key={u.reason} className="border-t border-line py-2.5 first:border-t-0">
                <div className="text-sm font-medium text-fg">
                  {reasonProse(u.reason)}
                  <span className="tabular ml-2 text-xs font-normal text-fg-subtle">{u.items.length}</span>
                </div>
                <ul className="mt-1">
                  {/* Keyed by the row's own id, never its caption: two rows
                      can print one string, and 93 of TCS's 379 unmapped
                      records do. */}
                  {u.items.map((item) => (
                    <li key={item.id} className="text-xs text-fg-muted">
                      {item.label}
                    </li>
                  ))}
                </ul>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
