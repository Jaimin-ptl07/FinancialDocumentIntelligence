import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it } from "vitest";

import { V1, renderWithQuery } from "@/test/render";
import { router, server } from "@/test/setup";
import { ConversationList, groupWithPins } from "./ConversationList";

const hoursAgo = (h: number) => new Date(Date.now() - h * 3_600_000).toISOString();

const conversations = [
  {
    conversation_id: "v1", title: "How has TCS's operating margin moved over three years?", company_id: "c1",
    company_ids: ["c1"], messages: 6, created_at: hoursAgo(1), updated_at: new Date().toISOString(),
  },
  {
    conversation_id: "v2", title: "Compare revenue growth: TCS and Infosys", company_id: null,
    company_ids: ["c1", "c2"], messages: 4, created_at: hoursAgo(24 * 20), updated_at: hoursAgo(24 * 20),
  },
  {
    conversation_id: "v3", title: "Which companies report segment revenue?", company_id: null,
    company_ids: [], messages: 2, created_at: hoursAgo(24 * 40), updated_at: hoursAgo(24 * 40),
  },
];

function handlers(list = conversations) {
  const searched: (string | null)[] = [];
  server.use(
    http.get(`${V1}/conversations`, ({ request }) => {
      const q = new URL(request.url).searchParams.get("q");
      searched.push(q);
      return HttpResponse.json({
        conversations: list.filter((c) => !q || c.title.toLowerCase().includes(q.toLowerCase())),
        next_cursor: null,
      });
    }),
    http.get(`${V1}/companies`, () =>
      HttpResponse.json({
        companies: [
          { id: "c1", cin: "L1", name: "Tata Consultancy Services", report_count: 3, latest_fiscal_year: "FY2025-26", last_activity_at: null },
          { id: "c2", cin: "L2", name: "Infosys", report_count: 2, latest_fiscal_year: "FY2025-26", last_activity_at: null },
        ],
      }),
    ),
  );
  return searched;
}

const menuFor = async (title: RegExp) => {
  await userEvent.click(screen.getByRole("button", { name: title }));
  return screen.findByRole("menu");
};

describe("ConversationList", () => {
  beforeEach(() => localStorage.clear());

  it("groups Conversations by when they were last active, with their Company and time", async () => {
    handlers();
    renderWithQuery(<ConversationList activeId="v1" />);
    const today = await screen.findByRole("region", { name: "Today" });
    const link = within(today).getByRole("link", { name: /How has TCS's operating margin moved/ });
    expect(link).toHaveAttribute("href", "/research/v1");
    expect(link).toHaveAttribute("aria-current", "page");
    // The Company chip resolves through the Companies list; more than one is counted.
    await waitFor(() => expect(link).toHaveTextContent("Tata Consultancy Services"));
    expect(link).toHaveTextContent("just now");
    const older = screen.getByRole("region", { name: "Older" });
    expect(within(older).getByRole("link", { name: /Compare revenue growth/ })).toHaveTextContent("Tata Consultancy Services+1");
    expect(within(older).getByRole("link", { name: /Which companies report segment revenue/ })).toHaveTextContent("All companies");
    // The exact time sits behind the relative one.
    expect(within(today).getByText("just now")).toHaveAttribute("title");
    expect(screen.getByRole("link", { name: "New research" })).toHaveAttribute("href", "/research");
  });

  it("pins a Conversation into its own group on this device, and unpins it", async () => {
    handlers();
    renderWithQuery(<ConversationList activeId={null} />);
    await screen.findByRole("region", { name: "Older" });
    expect(screen.queryByRole("region", { name: "Pinned" })).toBeNull();
    await userEvent.click(within(await menuFor(/Actions for Compare revenue growth/)).getByRole("menuitem", { name: "Pin" }));
    const pinned = await screen.findByRole("region", { name: "Pinned" });
    expect(within(pinned).getByRole("link", { name: /Compare revenue growth/ })).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Older" })).queryByRole("link", { name: /Compare revenue growth/ })).toBeNull();
    expect(JSON.parse(localStorage.getItem("fdi-research-pins") ?? "[]")).toEqual(["v2"]);
    await userEvent.click(within(await menuFor(/Actions for Compare revenue growth/)).getByRole("menuitem", { name: "Unpin" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Pinned" })).toBeNull());
  });

  it("renames a Conversation from its menu", async () => {
    const patched: unknown[] = [];
    handlers();
    server.use(
      http.patch(`${V1}/conversations/v2`, async ({ request }) => {
        patched.push(await request.json());
        return HttpResponse.json({ ...conversations[1], title: "TCS v Infosys revenue" });
      }),
    );
    renderWithQuery(<ConversationList activeId={null} />);
    await screen.findByRole("region", { name: "Older" });
    await userEvent.click(within(await menuFor(/Actions for Compare revenue growth/)).getByRole("menuitem", { name: "Rename" }));
    const field = await screen.findByLabelText("Conversation title");
    await userEvent.clear(field);
    await userEvent.type(field, "TCS v Infosys revenue{Enter}");
    await waitFor(() => expect(patched).toEqual([{ title: "TCS v Infosys revenue" }]));
  });

  it("deletes the open Conversation after confirming, and returns to a new one", async () => {
    let deleted = false;
    handlers();
    server.use(
      http.delete(`${V1}/conversations/v1`, () => {
        deleted = true;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderWithQuery(<ConversationList activeId="v1" />);
    await screen.findByRole("region", { name: "Today" });
    await userEvent.click(within(await menuFor(/Actions for How has TCS/)).getByRole("menuitem", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete this conversation?" });
    expect(dialog).toHaveTextContent("Its runs stay in the Audit log");
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(deleted).toBe(true));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/research"));
  });

  it("searches titles and messages on the server, and says when nothing matches", async () => {
    const searched = handlers();
    renderWithQuery(<ConversationList activeId={null} />);
    await screen.findByRole("region", { name: "Older" });
    await userEvent.type(screen.getByLabelText("Search conversations"), "segment");
    await waitFor(() => expect(searched).toContain("segment"));
    await waitFor(() => expect(screen.getAllByRole("link", { name: /./ })).toHaveLength(2));
    await userEvent.clear(screen.getByLabelText("Search conversations"));
    await userEvent.type(screen.getByLabelText("Search conversations"), "zzz");
    expect(await screen.findByText("No conversation matches “zzz”.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show all conversations" }));
    expect(await screen.findByRole("region", { name: "Today" })).toBeInTheDocument();
  });

  it("offers a retry when the list does not load", async () => {
    let fail = true;
    server.use(
      http.get(`${V1}/companies`, () => HttpResponse.json({ companies: [] })),
      http.get(`${V1}/conversations`, () =>
        fail
          ? HttpResponse.json({ detail: "The history is unavailable." }, { status: 503 })
          : HttpResponse.json({ conversations, next_cursor: null }),
      ),
    );
    renderWithQuery(<ConversationList activeId={null} />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Conversations did not load");
    expect(alert).toHaveTextContent("The history is unavailable.");
    fail = false;
    await userEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("region", { name: "Today" })).toBeInTheDocument();
  });

  it("lifts pinned Conversations out of their date groups, in pin order", () => {
    const now = new Date();
    const groups = groupWithPins(conversations, ["v3", "gone", "v1"], now);
    expect(groups.map((g) => [g.group, g.items.map((c) => c.conversation_id)])).toEqual([
      ["Pinned", ["v3", "v1"]],
      ["Older", ["v2"]],
    ]);
    expect(groupWithPins(conversations, [], now)[0].group).toBe("Today");
  });
});
