/** The health of one FOG run: footing, validation checks, coverage and
 *  mapping diagnostics, and whether the schema itself was usable.
 *
 *  Presentational only. Footing stays THREE-VALUED -- `passed: true` reads
 *  "Passed", `passed: false` reads "Failed", and `passed: null` ("could not
 *  check") is neither verdict, only the words "Not checked". Collapsing that third
 *  state into a failure would punish a correct fact for an absent check. A
 *  schema that yields zero usable concepts maps nothing while looking exactly
 *  like an honest empty filing, so it is the one diagnostic that shouts
 *  (`role="alert"`) instead of sitting quietly in the definition lists. */

import { Fragment } from "react";
import type { Health } from "@/lib/fog";
import { StatusPill } from "@/components/ui/StatusPill";
import { formatAmount } from "@/lib/format";

function kvValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number") return formatAmount(value);
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function KvList({ record }: { record: Record<string, unknown> }) {
  const entries = Object.entries(record);
  if (entries.length === 0) {
    return <p className="text-sm text-fg-muted">None recorded.</p>;
  }
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
      {entries.map(([key, value]) => (
        <Fragment key={key}>
          <dt className="text-xs text-fg-muted">{key.replace(/_/g, " ")}</dt>
          <dd className="tabular break-words text-right text-xs text-fg">{kvValue(value)}</dd>
        </Fragment>
      ))}
    </dl>
  );
}

const SECTION = "border-b border-line p-4 last:border-b-0";
const HEADING = "mb-2 text-sm font-semibold text-fg";

export function HealthPanel({ health }: { health: Health }) {
  const { footing, checks, coverage, mapping, schemaUsable } = health;

  return (
    <div className="flex flex-col">
      {schemaUsable === false && (
        <p role="alert" className="border-b border-negative-line bg-negative-subtle p-4 text-sm font-medium text-fg">
          Schema is unusable: nothing in this basis can be mapped.
        </p>
      )}

      <section className={SECTION}>
        <h3 className={HEADING}>Footing</h3>
        {footing.length === 0 ? (
          <p className="text-sm text-fg-muted">No footing statements.</p>
        ) : (
          <ul>
            {footing.map((f) => (
              <li key={f.statement} className="flex items-start justify-between gap-3 border-t border-line py-2 first:border-t-0">
                <span className="min-w-0 text-sm text-fg">
                  <span className="font-medium">{f.statement}</span>
                  {f.rule ? <span className="block text-xs text-fg-muted">{f.rule}</span> : null}
                </span>
                {f.passed === true ? (
                  <StatusPill tone="positive">Passed</StatusPill>
                ) : f.passed === false ? (
                  <StatusPill tone="negative">Failed</StatusPill>
                ) : (
                  <StatusPill tone="neutral">Not checked</StatusPill>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className={SECTION}>
        <h3 className={HEADING}>Checks</h3>
        {checks.length === 0 ? (
          <p className="text-sm text-fg-muted">No validation checks ran.</p>
        ) : (
          <ul>
            {checks.map((check, i) => (
              <li key={i} className="border-t border-line py-2 first:border-t-0">
                <KvList record={check} />
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className={SECTION}>
        <h3 className={HEADING}>Coverage</h3>
        <KvList record={coverage} />
      </section>

      <section className={SECTION}>
        <h3 className={HEADING}>Mapping</h3>
        <KvList record={mapping} />
      </section>
    </div>
  );
}
