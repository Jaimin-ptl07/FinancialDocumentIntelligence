"use client";

/** A Company's uploads, held above its tabs: "Upload report" in the header
 *  and "Upload a new version" on a Report row open the same drawer, and a
 *  file still being read is followed while the reader moves between tabs. */

import { createContext, useCallback, useContext, useMemo, useState } from "react";

import { AddFilingDrawer, useFilingUploads } from "@/components/companies/AddFilingDrawer";
import type { CompanyReport } from "@/lib/api/schema";

interface FilingUploadsValue {
  /** Open the upload drawer; with a Report, to upload its next version. */
  openUpload: (replaces?: CompanyReport | null) => void;
}

const FilingUploadsContext = createContext<FilingUploadsValue | null>(null);

export function FilingUploadsProvider({ companyId, children }: { companyId: string; children: React.ReactNode }) {
  const uploads = useFilingUploads(companyId);
  const [drawer, setDrawer] = useState<{ open: boolean; replaces: CompanyReport | null }>({
    open: false,
    replaces: null,
  });
  const openUpload = useCallback(
    (replaces?: CompanyReport | null) => setDrawer({ open: true, replaces: replaces ?? null }),
    [],
  );
  const value = useMemo(() => ({ openUpload }), [openUpload]);
  return (
    <FilingUploadsContext.Provider value={value}>
      {children}
      <AddFilingDrawer
        open={drawer.open}
        replaces={drawer.replaces}
        uploads={uploads}
        onClose={() => setDrawer({ open: false, replaces: null })}
      />
    </FilingUploadsContext.Provider>
  );
}

export function useFilingUploadDrawer(): FilingUploadsValue {
  const value = useContext(FilingUploadsContext);
  if (!value) throw new Error("useFilingUploadDrawer needs a FilingUploadsProvider above it");
  return value;
}
