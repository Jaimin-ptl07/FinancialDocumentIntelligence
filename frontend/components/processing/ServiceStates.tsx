"use client";

/** The services that processing needs: whether each is there, and while one is
 *  away, since when and when it is tried again (E2 spec sec 5.3). */

import { useQuery } from "@tanstack/react-query";

import { ErrorState, Skeleton, StatusPill, type PillTone } from "@/components/ui";
import type { ServiceState } from "@/lib/api/schema";
import { listServiceStates } from "@/lib/api/v1client";
import { formatDateTime } from "@/lib/format";
import { useSessionGeneration } from "@/lib/llmRegistry";

import { TechnicalError } from "./TechnicalError";

const REFRESH_MS = 30_000;

const PILLS: Record<ServiceState["state"], { tone: PillTone; label: string }> = {
  available: { tone: "positive", label: "Available" },
  unavailable: { tone: "negative", label: "Unavailable" },
  being_tried: { tone: "running", label: "Being tried" },
  not_tried: { tone: "warning", label: "Not tried yet" },
  not_watched: { tone: "neutral", label: "Not watched" },
};

const waiting = (n: number) => (n === 1 ? "1 step waits." : `${n.toLocaleString("en-IN")} steps wait.`);

function Service({ service: s }: { service: ServiceState }) {
  const pill = PILLS[s.state];
  return (
    <li className="flex min-w-0 flex-col gap-2 rounded-lg border border-line bg-surface-1 p-4 text-sm">
      <div className="flex items-start justify-between gap-2">
        <h3 className="m-0 text-sm font-medium text-fg">{s.name}</h3>
        <StatusPill tone={pill.tone}>{pill.label}</StatusPill>
      </div>
      {s.state !== "available" ? <p className="m-0 text-fg-muted">{s.message}.</p> : null}
      {s.unavailable_since && s.retry_at ? (
        <p className="m-0 text-fg-muted">
          Since {formatDateTime(s.unavailable_since)}. Tried again at {formatDateTime(s.retry_at)}.
        </p>
      ) : null}
      {s.steps_waiting > 0 ? <p className="m-0 text-fg-muted">{waiting(s.steps_waiting)}</p> : null}
      {s.error ? (
        <details>
          <summary className="focus-ring cursor-pointer rounded-sm text-xs font-medium text-fg-muted">Technical error</summary>
          <div className="mt-2"><TechnicalError text={s.error} cut={s.error_cut} /></div>
        </details>
      ) : null}
    </li>
  );
}

export function ServiceStates() {
  const generation = useSessionGeneration();
  const services = useQuery({
    queryKey: ["processing", "services", generation],
    queryFn: listServiceStates,
    refetchInterval: REFRESH_MS,
  });
  return (
    <section aria-labelledby="services-title" className="flex flex-col gap-3">
      <h2 id="services-title" className="m-0 text-base font-semibold text-fg">Services</h2>
      {services.isError ? (
        <ErrorState compact error={services.error} retrying={services.isFetching}
          title={services.data ? "The services could not be updated; this is how they were" : "The services did not load"}
          onRetry={() => void services.refetch()} />
      ) : null}
      {services.isPending ? (
        <div aria-busy="true" aria-label="Loading the services" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {Array.from({ length: 4 }, (_, i) => <Skeleton key={i} height="4rem" />)}
        </div>
      ) : null}
      {services.data ? (
        <ul className="m-0 grid list-none items-start gap-3 p-0 sm:grid-cols-2 xl:grid-cols-4">
          {services.data.services.map((s) => <Service key={s.service} service={s} />)}
        </ul>
      ) : null}
    </section>
  );
}
