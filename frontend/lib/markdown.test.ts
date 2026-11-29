import { describe, expect, it } from "vitest";

import { isFigure, parseInline, parseMarkdown } from "./markdown";

describe("parseMarkdown", () => {
  it("reads headings, paragraphs and lists", () => {
    const blocks = parseMarkdown("## Revenue\nRevenue rose [1].\nIt held.\n\n- one\n- two\n\n1. first\n2. second");
    expect(blocks).toEqual([
      { kind: "heading", level: 2, text: "Revenue" },
      { kind: "paragraph", text: "Revenue rose [1].\nIt held." },
      { kind: "list", ordered: false, items: ["one", "two"] },
      { kind: "list", ordered: true, items: ["first", "second"] },
    ]);
  });

  it("reads a pipe table with alignment and pads short rows", () => {
    const [table] = parseMarkdown("| Year | Revenue |\n|:---|---:|\n| FY2025-26 | ₹2,67,021 crore [1] |\n| FY2024-25 |");
    expect(table).toEqual({
      kind: "table",
      header: ["Year", "Revenue"],
      align: ["left", "right"],
      rows: [["FY2025-26", "₹2,67,021 crore [1]"], ["FY2024-25", ""]],
    });
  });

  it("keeps markup as text, never as HTML", () => {
    expect(parseMarkdown("<script>alert(1)</script>")).toEqual([
      { kind: "paragraph", text: "<script>alert(1)</script>" },
    ]);
  });
});

describe("parseInline", () => {
  it("reads bold, italic and code, and leaves reference marks as text", () => {
    expect(parseInline("**Revenue** was *up* in `FY26` [1]")).toEqual([
      { kind: "strong", text: "Revenue" },
      { kind: "text", text: " was " },
      { kind: "em", text: "up" },
      { kind: "text", text: " in " },
      { kind: "code", text: "FY26" },
      { kind: "text", text: " [1]" },
    ]);
  });

  it("does not italicise snake_case words", () => {
    expect(parseInline("net_profit_margin rose")).toEqual([{ kind: "text", text: "net_profit_margin rose" }]);
  });
});

describe("isFigure", () => {
  it("recognises ledger figures", () => {
    for (const f of ["2,67,021", "₹49,454 crore", "(1,200)", "12.5%", "-3.1"]) expect(isFigure(f)).toBe(true);
    for (const f of ["FY2025-26 revenue", "Revenue", ""]) expect(isFigure(f)).toBe(false);
  });
});
