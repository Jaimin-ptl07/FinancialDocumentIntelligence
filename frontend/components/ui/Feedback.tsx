import { TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";

import { Button } from "./Button";
import { cn } from "./cn";

/** Something failed to load. Says what, in the server's own words when it
 *  gave any, and offers the one thing that can help: trying again. */
export function ErrorState({
  title = "This did not load",
  error,
  onRetry,
  retrying = false,
  compact = false,
  className,
}: {
  title?: ReactNode;
  /** An Error, or the message to show. */
  error?: unknown;
  onRetry?: () => void;
  retrying?: boolean;
  /** One line, for inside a table or a panel. */
  compact?: boolean;
  className?: string;
}) {
  const message = error instanceof Error ? error.message : typeof error === "string" ? error : null;
  return (
    <div
      role="alert"
      className={cn(
        "flex gap-3 rounded-md border border-negative-line bg-negative-subtle text-sm text-fg",
        compact ? "items-center px-3 py-2" : "items-start p-4",
        className,
      )}
    >
      <TriangleAlert aria-hidden="true" className={cn("size-4 shrink-0 text-negative", !compact && "mt-0.5")} />
      <div className={cn("min-w-0 flex-1", compact && "flex flex-wrap items-baseline gap-x-2")}>
        <p className="font-medium">{title}</p>
        {message ? <p className="text-fg-muted">{message}</p> : null}
      </div>
      {onRetry ? (
        <Button size="sm" onClick={onRetry} busy={retrying} busyLabel="Retrying">
          Try again
        </Button>
      ) : null}
    </div>
  );
}

/** A page-level heading block: title, one line of description, actions. */
export function PageTitle({
  title,
  description,
  actions,
  className,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  className?: string;
}) {
  return (
    <header className={cn("flex flex-wrap items-end justify-between gap-4", className)}>
      <div className="min-w-0">
        <h1 className="text-xl font-semibold tracking-tight text-fg">{title}</h1>
        {description ? <p className="mt-1 max-w-prose text-sm text-fg-muted">{description}</p> : null}
      </div>
      {actions ? <div className="flex shrink-0 items-center gap-2">{actions}</div> : null}
    </header>
  );
}
