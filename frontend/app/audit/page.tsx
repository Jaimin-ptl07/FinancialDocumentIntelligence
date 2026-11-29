"use client";

/** Audit log (UX8, #89): who did what, and when, across Research,
 *  Extraction, Filings and Schema changes. `?run=<id>` (where the retired
 *  /activity/<id> redirects) opens that Agent run's drawer. */

import { AuditLog } from "@/components/audit/AuditLog";

export default function AuditPage() {
  return <AuditLog />;
}
