"use client";

import { Check, Copy } from "lucide-react";
import { useEffect, useState } from "react";

import { cn } from "./cn";

/** Copy a value to the clipboard. The button says what it copies (`label`,
 *  e.g. "Copy CIN") and confirms for a moment once it has. */
export function CopyButton({ value, label, className }: { value: string; label: string; className?: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1600);
    return () => clearTimeout(timer);
  }, [copied]);

  return (
    <button
      type="button"
      aria-label={copied ? "Copied" : label}
      title={copied ? "Copied" : label}
      onClick={(e) => {
        e.stopPropagation();
        void navigator.clipboard?.writeText(value).then(() => setCopied(true));
      }}
      className={cn(
        "transition-ui focus-ring inline-flex size-5 items-center justify-center rounded-sm text-fg-muted hover:bg-surface-2 hover:text-fg",
        copied && "text-positive",
        className,
      )}
    >
      {copied ? <Check aria-hidden="true" className="size-3.5" /> : <Copy aria-hidden="true" className="size-3.5" />}
      <span aria-live="polite" className="sr-only">
        {copied ? "Copied" : ""}
      </span>
    </button>
  );
}

/** An identifier (CIN, ISIN, exchange code) in the mono face, with a copy
 *  button that appears on hover or focus. */
export function Identifier({ value, label, className }: { value: string; label: string; className?: string }) {
  return (
    <span className={cn("group/id inline-flex items-center gap-1", className)}>
      <span className="font-mono text-xs text-fg-muted">{value}</span>
      <CopyButton
        value={value}
        label={`Copy ${label}`}
        className="opacity-0 focus-visible:opacity-100 group-hover/id:opacity-100"
      />
    </span>
  );
}
