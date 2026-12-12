import { AlertTriangle, Check, CircleDashed, CircleHelp, Clock, LoaderCircle, X, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "./cn";

/** What a pill can say. Each tone is a colour, an icon AND the word inside
 *  it -- never the colour alone (WCAG 1.4.1). */
export type PillTone =
  | "neutral"
  | "info"
  | "running"
  | "pending"
  | "positive"
  | "negative"
  | "warning"
  | "verified"
  | "unverified";

const TONES: Record<PillTone, { className: string; icon: LucideIcon | null }> = {
  neutral: { className: "border-line bg-surface-2 text-fg-muted", icon: null },
  info: { className: "border-transparent bg-accent-subtle text-accent", icon: null },
  running: { className: "border-line bg-surface-2 text-fg-muted", icon: LoaderCircle },
  pending: { className: "border-line bg-surface-2 text-fg-muted", icon: CircleDashed },
  positive: { className: "border-transparent bg-positive-subtle text-positive", icon: Check },
  negative: { className: "border-transparent bg-negative-subtle text-negative", icon: X },
  warning: { className: "border-transparent bg-warning-subtle text-warning", icon: AlertTriangle },
  verified: { className: "border-transparent bg-verified-subtle text-verified", icon: Check },
  unverified: { className: "border-transparent bg-unverified-subtle text-unverified", icon: CircleHelp },
};

/** A status in a pill: "Extracted", "In progress", "Failed", "Verified". */
export function StatusPill({
  tone = "neutral",
  children,
  icon,
  title,
  className,
}: {
  tone?: PillTone;
  children: ReactNode;
  /** Replaces the tone's icon; `null` shows none. */
  icon?: LucideIcon | null;
  title?: string;
  className?: string;
}) {
  const t = TONES[tone];
  const Icon = icon === undefined ? t.icon : icon;
  return (
    <span
      title={title}
      data-tone={tone}
      className={cn(
        "inline-flex h-5 items-center gap-1 whitespace-nowrap rounded-full border px-2 text-xs font-medium",
        t.className,
        className,
      )}
    >
      {Icon ? (
        <Icon aria-hidden="true" className={cn("size-3", tone === "running" && "motion-safe:animate-spin")} />
      ) : null}
      {children}
    </span>
  );
}

/** How far along something is: how a filing's extraction reads in a list. */
export type ExtractionState = "extracted" | "in_progress" | "failed" | "not_started";

const EXTRACTION: Record<ExtractionState, { tone: PillTone; label: string; icon?: LucideIcon }> = {
  extracted: { tone: "positive", label: "Extracted" },
  in_progress: { tone: "running", label: "In progress" },
  failed: { tone: "negative", label: "Failed" },
  not_started: { tone: "pending", label: "Not started", icon: Clock },
};

export function ExtractionPill({ state, title }: { state: ExtractionState; title?: string }) {
  const e = EXTRACTION[state];
  return (
    <StatusPill tone={e.tone} icon={e.icon} title={title}>
      {e.label}
    </StatusPill>
  );
}
