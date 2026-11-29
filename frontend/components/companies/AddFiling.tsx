"use client";

/** Add a filing: upload one annual report PDF and follow its fifteen
 *  reading stages. Moved here from the retired /ingest screen (#82) so
 *  adding a Report starts from Companies, where the Report will be filed
 *  once its Company and Fiscal year are known. #83 redesigns this into
 *  several-years-at-once inside a Company. */

import { useMutation, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";

import { StageGraph } from "@/components/pipeline/StageGraph";
import { Button, buttonClass } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { FileDrop } from "@/components/ui/FileDrop";
import { StatusMark } from "@/components/ui/StatusMark";
import { getStages, startStage, uploadDocument } from "@/lib/api";
import { STAGES, TERMINAL_STAGE } from "@/lib/stages";
import type { DocumentView } from "@/lib/types";

export function AddFiling() {
  const [file, setFile] = useState<File | null>(null);
  const [document, setDocument] = useState<DocumentView | null>(null);

  const start = useMutation({
    mutationFn: async (chosen: File) => {
      const uploaded = await uploadDocument(chosen);
      await startStage(uploaded.id, "ocr");
      return uploaded;
    },
    onSuccess: setDocument,
  });

  const { data } = useQuery({
    queryKey: ["stages", document?.id],
    queryFn: () => getStages(document!.id),
    enabled: document !== null,
    // Stops on its own once the terminal stage settles, or once anything
    // fails -- never a silent give-up that looks like success.
    refetchInterval: (query) => {
      const stages = query.state.data?.stages ?? [];
      const terminal = stages.find((s) => s.name === TERMINAL_STAGE);
      const failed = stages.some((s) => s.status === "failed");
      if (failed || terminal?.status === "done") return false;
      return 1_000;
    },
  });

  const stages = data?.stages ?? [];
  const done = stages.filter((s) => s.status === "done").length;
  const failed = stages.find((s) => s.status === "failed");
  const finished = stages.find((s) => s.name === TERMINAL_STAGE)?.status === "done";

  return (
    <div style={{ display: "grid", gap: "var(--sp-6)" }}>
      <section aria-label="Choose a filing">
        <FileDrop
          label="Annual report PDF"
          accept="application/pdf"
          files={file ? [file] : []}
          onFiles={(files) => setFile(files[0] ?? null)}
          hint="One annual report at a time, PDF only"
          disabled={start.isPending || document !== null}
        />
        <div style={{ marginTop: "var(--sp-3)" }}>
          <Button
            variant="primary"
            disabled={!file || document !== null}
            busy={start.isPending}
            busyLabel="Uploading"
            onClick={() => file && start.mutate(file)}
          >
            Start reading
          </Button>
        </div>
        {start.error ? (
          <p role="alert" className="field-error">
            {(start.error as Error).message}
          </p>
        ) : null}
      </section>

      {document ? (
        <section aria-label="Reading progress">
          <div
            className="flex items-baseline justify-between"
            style={{ marginBottom: "var(--sp-4)", gap: "var(--sp-4)" }}
          >
            <div style={{ minWidth: 0 }}>
              <StatusMark
                state={finished ? "verified" : failed ? "failed" : "running"}
                label={finished ? "Read" : failed ? "Stopped" : "Reading"}
              />
              <div style={{ fontWeight: "var(--weight-medium)", marginTop: "var(--sp-1)" }}>{document.filename}</div>
            </div>
            <div className="data" style={{ fontSize: "var(--text-sm)" }}>
              {done}/{STAGES.length} stages
            </div>
          </div>

          <StageGraph stages={stages} />

          {failed ? (
            <p style={{ marginTop: "var(--sp-4)", fontSize: "var(--text-sm)", maxWidth: "60ch" }}>
              <span className="data">{failed.name}</span> failed: {failed.error ?? "the stage reported no detail"}.
              Fix the cause, then reprocess from this stage.
            </p>
          ) : null}

          <Link href={`/documents/${document.id}`} className={buttonClass("secondary")} style={{ marginTop: "var(--sp-4)" }}>
            Open the filing
          </Link>
        </section>
      ) : null}
    </div>
  );
}

/** The Companies header's "Add a filing" action. The dialog's body
 *  unmounts on close, so the next one starts fresh. */
export function AddFilingButton() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant="primary" onClick={() => setOpen(true)}>
        Add a filing
      </Button>
      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        size="lg"
        title="Add a filing"
        description="Upload an annual report as a PDF. Reading it runs fifteen stages, from OCR through to a searchable index; it is filed under its Company once that is known."
      >
        <AddFiling />
      </Dialog>
    </>
  );
}
