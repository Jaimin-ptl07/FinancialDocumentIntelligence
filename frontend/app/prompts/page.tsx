"use client";

/** Prompts & models (R6): the admin's view of the prompt & model registry.
 *  `?op=<operation>` selects an operation; the panels for it mount below the
 *  list in later slices. */

import { useSearchParams } from "next/navigation";

import { OperationList } from "@/components/prompts/OperationList";

export default function PromptsPage() {
  const selected = useSearchParams().get("op");
  return <OperationList selected={selected} />;
}
