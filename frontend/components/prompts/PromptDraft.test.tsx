import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { RegistryOperation, RegistryPromptDetail, RegistryPromptVersion } from "@/lib/api/schema";
import { LEAVE_UNSAVED, confirmLeave } from "@/lib/llmRegistry";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { OperationList } from "./OperationList";
import { PromptDraft, PromptDrafts } from "./PromptDraft";

const REGISTRY = `${V1}/admin/llm-registry`;

const context = (env: "local" | "prod" = "local") => ({
  env, is_admin: true, prices_as_of: "2026-12-01",
  known_prices: { "gpt-4.1": [2, 8] }, langfuse_url: null,
});

const version = (over: Partial<RegistryPromptVersion> = {}): RegistryPromptVersion => ({
  id: "v3", prompt_name: "research", version: 3, status: "live", hash: "h3",
  text: "You are a research analyst.\nCite every number.", origin: "seed", note: null,
  code_revision: null, created_by: null, created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z", approved_at: null, approved_by: null, eval_run_id: null,
  ...over,
});

const LIVE = version();
const DRAFT = version({
  id: "v4", version: 4, status: "draft", hash: "h4", origin: "screen",
  text: "You are a careful research analyst.\nCite every number.",
});
const DIFF = [
  "--- live v3", "+++ draft v4", "@@ -1,2 +1,2 @@",
  "-You are a research analyst.", "+You are a careful research analyst.", " Cite every number.",
].join("\n");

const detail = (over: Partial<RegistryPromptDetail> = {}): RegistryPromptDetail => ({
  name: "research", operation: "research.turn", review_only: false,
  live: LIVE, draft: DRAFT, diff: DIFF, gate: null,
  history: [
    { ...DRAFT, text: null },
    { ...LIVE, text: null },
    version({ id: "v2", version: 2, status: "retired", text: null }),
  ],
  ...over,
});

function serve(body: RegistryPromptDetail, env: "local" | "prod" = "local") {
  server.use(
    http.get(`${REGISTRY}/context`, () => HttpResponse.json(context(env))),
    http.get(`${REGISTRY}/prompts/research`, () => HttpResponse.json(body)),
  );
}

const editor = () => screen.findByRole("textbox", { name: "Prompt text" });

afterEach(() => vi.restoreAllMocks());

/** Counts the prompt GETs, answering each with `body()`. */
function countGets(body: () => RegistryPromptDetail) {
  const seen = { gets: 0 };
  server.use(http.get(`${REGISTRY}/prompts/research`, () => {
    seen.gets += 1;
    return HttpResponse.json(body());
  }));
  return seen;
}

describe("PromptDraft", () => {
  it("edits a draft and saves with a note", async () => {
    serve(detail());
    let sent: unknown = null;
    server.use(
      http.put(`${REGISTRY}/prompts/research/draft`, async ({ request }) => {
        sent = await request.json();
        const saved = version({ ...DRAFT, hash: "h4b", note: "shorter", text: (sent as { text: string }).text });
        // What the screen reads back after the save: the new draft text.
        server.use(http.get(`${REGISTRY}/prompts/research`, () => HttpResponse.json(detail({ draft: saved }))));
        return HttpResponse.json(saved);
      }),
    );
    const user = userEvent.setup();
    renderWithQuery(<PromptDraft name="research" />);

    const text = await editor();
    expect(text).toHaveValue(DRAFT.text);
    await user.clear(text);
    await user.type(text, "Be brief.");
    await user.type(screen.getByRole("textbox", { name: "Note" }), "shorter");
    await user.click(screen.getByRole("button", { name: "Save draft" }));

    await waitFor(() => expect(sent).toEqual({ text: "Be brief.", note: "shorter" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Draft saved (v4)");
    expect(screen.getByRole("textbox", { name: "Prompt text" })).toHaveValue("Be brief.");
  });

  it("shows a line diff against live", async () => {
    serve(detail());
    renderWithQuery(<PromptDraft name="research" />);

    const diff = await screen.findByRole("region", { name: "vs live v3" });
    const removed = within(diff).getByText("-You are a research analyst.");
    const added = within(diff).getByText("+You are a careful research analyst.");
    expect(removed).toHaveAttribute("data-line", "del");
    expect(added).toHaveAttribute("data-line", "add");
    expect(within(diff).getByText("Cite every number.", { exact: false })).toHaveAttribute("data-line", "same");
    // The live text itself is on the screen too, not only the diff.
    expect(screen.getByText(/Live v3 text/)).toBeInTheDocument();
  });

  it("shows the 'from code' badge with the revision", async () => {
    serve(detail({ draft: { ...DRAFT, origin: "code", code_revision: "abc1234" } }));
    renderWithQuery(<PromptDraft name="research" />);

    const badge = await screen.findByText(/From code/);
    expect(badge).toHaveTextContent("From code at abc1234");
  });

  it("blocks saving empty text", async () => {
    serve(detail());
    let puts = 0;
    server.use(http.put(`${REGISTRY}/prompts/research/draft`, () => {
      puts += 1;
      return HttpResponse.json(DRAFT);
    }));
    const user = userEvent.setup();
    renderWithQuery(<PromptDraft name="research" />);

    const text = await editor();
    await user.clear(text);
    await user.type(text, "   ");
    const save = screen.getByRole("button", { name: "Save draft" });
    expect(save).toBeDisabled();
    expect(screen.getByText("The prompt text can't be empty.")).toBeInTheDocument();
    fireEvent.submit(save.closest("form")!);
    await new Promise((r) => setTimeout(r, 20));
    expect(puts).toBe(0);
  });

  it("shows the server's refusal inline (409 detail, 422 validation messages)", async () => {
    serve(detail());
    server.use(http.put(`${REGISTRY}/prompts/research/draft`, () =>
      HttpResponse.json({ detail: "a draft from code holds the slot" }, { status: 409 })));
    const user = userEvent.setup();
    renderWithQuery(<PromptDraft name="research" />);

    await user.type(await editor(), "!");
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("a draft from code holds the slot");

    server.use(http.put(`${REGISTRY}/prompts/research/draft`, () =>
      HttpResponse.json({ detail: [{ loc: ["body", "text"], msg: "String should have at most 100000 characters", type: "x" }] },
        { status: 422 })));
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("String should have at most 100000 characters"));
  });

  it("starts a draft from an earlier version", async () => {
    serve(detail({ draft: null, diff: null }));
    server.use(http.get(`${REGISTRY}/prompts/research/versions/2`, () =>
      HttpResponse.json(version({ id: "v2", version: 2, status: "retired", text: "The v2 prompt." }))));
    const user = userEvent.setup();
    renderWithQuery(<PromptDraft name="research" />);

    // No draft: the editor starts from live.
    expect(await editor()).toHaveValue(LIVE.text);
    await user.selectOptions(screen.getByRole("combobox", { name: "Start from version" }), "2");
    await user.click(screen.getByRole("button", { name: "Load" }));
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Prompt text" })).toHaveValue("The v2 prompt."));
    expect(screen.getByRole("textbox", { name: "Note" })).toHaveValue("From v2");
  });

  it("discards the draft", async () => {
    serve(detail());
    let deleted = false;
    server.use(http.delete(`${REGISTRY}/prompt/research/draft`, () => {
      deleted = true;
      return new HttpResponse(null, { status: 204 });
    }));
    const user = userEvent.setup();
    renderWithQuery(<PromptDraft name="research" />);

    await user.click(await screen.findByRole("button", { name: "Discard draft" }));
    expect(deleted).toBe(false); // asks first
    await user.click(screen.getByRole("button", { name: "Discard draft v4" }));
    await waitFor(() => expect(deleted).toBe(true));
  });

  it("in prod shows the text read-only and says where drafting happens", async () => {
    serve(detail(), "prod");
    renderWithQuery(<PromptDraft name="research" />);

    expect(await screen.findByText("drafting is done on local; promote with registry-export/import")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Prompt text" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Discard draft" })).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "vs live v3" })).toBeInTheDocument();
  });
});

describe("PromptDrafts", () => {
  const op = (over: Partial<RegistryOperation>): RegistryOperation => ({
    operation: "research.turn", eval_kind: "s1", review_only: false, drafts: [],
    prompts: [{ name: "research", version: 3, hash: "h3" }], model: null, ...over,
  });

  it("opens an editor for each prompt of the selected operation, noting a shared one", async () => {
    serve(detail());
    server.use(http.get(`${REGISTRY}/operations`, () => HttpResponse.json([
      op({}),
      op({ operation: "research.plan" }),
      op({ operation: "synthesize", prompts: [{ name: "synthesize", version: 1, hash: "s" }] }),
    ])));
    renderWithQuery(<PromptDrafts operation="research.turn" />);

    expect(await editor()).toBeInTheDocument();
    expect(screen.getAllByRole("textbox", { name: "Prompt text" })).toHaveLength(1);
    expect(screen.getByText(/Shared with research\.plan/)).toBeInTheDocument();
  });
});

describe("PromptDraft keeps unsaved edits", () => {
  const op = (over: Partial<RegistryOperation>): RegistryOperation => ({
    operation: "research.turn", eval_kind: "s1", review_only: false, drafts: [],
    prompts: [{ name: "research", version: 3, hash: "h3" }], model: null, ...over,
  });

  it("marks a dirty editor and asks before switching operation", async () => {
    serve(detail());
    server.use(http.get(`${REGISTRY}/operations`, () => HttpResponse.json([
      op({}), op({ operation: "synthesize", prompts: [{ name: "synthesize", version: 1, hash: "s" }] }),
    ])));
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const user = userEvent.setup();
    renderWithQuery(<><OperationList selected="research.turn" /><PromptDrafts operation="research.turn" /></>);

    expect(await editor()).toBeInTheDocument();
    expect(confirmLeave()).toBe(true); // clean: nothing to ask
    expect(confirm).not.toHaveBeenCalled();
    expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();

    await user.type(await editor(), " Extra.");
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "synthesize" }));
    expect(confirm).toHaveBeenCalledWith(LEAVE_UNSAVED);
    expect(screen.getByRole("textbox", { name: "Prompt text" })).toHaveValue(`${DRAFT.text} Extra.`);

    // Leaving the page altogether asks the browser to warn as well.
    const leave = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(leave);
    expect(leave.defaultPrevented).toBe(true);
  });

  it("survives a refetch that changes the draft, offering to reload", async () => {
    serve(detail());
    const user = userEvent.setup();
    const { client } = renderWithQuery(<PromptDraft name="research" />);
    await user.type(await editor(), " Mine.");

    const theirs = { ...DRAFT, hash: "h4z", text: "Another admin's text." };
    server.use(http.get(`${REGISTRY}/prompts/research`, () => HttpResponse.json(detail({ draft: theirs }))));
    await client.invalidateQueries();

    expect(await screen.findByText(/The draft changed on the server/)).toHaveTextContent(
      "The draft changed on the server. Reload it? (your edits will be lost)");
    expect(screen.getByRole("textbox", { name: "Prompt text" })).toHaveValue(`${DRAFT.text} Mine.`);

    await user.click(screen.getByRole("button", { name: "Reload" }));
    await waitFor(() =>
      expect(screen.getByRole("textbox", { name: "Prompt text" })).toHaveValue("Another admin's text."));
    expect(screen.queryByText(/The draft changed on the server/)).not.toBeInTheDocument();
    expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();
  });

  it("refreshes the prompt when a save or discard is refused with 409", async () => {
    serve(detail());
    const seen = countGets(() => detail());
    server.use(
      http.put(`${REGISTRY}/prompts/research/draft`, () =>
        HttpResponse.json({ detail: "the draft was approved meanwhile" }, { status: 409 })),
      http.delete(`${REGISTRY}/prompt/research/draft`, () =>
        HttpResponse.json({ detail: "no draft to discard" }, { status: 409 })),
    );
    const user = userEvent.setup();
    renderWithQuery(<PromptDraft name="research" />);
    await user.type(await editor(), "!");
    const before = seen.gets;
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("the draft was approved meanwhile");
    await waitFor(() => expect(seen.gets).toBeGreaterThan(before));

    const again = seen.gets;
    await user.click(screen.getByRole("button", { name: "Discard draft" }));
    await user.click(screen.getByRole("button", { name: "Discard draft v4" }));
    expect(await screen.findByText("no draft to discard")).toBeInTheDocument();
    await waitFor(() => expect(seen.gets).toBeGreaterThan(again));
  });

  it("clears a stale save error on the next edit", async () => {
    serve(detail());
    server.use(http.put(`${REGISTRY}/prompts/research/draft`, () =>
      HttpResponse.json({ detail: "refused" }, { status: 409 })));
    const user = userEvent.setup();
    renderWithQuery(<PromptDraft name="research" />);
    await user.type(await editor(), "!");
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("refused");
    await user.type(screen.getByRole("textbox", { name: "Prompt text" }), "?");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("asks before loading a version over unsaved edits", async () => {
    serve(detail());
    let fetched = 0;
    server.use(http.get(`${REGISTRY}/prompts/research/versions/2`, () => {
      fetched += 1;
      return HttpResponse.json(version({ id: "v2", version: 2, status: "retired", text: "The v2 prompt." }));
    }));
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const user = userEvent.setup();
    renderWithQuery(<PromptDraft name="research" />);
    await user.type(await editor(), " Mine.");
    await user.selectOptions(screen.getByRole("combobox", { name: "Start from version" }), "2");
    await user.click(screen.getByRole("button", { name: "Load" }));
    expect(confirm).toHaveBeenCalled();
    expect(fetched).toBe(0);
    expect(screen.getByRole("textbox", { name: "Prompt text" })).toHaveValue(`${DRAFT.text} Mine.`);
  });

  it("clears the 'loaded' notice after a later save", async () => {
    serve(detail({ draft: null, diff: null }));
    server.use(
      http.get(`${REGISTRY}/prompts/research/versions/2`, () =>
        HttpResponse.json(version({ id: "v2", version: 2, status: "retired", text: "The v2 prompt." }))),
      http.put(`${REGISTRY}/prompts/research/draft`, () => HttpResponse.json({ ...DRAFT, text: "The v2 prompt." })),
    );
    const user = userEvent.setup();
    renderWithQuery(<PromptDraft name="research" />);
    await editor();
    await user.selectOptions(screen.getByRole("combobox", { name: "Start from version" }), "2");
    await user.click(screen.getByRole("button", { name: "Load" }));
    expect(await screen.findByText(/Loaded v2 into the editor/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Draft saved (v4)");
    expect(screen.queryByText(/Loaded v2 into the editor/)).not.toBeInTheDocument();
  });
});

describe("PromptDraft details", () => {
  it("classifies the diff's file headers by position, not by prefix", async () => {
    const diff = ["--- live v3", "+++ draft v4", "@@ -1,2 +1,2 @@", "----", "+++ added plus line"].join("\n");
    serve(detail({ diff }));
    renderWithQuery(<PromptDraft name="research" />);
    const region = await screen.findByRole("region", { name: "Diff against live v3" });
    expect(within(region).getByText("--- live v3")).toHaveAttribute("data-line", "file");
    expect(within(region).getByText("+++ draft v4")).toHaveAttribute("data-line", "file");
    expect(within(region).getByText("----")).toHaveAttribute("data-line", "del");
    expect(within(region).getByText("+++ added plus line")).toHaveAttribute("data-line", "add");
  });

  it("says a draft from code must be discarded before editing, and does not offer Save", async () => {
    serve(detail({ draft: { ...DRAFT, origin: "code", code_revision: "abc1234" } }));
    const user = userEvent.setup();
    renderWithQuery(<PromptDraft name="research" />);
    await user.type(await editor(), "!");
    expect(screen.getByText("This draft came from code; discard it before editing.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  });

  it("names the read-only text in prod", async () => {
    serve(detail(), "prod");
    renderWithQuery(<PromptDraft name="research" />);
    expect(await screen.findByRole("region", { name: "Draft v4 text (read-only)" })).toHaveTextContent("careful");
    expect(screen.getByRole("region", { name: "Diff against live v3" })).toBeInTheDocument();
  });
});
