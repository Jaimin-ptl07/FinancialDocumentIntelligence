import { act, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { Suspense } from "react";
import { expect, it } from "vitest";

import { batchDetail } from "@/test/batchFixtures";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import BatchPage from "./page";

const asked: string[] = [];
const show = async (isAdmin: boolean) => {
  asked.length = 0;
  server.use(
    http.get(`${V1}/admin/llm-registry/context`, () => isAdmin
      ? HttpResponse.json({ is_admin: true }) : HttpResponse.json({ detail: "admins only" }, { status: 403 })),
    http.get(`${V1}/batches/:id`, ({ params }) => { asked.push(String(params.id)); return HttpResponse.json(batchDetail([])); }),
    http.get(`${V1}/companies`, () => HttpResponse.json({ companies: [] })),
  );
  await act(async () => {
    renderWithQuery(<Suspense><BatchPage params={Promise.resolve({ batchId: "b1" })} /></Suspense>);
  });
};

it("is not for everyday people, and asks for nothing", async () => {
  await show(false);
  expect(await screen.findByText("Processing is for admins")).toBeInTheDocument();
  expect(asked).toEqual([]);
});

it("shows an admin the Batch of the address", async () => {
  await show(true);
  expect(await screen.findByRole("heading", { level: 1, name: "Ten banks" })).toBeInTheDocument();
  expect(asked).toEqual(["b1"]);
});
