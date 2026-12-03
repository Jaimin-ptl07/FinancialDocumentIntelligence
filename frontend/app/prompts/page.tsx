"use client";

/** Prompts & models (R6): the admin's view of the prompt & model registry.
 *  `?op=<operation>` selects an operation; its panels mount below the list
 *  (the prompt draft editor now; model, eval and history in later slices). */

import { useSearchParams } from "next/navigation";

import { OperationList } from "@/components/prompts/OperationList";
import { PromptDrafts } from "@/components/prompts/PromptDraft";

export default function PromptsPage() {
  const selected = useSearchParams().get("op");
  return (
    <>
      <OperationList selected={selected} />
      {selected ? (
        <div style={{ padding: "0 var(--sp-8) var(--sp-8)", maxWidth: "80rem" }}>
          <PromptDrafts operation={selected} />
        </div>
      ) : null}
    </>
  );
}
