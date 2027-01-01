"use client";

/** The Processing page. Anyone but an admin is told it is not for them, and
 *  nothing is asked for; the server refuses them all the same. */

import Link from "next/link";

import { EmptyState, ErrorState, PageTitle, SkeletonText, buttonClass } from "@/components/ui";
import { useRegistryAccess } from "@/lib/llmRegistry";

import { ServiceStates } from "./ServiceStates";
import { StoppedSteps } from "./StoppedSteps";

export function ProcessingAdmin() {
  const access = useRegistryAccess();
  return (
    <div className="flex flex-col gap-6 p-6 lg:p-8">
      <PageTitle title="Processing"
        description={access.isAdmin
          ? "The steps of reading Reports that stopped, and the services these steps need."
          : undefined} />
      {!access.known ? (
        <div aria-busy="true" aria-label="Checking your access"><SkeletonText lines={3} /></div>
      ) : null}
      {access.error ? <ErrorState title="Could not check your access" error={access.error}
        retrying={access.retrying} onRetry={access.retry} /> : null}
      {access.known && !access.isAdmin && !access.error ? (
        <EmptyState title="Processing is for admins"
          description="A Report's own page says how far it is, and lets you retry it."
          action={<Link href="/companies" className={buttonClass()}>Go to Companies</Link>} />
      ) : null}
      {access.isAdmin ? (
        <>
          <ServiceStates />
          <StoppedSteps />
        </>
      ) : null}
    </div>
  );
}
