"use client";

import { AddFilingDrawer, useFilingUploads } from "@/components/companies/AddFilingDrawer";

/** The Company page's "Add filing" drawer, opened for one row of the list.
 *  It stays mounted while closed, so files still uploading are not lost
 *  track of; choosing another Company starts a fresh one (key it by id). */
export function UploadFiling({ companyId, open, onClose }: { companyId: string; open: boolean; onClose: () => void }) {
  const uploads = useFilingUploads(companyId);
  return <AddFilingDrawer open={open} onClose={onClose} uploads={uploads} />;
}
