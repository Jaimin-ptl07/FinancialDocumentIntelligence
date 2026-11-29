"use client";

import { use } from "react";

import { SchemaEditor } from "@/components/schemas/SchemaBuilder";

export default function Page({ params }: { params: Promise<{ schemaId: string }> }) {
  const { schemaId } = use(params);
  return <SchemaEditor schemaId={schemaId} />;
}
