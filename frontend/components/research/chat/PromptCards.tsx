"use client";

/** Suggested questions under the new-conversation composer. A card shows
 *  the question and the scope it sets; choosing it fills the composer and
 *  the scope, and sends nothing. */

import { Crosshair } from "lucide-react";

import type { SuggestedPrompt } from "./prompts";

export function PromptCards({
  prompts,
  onChoose,
}: {
  prompts: readonly SuggestedPrompt[];
  onChoose: (prompt: SuggestedPrompt) => void;
}) {
  return (
    <section aria-labelledby="suggested-questions" className="flex flex-col gap-2">
      <h2 id="suggested-questions" className="text-xs font-medium text-fg-muted">
        Suggested questions
      </h2>
      <ul className="grid gap-2 @2xl:grid-cols-2">
        {prompts.map((p) => (
          <li key={p.id} className="flex">
            <button
              type="button"
              onClick={() => onChoose(p)}
              className="focus-ring transition-ui flex w-full cursor-pointer flex-col gap-1 rounded-md border border-line bg-surface-1 p-3 text-left hover:border-line-strong hover:bg-surface-2"
            >
              <span className="text-sm font-medium text-fg">{p.title}</span>
              <span className="line-clamp-2 text-sm text-fg-muted">{p.question}</span>
              <span className="mt-1 flex items-center gap-1 text-xs text-fg-subtle">
                <Crosshair aria-hidden="true" className="size-3 shrink-0" />
                {p.sets}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
