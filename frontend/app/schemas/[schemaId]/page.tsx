"use client";

import { use } from "react";

import { SchemaWorkspace } from "@/components/schemas/SchemaWorkspace";

export default function Page({ params }: { params: Promise<{ schemaId: string }> }) {
  const { schemaId } = use(params);
  return <SchemaWorkspace schemaId={schemaId} />;
}
