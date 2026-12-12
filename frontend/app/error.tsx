"use client";

import { ErrorState } from "@/components/ui/Feedback";

/** A page threw while rendering. Say so in place, inside the shell, and
 *  offer the retry; the sidebar still works for going elsewhere. */
export default function PageError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <div className="mx-auto max-w-2xl p-8">
      <ErrorState title="This page hit a problem" error={error} onRetry={reset} />
    </div>
  );
}
