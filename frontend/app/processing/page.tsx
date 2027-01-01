"use client";

/** Processing, for admins: Batches (#229), and with `?tab=stopped` every step
 *  that stopped, with its technical reason and Retry, and the state of the
 *  services that reading a Report needs (#226). */

import { ProcessingAdmin } from "@/components/processing/ProcessingAdmin";

export default function ProcessingPage() {
  return <ProcessingAdmin />;
}
