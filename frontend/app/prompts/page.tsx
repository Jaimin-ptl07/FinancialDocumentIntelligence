"use client";

/** Prompts & models (R6): the admin's view of the prompt & model registry.
 *  With nothing selected it is the table of operations. `?op=<operation>`
 *  selects one: the operations become a list on the left and its editor
 *  opens beside it, in tabs (`?tab=`): the prompt draft, the model draft,
 *  each draft's evaluation and approval, and the version history with
 *  rollback. */

import { useSearchParams } from "next/navigation";

import { OperationEditor } from "@/components/prompts/OperationEditor";
import { OperationList } from "@/components/prompts/OperationList";

export default function PromptsPage() {
  const selected = useSearchParams().get("op");
  return (
    <OperationList selected={selected}>
      {/* Keyed by operation: a switch starts the editor, and its tab focus, afresh. */}
      {selected ? <OperationEditor key={selected} operation={selected} /> : null}
    </OperationList>
  );
}
