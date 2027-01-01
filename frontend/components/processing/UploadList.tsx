"use client";

/** What became of each PDF uploaded into a Batch, whoever has started it since. */

import { ReplaceQuestion } from "@/components/companies/uploadParts";
import { Button } from "@/components/ui/Button";
import { type PillTone, StatusPill } from "@/components/ui/StatusPill";
import { fiscalYearLabel } from "@/lib/filings";

import type { BatchUpload, BatchUploads } from "./batchUploads";

const UPLOAD: Record<BatchUpload["status"], { label: string; tone: PillTone }> = {
  waiting: { label: "Waiting to be uploaded", tone: "pending" },
  uploading: { label: "Uploading", tone: "running" },
  added: { label: "Added", tone: "positive" },
  refused: { label: "Not added", tone: "warning" },
  failed: { label: "Not uploaded", tone: "negative" },
};

export function UploadList({ uploads, draft }: { uploads: BatchUploads; draft: boolean }) {
  if (uploads.items.length === 0) return null;
  return (
    <div className="flex flex-col gap-2">
      <h2 className="text-base font-semibold text-fg">Uploads</h2>
      {uploads.left > 0 ? <p className="text-xs text-fg-muted">Leaving this page drops those that still wait; those being uploaded are still added.</p> : null}
      <ul aria-label="Uploads into the Batch" className="flex flex-col divide-y divide-line">
        {uploads.items.map((item) => <Upload key={item.pending.key} item={item} draft={draft}
          onSend={(replaces) => uploads.start([{ ...item, replaces }])} />)}
      </ul>
    </div>
  );
}

function Upload({ item, draft, onSend }: { item: BatchUpload; draft: boolean; onSend: (replaces?: string) => void }) {
  const { pending, company, status } = item;
  const name = pending.file.name;
  return (
    <li className="flex flex-col items-start gap-1 py-2 text-sm">
      <span className="wrap-anywhere text-fg">
        {name}
        <span className="block text-xs text-fg-muted">{company.name} · {fiscalYearLabel(pending.fiscalYear) ?? "Year from the report"}</span>
      </span>
      {item.existing ? (
        <>
          <ReplaceQuestion existing={item.existing} filename={name} onReplace={() => onSend(item.existing!.doc_id)} />
          <p className="text-xs text-fg">
            If it is in this Batch too, both stay in it and both are paid for.
            {draft ? " You can remove the older one below." : ""}
          </p>
        </>
      ) : (
        <>
          <StatusPill tone={UPLOAD[status].tone}>{UPLOAD[status].label}</StatusPill>
          {item.known ? <p className="text-xs text-fg-muted">FDI held this file already. The Batch makes what it lacks.</p> : null}
          {item.reason ? <p role="alert" className="text-xs text-fg">{item.reason}</p> : null}
          {item.again ? <Button size="sm" aria-label={`Send ${name} again`} onClick={() => onSend()}>Send again</Button> : null}
        </>
      )}
    </li>
  );
}
