import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { CompanyResearch } from "./CompanyResearch";

const conversation = (id: string, title: string, over: Record<string, unknown> = {}) => ({
  conversation_id: id, title, company_id: "c1", company_ids: ["c1"], messages: 4,
  created_at: "2026-12-01T10:00:00Z", updated_at: "2026-12-01T10:00:00Z", ...over,
});

describe("CompanyResearch", () => {
  it("lists this Company's conversations, each opening in Research, and pages to older ones", async () => {
    const asked: (string | null)[][] = [];
    server.use(
      http.get(`${V1}/conversations`, ({ request }) => {
        const q = new URL(request.url).searchParams;
        asked.push([q.get("company_id"), q.get("cursor")]);
        return HttpResponse.json(
          q.get("cursor")
            ? { conversations: [conversation("v3", "")], next_cursor: null }
            : {
                conversations: [
                  conversation("v1", "Operating margin over three years"),
                  conversation("v2", "TCS and Infosys revenue growth", { company_ids: ["c1", "c2"], messages: 1 }),
                ],
                next_cursor: "older",
              },
        );
      }),
    );
    renderWithQuery(<CompanyResearch companyId="c1" />);

    const first = await screen.findByRole("link", { name: "Operating margin over three years" });
    expect(first).toHaveAttribute("href", "/research/v1");
    expect(first.closest("li")).toHaveTextContent("4 messages");
    expect(screen.getByRole("link", { name: "TCS and Infosys revenue growth" }).closest("li")).toHaveTextContent(
      "1 message, with 1 other company",
    );
    expect(screen.getByRole("link", { name: "New research" })).toHaveAttribute("href", "/research?company=c1");

    await userEvent.click(screen.getByRole("button", { name: "Show older conversations" }));
    expect(await screen.findByRole("link", { name: "Untitled conversation" })).toHaveAttribute("href", "/research/v3");
    expect(asked).toEqual([["c1", null], ["c1", "older"]]);
    expect(screen.queryByRole("button", { name: "Show older conversations" })).toBeNull();
  });

  it("invites the first question when there is no research yet", async () => {
    server.use(http.get(`${V1}/conversations`, () => HttpResponse.json({ conversations: [], next_cursor: null })));
    renderWithQuery(<CompanyResearch companyId="c1" />);
    expect(await screen.findByText("No research about this company yet")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: "New research" })).toHaveLength(1);
  });

  it("says what failed and retries", async () => {
    let calls = 0;
    server.use(
      http.get(`${V1}/conversations`, () => {
        calls += 1;
        return calls === 1
          ? HttpResponse.json({ detail: "try again shortly" }, { status: 503 })
          : HttpResponse.json({ conversations: [conversation("v1", "Net debt")], next_cursor: null });
      }),
    );
    renderWithQuery(<CompanyResearch companyId="c1" />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The conversations did not load");
    await userEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("link", { name: "Net debt" })).toBeInTheDocument();
  });
});
