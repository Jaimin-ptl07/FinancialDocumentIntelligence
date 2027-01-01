"use client";

/** The Processing area is for admins. Anyone else is told so, and nothing is
 *  asked for; the server refuses them all the same. */

import Link from "next/link";
import type { ReactNode } from "react";

import { EmptyState, ErrorState, PageTitle, SkeletonText, buttonClass } from "@/components/ui";
import { useRegistryAccess } from "@/lib/llmRegistry";

export function ProcessingGate({ children }: { children: ReactNode }) {
  const access = useRegistryAccess();
  return (
    <div className="flex flex-col gap-6 p-6 lg:p-8">
      {access.isAdmin ? children : (
        <>
          <PageTitle title="Processing" />
          {!access.known ? (
            <div aria-busy="true" aria-label="Checking your access"><SkeletonText lines={3} /></div>
          ) : access.error ? (
            <ErrorState title="Could not check your access" error={access.error}
              retrying={access.retrying} onRetry={access.retry} />
          ) : (
            <EmptyState title="Processing is for admins"
              description="A Report's own page says how far it is, and lets you retry it."
              action={<Link href="/companies" className={buttonClass()}>Go to Companies</Link>} />
          )}
        </>
      )}
    </div>
  );
}
