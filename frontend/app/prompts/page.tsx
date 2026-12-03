"use client";

/** Prompts & models (R6): the admin's view of the prompt & model registry.
 *  `?op=<operation>` selects an operation; its panels mount below the list
 *  (the prompt draft editor, the model draft, each draft's eval and
 *  approval, then the version history with rollback). */

import { useSearchParams } from "next/navigation";

import { EvalPanels } from "@/components/prompts/EvalPanel";
import { HistoryPanels } from "@/components/prompts/HistoryPanel";
import { ModelDraft } from "@/components/prompts/ModelDraft";
import { OperationList } from "@/components/prompts/OperationList";
import { PromptDrafts } from "@/components/prompts/PromptDraft";

export default function PromptsPage() {
  const selected = useSearchParams().get("op");
  return (
    <>
      <OperationList selected={selected} />
      {selected ? (
        <div style={{ padding: "0 var(--sp-8) var(--sp-8)", maxWidth: "80rem", display: "grid", gap: "var(--sp-8)" }}>
          <PromptDrafts operation={selected} />
          <ModelDraft operation={selected} />
          <EvalPanels operation={selected} />
          {/* Keyed: an open rollback confirmation belongs to one operation. */}
          <HistoryPanels key={selected} operation={selected} />
        </div>
      ) : null}
    </>
  );
}
