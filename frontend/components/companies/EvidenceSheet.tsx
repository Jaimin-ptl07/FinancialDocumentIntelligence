"use client";

import { EvidencePanel } from "@/components/evidence/EvidencePanel";
import { Sheet } from "@/components/ui/Sheet";
import type { EvidenceTarget } from "@/lib/evidence";

/** A figure's Evidence beside the page it was opened from: the one Evidence
 *  panel in a side sheet. Not modal, so the reader can go from figure to
 *  figure with the sheet open; Escape closes it. */
export function EvidenceSheet({
  target,
  companyId,
  onClose,
}: {
  target: EvidenceTarget | null;
  companyId: string;
  onClose: () => void;
}) {
  return (
    <Sheet
      open={target !== null}
      onClose={onClose}
      size="lg"
      title="Evidence"
      description="The page this figure was read from, with the place marked."
    >
      <div className="-mx-6 -mb-6 h-[calc(100%+var(--sp-6))] border-t border-line">
        <EvidencePanel target={target} companyId={companyId} />
      </div>
    </Sheet>
  );
}
