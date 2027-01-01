import { describe, expect, it } from "vitest";

import { batch, batchDetail, batchReport } from "@/test/batchFixtures";
import { processingIn } from "@/test/fixtures";
import { batchPollInterval, countsOf, enoughLimit, parseInr } from "./batches";

const at = (state: Parameters<typeof processingIn>[0], over = {}) => batchReport(1, { processing: processingIn(state, over) });
const held = at("waiting", { ahead: null });

describe("how often a Batch is asked for", () => {
  it.each([
    ["a draft changes only when somebody changes it", batchDetail([held]), false],
    ["a Report is at work", batchDetail([at("processing")], { status: "running" }), 5_000],
    ["all of it waits", batchDetail([at("retrying")], { status: "running" }), 15_000],
    ["other pages may still move", batchDetail([at("finished")], { status: "running" }), 15_000],
    ["paused, and a step is finishing", batchDetail([at("processing"), held], { status: "paused" }), 5_000],
    ["paused, and everything is held back", batchDetail([at("finished"), held], { status: "paused" }), false],
    ["paused, with more Reports than are shown",
      batchDetail([held], { status: "paused", outcomes: { ...batch().outcomes, unfinished: 60 } }), 15_000],
    ["finished", batchDetail([at("finished"), at("stopped")], { status: "finished" }), false],
    ["finished, and a Report is retried from its own page", batchDetail([at("processing")], { status: "finished" }), 5_000],
  ] as const)("%s", (_, shown, expected) => {
    expect(batchPollInterval(shown)).toBe(expected);
  });
});

describe("amounts", () => {
  it.each([
    ["5000", 5000], ["₹ 5,000.50", 5000.5], ["INR 1,00,000", 100000], ["0", null], ["-5", null], ["", null],
    ["12.34567", null], ["5e3", null], ["100000000", null],
  ])("reads %s", (text, amount) => expect(parseInr(text)).toBe(amount));

  it("names a limit that is enough, never a paisa less", () => {
    expect(enoughLimit(batch({ spending_limit_inr: 100.1, more_needed_inr: 0.2 }))).toBe(100.3);
    expect(enoughLimit(batch({ spending_limit_inr: 100.0001, more_needed_inr: 1 }))).toBe(101.01);
    expect(enoughLimit(batch())).toBeNull();
  });
});

describe("what became of the Reports", () => {
  const words = (b: Parameters<typeof countsOf>[0], reports?: Parameters<typeof countsOf>[1]) =>
    countsOf(b, reports).map(([label, n]) => `${label} ${n}`);

  it("tells those at work from those that wait, when it sees them all", () => {
    const b = batchDetail([
      at("processing"), held, held, batchReport(4, { outcome: "complete" }), batchReport(5, { outcome: "stopped" }),
    ], { status: "running" });
    expect(words(b, b.reports)).toEqual(["Finished 1", "With gaps 0", "Stopped 1", "Processing 1", "Waiting 2"]);
  });

  it("does not guess when it sees only some", () => {
    const outcomes = { unfinished: 60, complete: 3, with_gaps: 0, stopped: 0, cancelled: 2 };
    const b = batchDetail([at("processing")], { outcomes });
    expect(words(b, b.reports)).toEqual(["Finished 3", "With gaps 0", "Stopped 0", "Not finished 60", "Deleted 2"]);
  });
});
