"use client";

/** The Processing page: Batches, and the steps that stopped with the services
 *  they need. The tab is `?tab=` in the address; without it, Batches. */

import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { PageTitle, Tabs } from "@/components/ui";

import { BatchList } from "./BatchList";
import { ProcessingGate } from "./ProcessingGate";
import { ServiceStates } from "./ServiceStates";
import { StoppedSteps } from "./StoppedSteps";

const TABS = [{ id: "batches", label: "Batches" }, { id: "stopped", label: "Stopped steps" }];

export function ProcessingAdmin() {
  const router = useRouter();
  const pathname = usePathname();
  const tab = useSearchParams().get("tab") === "stopped" ? "stopped" : "batches";
  return (
    <ProcessingGate>
      <PageTitle title="Processing" description="Reports processed together, and the steps of reading Reports that stopped." />
      <Tabs label="Processing" items={TABS} value={tab}
        onChange={(id) => router.replace(id === "stopped" ? `${pathname}?tab=stopped` : pathname, { scroll: false })}
        renderPanel={(id) => (
          <div className="flex flex-col gap-6 pt-5">
            {id === "stopped" ? <><ServiceStates /><StoppedSteps /></> : <BatchList />}
          </div>
        )} />
    </ProcessingGate>
  );
}
