import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { RegistryModelConfig, RegistryModelDetail } from "@/lib/api/schema";
import { LEAVE_UNSAVED, confirmLeave, listPrices } from "@/lib/llmRegistry";
import { V1, renderWithQuery } from "@/test/render";
import { server } from "@/test/setup";
import { ModelDraft } from "./ModelDraft";

const REGISTRY = `${V1}/admin/llm-registry`;

const context = (env: "local" | "prod" = "local") => ({
  env, is_admin: true, prices_as_of: "2026-12-02",
  known_prices: { "gpt-4.1": [2, 8], "gpt-4.1-mini": [0.4, 1.6] }, langfuse_url: null,
});

const config = (over: Partial<RegistryModelConfig> = {}): RegistryModelConfig => ({
  id: "m1", operation: "research.turn", version: 1, status: "live",
  deployment: "gpt41", model: "gpt-4.1", temperature: 0,
  input_usd_per_mtok: 2, output_usd_per_mtok: 8, origin: "seed", note: null,
  created_by: null, created_at: "2026-12-01T10:00:00Z", updated_at: "2026-12-01T10:00:00Z",
  approved_at: null, approved_by: null, eval_run_id: null,
  ...over,
});

const detail = (op = "research.turn", over: Partial<RegistryModelDetail> = {}): RegistryModelDetail => {
  const live = config({ operation: op });
  return { operation: op, review_only: false, live, draft: null, gate: null, history: [live], ...over };
};

function serve(body: RegistryModelDetail, env: "local" | "prod" = "local") {
  server.use(
    http.get(`${REGISTRY}/context`, () => HttpResponse.json(context(env))),
    http.get(`${REGISTRY}/models/${body.operation}`, () => HttpResponse.json(body)),
  );
}

const field = (name: string) => screen.findByRole("textbox", { name });
const spin = (name: string) => screen.findByRole("spinbutton", { name });
/** The model input offers the known models (a datalist): a combobox. */
const modelField = () => screen.findByRole("combobox", { name: "Model" });

describe("listPrices", () => {
  it("matches like the server: any case, build date ignored", () => {
    const known = context().known_prices;
    expect(listPrices(known, "GPT-4.1-2025-04-14")).toEqual([2, 8]);
    expect(listPrices(known, " gpt-4.1-mini ")).toEqual([0.4, 1.6]);
    expect(listPrices(known, "gpt-5")).toBeNull();
  });
});

describe("ModelDraft", () => {
  it("pre-fills known prices and shows the as-of date", async () => {
    serve(detail());
    let sent: Record<string, unknown> | null = null;
    server.use(http.put(`${REGISTRY}/models/research.turn/draft`, async ({ request }) => {
      sent = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ draft: config({ id: "m2", version: 2, status: "draft", model: "gpt-4.1-mini",
        input_usd_per_mtok: 0.4, output_usd_per_mtok: 1.6 }), prices_as_of: "2026-12-02" });
    }));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    const model = await modelField();
    await user.clear(model);
    await user.type(model, "GPT-4.1-mini-2025-04-14");

    expect(screen.getByRole("textbox", { name: "Input $ per 1M tokens" })).toHaveValue("0.4");
    expect(screen.getByRole("textbox", { name: "Output $ per 1M tokens" })).toHaveValue("1.6");
    expect(screen.getByText("prices as of 2026-12-02")).toBeInTheDocument();

    // The admin may override a pre-filled price; the as-of note then goes.
    const output = screen.getByRole("textbox", { name: "Output $ per 1M tokens" });
    await user.clear(output);
    await user.type(output, "1.75");
    expect(screen.queryByText("prices as of 2026-12-02")).not.toBeInTheDocument();
    expect(screen.getByText("prices differ from the list for GPT-4.1-mini-2025-04-14")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Save model draft" }));
    await waitFor(() => expect(sent).toEqual({
      deployment: "gpt41", model: "GPT-4.1-mini-2025-04-14", temperature: 0,
      input_usd_per_mtok: "0.4", output_usd_per_mtok: "1.75", note: null,
    }));
  });

  it("leaves list prices to the server so it records their date", async () => {
    serve(detail());
    let sent: Record<string, unknown> | null = null;
    server.use(http.put(`${REGISTRY}/models/research.turn/draft`, async ({ request }) => {
      sent = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ draft: config({ id: "m2", version: 2, status: "draft", model: "gpt-4.1-mini" }),
        prices_as_of: "2026-12-02" });
    }));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    const model = await modelField();
    await user.clear(model);
    await user.type(model, "gpt-4.1-mini");
    await user.click(screen.getByRole("button", { name: "Save model draft" }));

    await waitFor(() => expect(sent).toEqual({
      deployment: "gpt41", model: "gpt-4.1-mini", temperature: 0, note: null,
    }));
    expect(await screen.findByText(/Model draft saved \(v2\), list prices as of 2026-12-02/)).toBeInTheDocument();
  });

  it("requires prices for an unknown model", async () => {
    serve(detail());
    let puts = 0;
    server.use(http.put(`${REGISTRY}/models/research.turn/draft`, () => {
      puts += 1;
      return HttpResponse.json({ draft: config(), prices_as_of: null });
    }));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    const model = await modelField();
    await user.clear(model);
    await user.type(model, "gpt-5-preview");

    const input = screen.getByRole("textbox", { name: "Input $ per 1M tokens" });
    expect(input).toHaveValue("");
    expect(screen.getByText("Prices are required for an unknown model.")).toBeInTheDocument();
    const save = screen.getByRole("button", { name: "Save model draft" });
    expect(save).toBeDisabled();

    await user.type(input, "3");
    await user.type(screen.getByRole("textbox", { name: "Output $ per 1M tokens" }), "12.12345");
    expect(screen.getByText("At most 4 decimal places.")).toBeInTheDocument();
    expect(save).toBeDisabled();
    expect(puts).toBe(0);
  });

  it("refuses a bad deployment name before the server does", async () => {
    serve(detail());
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    const deployment = await field("Deployment");
    await user.clear(deployment);
    await user.type(deployment, "-bad name");
    expect(screen.getByText(/letters, digits/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save model draft" })).toBeDisabled();
  });

  it("shows the server's refusal", async () => {
    serve(detail());
    server.use(http.put(`${REGISTRY}/models/research.turn/draft`, () =>
      HttpResponse.json({ detail: { message: "temperature must be between 0 and 2", problems: [] } }, { status: 422 })));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    await user.type(await field("Note"), "try");
    await user.click(screen.getByRole("button", { name: "Save model draft" }));
    expect(await screen.findByText("temperature must be between 0 and 2")).toBeInTheDocument();
  });

  it("test call shows the served build or the error", async () => {
    serve(detail());
    const asked: string[] = [];
    server.use(http.post(`${REGISTRY}/models/research.turn/test-call`, async ({ request }) => {
      const { deployment } = (await request.json()) as { deployment: string };
      asked.push(deployment);
      return deployment === "gpt41"
        ? HttpResponse.json({ ok: true, model_build: "gpt-4.1-2025-04-14", error_kind: null })
        : HttpResponse.json({ ok: false, model_build: null, error_kind: "http_404" });
    }));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    await user.click(await screen.findByRole("button", { name: "Test call" }));
    expect(await screen.findByText("gpt41: served by gpt-4.1-2025-04-14")).toBeInTheDocument();

    // It tests the deployment in the form, not the stored one.
    const deployment = screen.getByRole("textbox", { name: "Deployment" });
    await user.clear(deployment);
    await user.type(deployment, "gone");
    await user.click(screen.getByRole("button", { name: "Test call" }));
    expect(await screen.findByText("gone: test call failed: http_404")).toBeInTheDocument();
    expect(asked).toEqual(["gpt41", "gone"]);
  });

  // The extraction read-cache keys on the deployment (pipeline/extractor
  // `engine_versions`), not on the model, temperature or prices.
  it("warns that an extract.field deployment change re-reads every Field", async () => {
    serve(detail("extract.field"));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="extract.field" />);

    const deployment = await field("Deployment");
    expect(screen.queryByText(/re-reads every Field/)).not.toBeInTheDocument();
    await user.clear(deployment);
    await user.type(deployment, "gpt41-eu");
    expect(screen.getByText(/re-reads every Field/)).toBeInTheDocument();
  });

  it("warns that even a price change re-classifies for semantic.classify", async () => {
    serve(detail("semantic.classify"));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="semantic.classify" />);

    const input = await field("Input $ per 1M tokens");
    expect(screen.queryByText(/re-classifies every document/)).not.toBeInTheDocument();
    await user.clear(input);
    await user.type(input, "2.5");
    expect(screen.getByText(/re-classifies every document/)).toBeInTheDocument();
    // The note describes the price inputs it is about.
    expect(input).toHaveAccessibleDescription(/re-classifies every document/);
  });

  it("warns that a fog.mapping config change re-maps documents", async () => {
    serve(detail("fog.mapping"));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="fog.mapping" />);

    const temperature = await spin("Temperature");
    await user.clear(temperature);
    await user.type(temperature, "0.2");
    expect(screen.getByText(/re-maps every document/)).toBeInTheDocument();
  });

  it("in prod hides the draft controls but keeps the test call", async () => {
    serve(detail(), "prod");
    renderWithQuery(<ModelDraft operation="research.turn" />);

    expect(await screen.findByRole("button", { name: "Test call" })).toBeEnabled();
    expect(screen.getByText(/drafting is done on local/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save model draft" })).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "Model" })).not.toBeInTheDocument();
  });

  it("opens on the draft and can discard it", async () => {
    const draft = config({ id: "m2", version: 2, status: "draft", model: "gpt-4.1-mini", deployment: "mini",
      input_usd_per_mtok: 0.4, output_usd_per_mtok: 1.6, note: "cheaper" });
    serve(detail("research.turn", { draft, history: [draft, config()] }));
    let deleted = false;
    server.use(http.delete(`${REGISTRY}/model/research.turn/draft`, () => {
      deleted = true;
      return new HttpResponse(null, { status: 204 });
    }));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    expect(await field("Deployment")).toHaveValue("mini");
    expect(screen.getByRole("combobox", { name: "Model" })).toHaveValue("gpt-4.1-mini");
    await user.click(screen.getByRole("button", { name: "Discard model draft" }));
    await user.click(screen.getByRole("button", { name: "Discard model draft v2" }));
    await waitFor(() => expect(deleted).toBe(true));
  });

  it("renders nothing for a non-admin", async () => {
    let asked = false;
    server.use(
      http.get(`${REGISTRY}/context`, () => HttpResponse.json({ detail: "admins only" }, { status: 403 })),
      http.get(`${REGISTRY}/models/research.turn`, () => {
        asked = true;
        return HttpResponse.json(detail());
      }),
    );
    const { container } = renderWithQuery(<ModelDraft operation="research.turn" />);
    await waitFor(() => expect(container).toBeEmptyDOMElement());
    expect(asked).toBe(false);
  });

  it("says so when the operation has no model config", async () => {
    server.use(
      http.get(`${REGISTRY}/context`, () => HttpResponse.json(context())),
      http.get(`${REGISTRY}/models/fog.reason`, () => HttpResponse.json({ detail: "no model config" }, { status: 404 })),
    );
    renderWithQuery(<ModelDraft operation="fog.reason" />);
    expect(await screen.findByText(/fog.reason has no model config/)).toBeInTheDocument();
  });
});

describe("ModelDraft prices never go stale", () => {
  const price = (side: "Input" | "Output") => screen.getByRole("textbox", { name: `${side} $ per 1M tokens` });
  /** Pick a model in one step, as choosing from the datalist does. */
  const pick = async (model: string) => fireEvent.change(await modelField(), { target: { value: model } });

  it("a known model replaces prices typed for another model", async () => {
    serve(detail());
    let sent: Record<string, unknown> | null = null;
    server.use(http.put(`${REGISTRY}/models/research.turn/draft`, async ({ request }) => {
      sent = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ draft: config({ id: "m2", version: 2, status: "draft" }), prices_as_of: "2026-12-02" });
    }));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    await modelField();
    await user.clear(price("Output"));
    await user.type(price("Output"), "9");
    expect(screen.getByText("prices differ from the list for gpt-4.1")).toBeInTheDocument();

    await pick("gpt-4.1-mini");
    expect(price("Input")).toHaveValue("0.4");
    expect(price("Output")).toHaveValue("1.6");
    expect(screen.getByText("prices as of 2026-12-02")).toBeInTheDocument();
    expect(screen.queryByText(/prices differ/)).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Save model draft" }));
    await waitFor(() => expect(sent).toEqual({ deployment: "gpt41", model: "gpt-4.1-mini", temperature: 0, note: null }));
  });

  it("keeps prices typed for the same model under another spelling", async () => {
    serve(detail());
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    await modelField();
    await user.clear(price("Output"));
    await user.type(price("Output"), "9");
    await pick("GPT-4.1-2025-04-14");
    expect(price("Output")).toHaveValue("9");
    expect(screen.getByText("prices differ from the list for GPT-4.1-2025-04-14")).toBeInTheDocument();
  });

  it("an unknown model clears prices that came from another model", async () => {
    serve(detail());
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    await modelField();
    await user.clear(price("Output"));
    await user.type(price("Output"), "9");
    await pick("gpt-5");
    expect(price("Input")).toHaveValue("");
    expect(price("Output")).toHaveValue("");
    expect(screen.getByText("Prices are required for an unknown model.")).toBeInTheDocument();

    // Prices typed for one unknown model do not carry to another either.
    await user.type(price("Input"), "3");
    await user.type(price("Output"), "12");
    await pick("gpt-6");
    expect(price("Input")).toHaveValue("");
    expect(screen.getByRole("button", { name: "Save model draft" })).toBeDisabled();
  });

  it("a price typed back to the list value is list prices again", async () => {
    serve(detail());
    let sent: Record<string, unknown> | null = null;
    server.use(http.put(`${REGISTRY}/models/research.turn/draft`, async ({ request }) => {
      sent = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ draft: config({ id: "m2", version: 2, status: "draft" }), prices_as_of: "2026-12-02" });
    }));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    await modelField();
    await user.clear(price("Output"));
    await user.type(price("Output"), "8.0");
    expect(screen.getByText("prices as of 2026-12-02")).toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: "Note" }), "same");
    await user.click(screen.getByRole("button", { name: "Save model draft" }));
    await waitFor(() => expect(sent).toEqual({ deployment: "gpt41", model: "gpt-4.1", temperature: 0, note: "same" }));
  });

  it("an extract.field model, temperature or price change on the same deployment does not warn", async () => {
    serve(detail("extract.field"));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="extract.field" />);
    await pick("gpt-4.1-mini");
    expect(price("Input")).toHaveValue("0.4");
    const temperature = screen.getByRole("spinbutton", { name: "Temperature" });
    await user.clear(temperature);
    await user.type(temperature, "0.5");
    await user.clear(price("Output"));
    await user.type(price("Output"), "3");
    expect(screen.queryByText(/re-reads every Field/)).not.toBeInTheDocument();
  });
});

describe("ModelDraft test call", () => {
  it("never shows a result for a deployment no longer in the form", async () => {
    serve(detail());
    let answer: (() => void) | null = null;
    let answered = false;
    server.use(http.post(`${REGISTRY}/models/research.turn/test-call`, async () => {
      await new Promise<void>((resolve) => { answer = resolve; });
      answered = true;
      return HttpResponse.json({ ok: true, model_build: "gpt-4.1-2025-04-14", error_kind: null });
    }));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    await user.click(await screen.findByRole("button", { name: "Test call" }));
    await waitFor(() => expect(answer).not.toBeNull());
    const deployment = screen.getByRole("textbox", { name: "Deployment" });
    await user.clear(deployment);
    await user.type(deployment, "other");
    answer!();

    // The superseded answer lands, but is not shown for "other".
    await waitFor(() => expect(answered).toBe(true));
    await new Promise((r) => setTimeout(r, 100));
    expect(screen.queryByText(/served by/i)).not.toBeInTheDocument();
  });
});

describe("ModelDraft unsaved edits", () => {
  afterEach(() => vi.restoreAllMocks());

  it("counts as unsaved for leaving the page", async () => {
    serve(detail());
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const user = userEvent.setup();
    const { unmount } = renderWithQuery(<ModelDraft operation="research.turn" />);

    await modelField();
    expect(confirmLeave()).toBe(true);
    await user.type(screen.getByRole("textbox", { name: "Note" }), "x");
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
    expect(confirmLeave()).toBe(false);
    expect(confirm).toHaveBeenCalledWith(LEAVE_UNSAVED);

    unmount();
    expect(confirmLeave()).toBe(true);
  });
});

describe("ModelDraft operation switch", () => {
  afterEach(() => vi.restoreAllMocks());

  it("a dirty form on A shows B's config after a switch, and saves B's state to B", async () => {
    const synth = detail("synthesize", {
      live: config({ id: "s1", operation: "synthesize", deployment: "synth", model: "gpt-4.1-mini",
        input_usd_per_mtok: 0.4, output_usd_per_mtok: 1.6 }),
    });
    serve(detail());
    serve(synth);
    const puts: { url: string; body: Record<string, unknown> }[] = [];
    server.use(http.put(`${REGISTRY}/models/:op/draft`, async ({ request }) => {
      puts.push({ url: new URL(request.url).pathname, body: (await request.json()) as Record<string, unknown> });
      return HttpResponse.json({ draft: config({ id: "s2", operation: "synthesize", version: 2, status: "draft" }),
        prices_as_of: "2026-12-02" });
    }));
    const user = userEvent.setup();
    const { client, rerender } = renderWithQuery(<ModelDraft operation="research.turn" />);

    // Dirty on A: another deployment and a note.
    const deployment = await field("Deployment");
    await user.clear(deployment);
    await user.type(deployment, "edited-for-a");
    await user.type(screen.getByRole("textbox", { name: "Note" }), "for A");
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();

    // Switch to B (the admin accepted leaving, or went back/forward).
    rerender(<QueryClientProvider client={client}><ModelDraft operation="synthesize" /></QueryClientProvider>);

    await waitFor(() => expect(screen.getByRole("textbox", { name: "Deployment" })).toHaveValue("synth"));
    expect(screen.getByRole("combobox", { name: "Model" })).toHaveValue("gpt-4.1-mini");
    expect(screen.getByRole("textbox", { name: "Note" })).toHaveValue("");
    expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();
    // A's dirty entry is gone with A's form.
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    expect(confirmLeave()).toBe(true);
    expect(confirm).not.toHaveBeenCalled();

    await user.type(screen.getByRole("textbox", { name: "Note" }), "for B");
    await user.click(screen.getByRole("button", { name: "Save model draft" }));
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0]).toEqual({
      url: "/api/v1/admin/llm-registry/models/synthesize/draft",
      body: { deployment: "synth", model: "gpt-4.1-mini", temperature: 0, note: "for B" },
    });
  });
});

describe("ModelDraft accessibility and test-call control", () => {
  it("ties the price note to the price inputs", async () => {
    serve(detail());
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    const output = await field("Output $ per 1M tokens");
    await user.clear(output);
    await user.type(output, "9");
    expect(output).toHaveAccessibleDescription(/prices differ from the list for gpt-4\.1/);
    expect(screen.getByRole("textbox", { name: "Input $ per 1M tokens" }))
      .toHaveAccessibleDescription(/prices differ from the list for gpt-4\.1/);
  });

  it("shows a slow answer while the tested deployment is unchanged", async () => {
    serve(detail());
    let answer: (() => void) | null = null;
    server.use(http.post(`${REGISTRY}/models/research.turn/test-call`, async () => {
      await new Promise<void>((resolve) => { answer = resolve; });
      return HttpResponse.json({ ok: true, model_build: "gpt-4.1-2025-04-14", error_kind: null });
    }));
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    await user.click(await screen.findByRole("button", { name: "Test call" }));
    await waitFor(() => expect(answer).not.toBeNull());
    await user.type(screen.getByRole("textbox", { name: "Note" }), "unrelated edit");
    answer!();
    expect(await screen.findByText("gpt41: served by gpt-4.1-2025-04-14")).toBeInTheDocument();
  });
});

describe("ModelDraft conflicts", () => {
  it("reads the config again when a save or discard meets a 409", async () => {
    const draft = config({ id: "m2", version: 2, status: "draft", model: "gpt-4.1-mini", deployment: "mini",
      input_usd_per_mtok: 0.4, output_usd_per_mtok: 1.6 });
    let reads = 0;
    server.use(
      http.get(`${REGISTRY}/context`, () => HttpResponse.json(context())),
      http.get(`${REGISTRY}/models/research.turn`, () => {
        reads += 1;
        return HttpResponse.json(detail("research.turn", { draft, history: [draft, config()] }));
      }),
      http.put(`${REGISTRY}/models/research.turn/draft`, () =>
        HttpResponse.json({ detail: "the draft moved on" }, { status: 409 })),
      http.delete(`${REGISTRY}/model/research.turn/draft`, () =>
        HttpResponse.json({ detail: "the draft was approved" }, { status: 409 })),
    );
    const user = userEvent.setup();
    renderWithQuery(<ModelDraft operation="research.turn" />);

    await modelField();
    const before = reads;
    await user.click(screen.getByRole("button", { name: "Save model draft" }));
    expect(await screen.findByText("the draft moved on")).toBeInTheDocument();
    await waitFor(() => expect(reads).toBeGreaterThan(before));

    const again = reads;
    await user.click(screen.getByRole("button", { name: "Discard model draft" }));
    await user.click(screen.getByRole("button", { name: "Discard model draft v2" }));
    expect(await screen.findByText("the draft was approved")).toBeInTheDocument();
    await waitFor(() => expect(reads).toBeGreaterThan(again));
  });
});
