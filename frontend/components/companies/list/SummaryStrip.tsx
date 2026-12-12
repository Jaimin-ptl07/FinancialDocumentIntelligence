import type { ReactNode } from "react";

import { Skeleton } from "@/components/ui/Skeleton";
import type { CompanySummary } from "@/lib/api/schema";
import { formatDateTime, formatRelative } from "@/lib/format";
import type { Extraction } from "./data";
import { knownWithoutLookup } from "./data";

const count = new Intl.NumberFormat("en-IN");

function Figure({ label, value, hint, title, loading }: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  title?: string;
  loading: boolean;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1 bg-surface-1 px-4 py-3">
      <dt className="text-xs font-medium text-fg-muted">{label}</dt>
      <dd className="flex min-w-0 items-baseline gap-2">
        {loading ? (
          <Skeleton width="4rem" height="1.5rem" />
        ) : (
          <>
            <span title={title} className="tabular shrink-0 whitespace-nowrap text-lg font-semibold tracking-tight text-fg">
              {value}
            </span>
            {hint ? (
              <span title={typeof hint === "string" ? hint : undefined} className="min-w-0 truncate text-xs text-fg-muted">
                {hint}
              </span>
            ) : null}
          </>
        )}
      </dd>
    </div>
  );
}

/** The list at a glance: how many Companies it shows, their filings, how
 *  many of those are still being read, and when anything last changed.
 *
 *  "Pending extraction" is counted from the Companies whose filings have
 *  been looked up so far (the list endpoint does not carry it), and says so
 *  while that is not all of them. */
export function SummaryStrip({
  companies,
  extraction,
  loading,
}: {
  /** The Companies the table shows. */
  companies: readonly CompanySummary[];
  /** What is known of each one's filings, by Company id. */
  extraction: ReadonlyMap<string, Extraction>;
  loading: boolean;
}) {
  const filings = companies.reduce((sum, c) => sum + c.report_count, 0);
  const latest = companies.reduce<CompanySummary | null>(
    (best, c) => (c.last_activity_at && (!best?.last_activity_at || c.last_activity_at > best.last_activity_at) ? c : best),
    null,
  );

  const withFilings = companies.filter((c) => !knownWithoutLookup(c));
  const checked = withFilings.filter((c) => extraction.has(c.id));
  const pending = checked.reduce((sum, c) => sum + (extraction.get(c.id)?.reading ?? 0), 0);
  const failed = checked.reduce((sum, c) => sum + (extraction.get(c.id)?.failed ?? 0), 0);
  const complete = checked.length === withFilings.length;
  const pendingHint = !complete
    ? `in ${checked.length} of ${withFilings.length} companies checked so far`
    : failed > 0
      ? `${count.format(failed)} failed`
      : null;

  return (
    <dl
      aria-label="Summary"
      aria-busy={loading || undefined}
      className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line lg:grid-cols-4"
    >
      <Figure label="Companies" value={count.format(companies.length)} loading={loading} />
      <Figure label="Filings" value={count.format(filings)} loading={loading} />
      <Figure
        label="Pending extraction"
        value={!complete && checked.length === 0 ? "—" : count.format(pending)}
        hint={pendingHint}
        loading={loading}
      />
      <Figure
        label="Last activity"
        value={formatRelative(latest?.last_activity_at)}
        title={latest ? formatDateTime(latest.last_activity_at) : undefined}
        hint={latest?.name}
        loading={loading}
      />
    </dl>
  );
}
