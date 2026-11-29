import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Button } from "./Button";
import { FileDrop, accepts } from "./FileDrop";
import { Input } from "./Input";
import { StatusMark } from "./StatusMark";
import { Table, type Column } from "./Table";
import { Tabs } from "./Tabs";
import { ToastProvider, useToast } from "./Toast";

describe("Tabs", () => {
  const items = [
    { id: "a", label: "Overview" },
    { id: "b", label: "Reports", disabled: true },
    { id: "c", label: "Research" },
  ];

  it("moves with the arrow keys, skipping a disabled tab and wrapping", async () => {
    render(<Tabs label="Sections" items={items} renderPanel={(id) => <p>panel {id}</p>} />);
    const overview = screen.getByRole("tab", { name: "Overview" });
    expect(overview).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveTextContent("panel a");

    overview.focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "Research" })).toHaveFocus();
    expect(screen.getByRole("tab", { name: "Research" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveTextContent("panel c");

    await userEvent.keyboard("{ArrowRight}");
    expect(overview).toHaveFocus();
    await userEvent.keyboard("{End}");
    expect(screen.getByRole("tab", { name: "Research" })).toHaveFocus();
  });

  it("keeps only the selected tab in the Tab order", () => {
    render(<Tabs label="Sections" items={items} defaultValue="c" />);
    expect(screen.getByRole("tab", { name: "Research" })).toHaveAttribute("tabindex", "0");
    expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute("tabindex", "-1");
  });
});

describe("Table", () => {
  type Row = { id: string; name: string; revenue: number | null };
  const rows: Row[] = [
    { id: "1", name: "Bharti Airtel", revenue: 150 },
    { id: "2", name: "Reliance", revenue: null },
    { id: "3", name: "Infosys", revenue: 1200 },
  ];
  const columns: Column<Row>[] = [
    { key: "name", header: "Company", sortValue: (r) => r.name },
    { key: "revenue", header: "Revenue", numeric: true, sortValue: (r) => r.revenue, cell: (r) => r.revenue ?? "—" },
  ];
  const names = () =>
    screen
      .getAllByRole("row")
      .slice(1)
      .map((r) => within(r).getAllByRole("cell")[0].textContent);

  it("sorts by a column, announces the order, and reverses on a second press", async () => {
    render(<Table caption="Companies" columns={columns} rows={rows} rowKey={(r) => r.id} />);
    const header = screen.getByRole("columnheader", { name: /Revenue/ });
    expect(header).toHaveAttribute("aria-sort", "none");

    await userEvent.click(within(header).getByRole("button"));
    expect(header).toHaveAttribute("aria-sort", "ascending");
    // Numeric, not lexical: 150 before 1200. The missing value is last.
    expect(names()).toEqual(["Bharti Airtel", "Infosys", "Reliance"]);

    await userEvent.click(within(header).getByRole("button"));
    expect(header).toHaveAttribute("aria-sort", "descending");
    // Still last when descending.
    expect(names()).toEqual(["Infosys", "Bharti Airtel", "Reliance"]);
  });

  it("says so when there are no rows", () => {
    render(
      <Table caption="Companies" columns={columns} rows={[]} rowKey={(r) => r.id} empty="No Companies yet." />,
    );
    expect(screen.getByRole("cell", { name: "No Companies yet." })).toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Companies" })).toBeInTheDocument();
  });
});

describe("Toast", () => {
  afterEach(() => vi.useRealTimers());

  function Trigger({ state }: { state?: "failed" | "verified" }) {
    const { toast } = useToast();
    return (
      <button type="button" onClick={() => toast({ title: "Upload finished", state })}>
        Notify
      </button>
    );
  }

  it("announces a notice politely and lets it go on its own", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(
      <ToastProvider>
        <Trigger state="verified" />
      </ToastProvider>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Notify" }));
    const region = screen.getByRole("region", { name: "Notifications" });
    expect(within(region).getByRole("status")).toHaveTextContent("Upload finished");

    act(() => {
      vi.advanceTimersByTime(5_100);
    });
    expect(within(region).queryByRole("status")).not.toBeInTheDocument();
  });

  it("keeps a failure as an alert until it is dismissed", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(
      <ToastProvider>
        <Trigger state="failed" />
      </ToastProvider>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Notify" }));
    act(() => {
      vi.advanceTimersByTime(60_000);
    });
    expect(screen.getByRole("alert")).toHaveTextContent("Upload finished");

    await userEvent.click(screen.getByRole("button", { name: "Dismiss notification" }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("refuses to work outside a provider rather than dropping notices", () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    expect(() => render(<Trigger />)).toThrow(/ToastProvider/);
  });
});

describe("FileDrop", () => {
  const pdf = new File(["%PDF"], "report.pdf", { type: "application/pdf" });
  const png = new File(["x"], "scan.png", { type: "image/png" });

  it("matches extensions, exact types and wildcards", () => {
    expect(accepts(pdf, "application/pdf")).toBe(true);
    expect(accepts(pdf, ".pdf")).toBe(true);
    expect(accepts(png, "image/*")).toBe(true);
    expect(accepts(png, "application/pdf,.pdf")).toBe(false);
    expect(accepts(png, undefined)).toBe(true);
  });

  it("hands a chosen file over, and says so when one is refused", async () => {
    const onFiles = vi.fn();
    render(<FileDrop label="Annual report PDF" accept="application/pdf" files={[]} onFiles={onFiles} />);
    const input = screen.getByLabelText("Annual report PDF");

    await userEvent.upload(input, pdf);
    expect(onFiles).toHaveBeenCalledWith([pdf]);

    // userEvent.upload honours `accept` itself; turn that off to exercise
    // the component's own filter, which is what a drop goes through.
    await userEvent.upload(input, png, { applyAccept: false } as never);
    expect(screen.getByRole("alert")).toHaveTextContent("scan.png");
    expect(onFiles).toHaveBeenCalledTimes(1);
  });

  it("takes a dropped file through the same filter", () => {
    const onFiles = vi.fn();
    render(<FileDrop label="Annual report PDF" accept="application/pdf" files={[]} onFiles={onFiles} />);
    const zone = screen.getByLabelText("Annual report PDF").closest("label")!;
    const dataTransfer = { files: [png, pdf] } as unknown as DataTransfer;
    act(() => {
      zone.dispatchEvent(Object.assign(new Event("drop", { bubbles: true, cancelable: true }), { dataTransfer }));
    });
    expect(onFiles).toHaveBeenCalledWith([pdf]);
  });
});

describe("Input and Button", () => {
  it("wires label, hint and error to the control", () => {
    render(<Input label="Company name" hint="As printed on the report" error="Required" />);
    const input = screen.getByRole("textbox", { name: "Company name" });
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input).toHaveAccessibleDescription("As printed on the report Required");
  });

  it("disables a busy button and says what it is doing", () => {
    render(
      <Button busy busyLabel="Uploading">
        Start reading
      </Button>,
    );
    const button = screen.getByRole("button", { name: "Uploading" });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("aria-busy", "true");
  });
});

describe("StatusMark", () => {
  it("carries the state in words and a glyph, not colour alone", () => {
    render(<StatusMark state="awaiting" />);
    const mark = screen.getByText("Awaiting approval");
    expect(mark).toHaveAttribute("data-state", "awaiting");
    expect(mark.querySelector("[aria-hidden='true']")).toHaveTextContent("◆");
  });
});
