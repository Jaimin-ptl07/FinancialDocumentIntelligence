import { act, render, screen } from "@testing-library/react";
import { Suspense } from "react";
import { describe, expect, it, vi } from "vitest";

import { router, setSearchParams } from "@/test/setup";
import Page from "./page";

vi.mock("@/components/companies/CompanyOverview", () => ({
  CompanyOverview: ({ companyId }: { companyId: string }) => <p>overview of {companyId}</p>,
}));

/** `use(params)` suspends once; let the promise settle inside `act`. */
const mount = async () => {
  const params = Promise.resolve({ companyId: "c1" });
  await act(async () => {
    render(
      <Suspense>
        <Page params={params} />
      </Suspense>,
    );
    await params;
  });
};

describe("/companies/[companyId]", () => {
  it("is the Company's Overview", async () => {
    await mount();
    expect(await screen.findByText("overview of c1")).toBeInTheDocument();
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("sends a link that asks to confirm a Report on to the Reports tab, query intact", async () => {
    setSearchParams("confirm=doc 7");
    await mount();
    await vi.waitFor(() => expect(router.replace).toHaveBeenCalledWith("/companies/c1/reports?confirm=doc%207"));
    expect(screen.queryByText("overview of c1")).toBeNull();
  });
});
