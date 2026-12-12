/** The primitives added by the redesign (ADR-0028): what a keyboard and a
 *  screen reader get from each. */

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { IconButton } from "./Button";
import { Combobox } from "./Combobox";
import { CopyButton } from "./CopyButton";
import { Crumbs } from "./Crumbs";
import { type DataColumn, DataTable, visibleColumns } from "./DataTable";
import { ErrorState } from "./Feedback";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "./Menu";
import { Search } from "./Search";
import { Sparkline, sparkPaths } from "./Sparkline";
import { StatCard } from "./StatCard";
import { ExtractionPill, StatusPill } from "./StatusPill";
import { Tooltip } from "./Tooltip";

type Row = { id: string; name: string; sector: string | null; filings: number };
const ROWS: Row[] = [
  { id: "tcs", name: "Tata Consultancy Services", sector: null, filings: 3 },
  { id: "ril", name: "Reliance Industries", sector: null, filings: 2 },
  { id: "infy", name: "Infosys", sector: null, filings: 1 },
];
const COLUMNS: DataColumn<Row>[] = [
  { key: "name", header: "Company", pinned: true, sortValue: (r) => r.name, cell: (r) => r.name },
  { key: "sector", header: "Sector", isEmpty: (r) => !r.sector, cell: (r) => r.sector ?? "—" },
  { key: "filings", header: "Filings", numeric: true, sortValue: (r) => r.filings, cell: (r) => r.filings },
];
const names = () =>
  screen
    .getAllByRole("row")
    .slice(1)
    .map((r) => within(r).getAllByRole("cell")[0].textContent);

describe("DataTable", () => {
  beforeEach(() => localStorage.clear());

  it("hides a column that is empty on every row, until the reader asks for it", async () => {
    render(<DataTable caption="Companies" tableId="t1" columns={COLUMNS} rows={ROWS} rowKey={(r) => r.id} />);
    expect(screen.queryByRole("columnheader", { name: "Sector" })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Columns" }));
    // The row's name is pinned: it is not something to hide.
    expect(screen.queryByRole("menuitemcheckbox", { name: "Company" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("menuitemcheckbox", { name: "Sector" }));
    // The menu stays open for more choices; Escape closes it.
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("columnheader", { name: "Sector" })).toBeInTheDocument();
    expect(JSON.parse(localStorage.getItem("fdi-table-columns:t1")!)).toEqual({ sector: true });
  });

  it("keeps a column with any value, and does not judge emptiness before the rows arrive", () => {
    const some = [{ ...ROWS[0], sector: "IT" }, ROWS[1]];
    expect(visibleColumns(COLUMNS, some, {}, true).map((c) => c.key)).toEqual(["name", "sector", "filings"]);
    expect(visibleColumns(COLUMNS, [], {}, true).map((c) => c.key)).toEqual(["name", "sector", "filings"]);
    expect(visibleColumns(COLUMNS, ROWS, {}, false).map((c) => c.key)).toEqual(["name", "sector", "filings"]);
    expect(visibleColumns(COLUMNS, ROWS, { filings: false }, true).map((c) => c.key)).toEqual(["name"]);
  });

  it("sorts by a column and announces the order", async () => {
    render(<DataTable caption="Companies" columns={COLUMNS} rows={ROWS} rowKey={(r) => r.id} />);
    await userEvent.click(screen.getByRole("button", { name: "Filings" }));
    expect(names()).toEqual(["Infosys", "Reliance Industries", "Tata Consultancy Services"]);
    expect(screen.getByRole("columnheader", { name: "Filings" })).toHaveAttribute("aria-sort", "ascending");
    await userEvent.click(screen.getByRole("button", { name: "Filings" }));
    expect(screen.getByRole("columnheader", { name: "Filings" })).toHaveAttribute("aria-sort", "descending");
  });

  it("moves between rows with j/k and the arrows, and opens one with Enter", async () => {
    const onOpen = vi.fn();
    render(<DataTable caption="Companies" columns={COLUMNS} rows={ROWS} rowKey={(r) => r.id} onRowOpen={onOpen} />);
    const rows = screen.getAllByRole("row").slice(1);
    // One row in the Tab order.
    expect(rows.map((r) => r.getAttribute("tabindex"))).toEqual(["0", "-1", "-1"]);

    rows[0].focus();
    await userEvent.keyboard("j");
    expect(rows[1]).toHaveFocus();
    await userEvent.keyboard("{ArrowDown}");
    expect(rows[2]).toHaveFocus();
    await userEvent.keyboard("j");
    expect(rows[2]).toHaveFocus();
    await userEvent.keyboard("k");
    expect(rows[1]).toHaveFocus();
    await userEvent.keyboard("{Home}");
    expect(rows[0]).toHaveFocus();
    await userEvent.keyboard("{End}{Enter}");
    expect(onOpen).toHaveBeenCalledWith(ROWS[2]);
  });

  it("opens a row on click, but leaves a click on a control in the row to that control", async () => {
    const onOpen = vi.fn();
    const onAction = vi.fn();
    render(
      <DataTable
        caption="Companies"
        columns={COLUMNS}
        rows={ROWS}
        rowKey={(r) => r.id}
        rowLabel={(r) => r.name}
        onRowOpen={onOpen}
        rowActions={(r) => <button onClick={() => onAction(r.id)}>Research</button>}
      />,
    );
    const actions = screen.getByRole("group", { name: "Actions for Infosys" });
    await userEvent.click(within(actions).getByRole("button", { name: "Research" }));
    expect(onAction).toHaveBeenCalledWith("infy");
    expect(onOpen).not.toHaveBeenCalled();
    await userEvent.click(screen.getByText("Infosys"));
    expect(onOpen).toHaveBeenCalledWith(ROWS[2]);
  });

  it("marks the row whose preview is open", () => {
    render(<DataTable caption="Companies" columns={COLUMNS} rows={ROWS} rowKey={(r) => r.id} selectedKey="ril" />);
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows[1]).toHaveAttribute("aria-selected", "true");
    expect(rows[1]).toHaveAttribute("tabindex", "0");
  });

  it("shows skeleton rows while loading, hidden from assistive tech", () => {
    render(<DataTable caption="Companies" columns={COLUMNS} rows={[]} rowKey={(r) => r.id} loading />);
    expect(screen.getByRole("table")).toHaveAttribute("aria-busy", "true");
    expect(screen.getAllByRole("row")).toHaveLength(1);
  });

  it("shows the empty state in place of an empty table", () => {
    render(<DataTable caption="Companies" columns={COLUMNS} rows={[]} rowKey={(r) => r.id} empty={<p>No companies yet</p>} />);
    expect(screen.getByText("No companies yet")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("shows an error with a retry in place of the table", async () => {
    const onRetry = vi.fn();
    render(
      <DataTable caption="Companies" columns={COLUMNS} rows={[]} rowKey={(r) => r.id} error={new Error("503 from the server")} onRetry={onRetry} />,
    );
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Companies did not load");
    expect(alert).toHaveTextContent("503 from the server");
    await userEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(onRetry).toHaveBeenCalled();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});

describe("Menu", () => {
  it("opens from the keyboard, moves with the arrows and returns focus on Escape", async () => {
    const onRename = vi.fn();
    render(
      <Menu>
        <MenuTrigger>Options</MenuTrigger>
        <MenuContent>
          <MenuItem onSelect={onRename}>Rename</MenuItem>
          <MenuItem tone="danger">Delete</MenuItem>
        </MenuContent>
      </Menu>,
    );
    const trigger = screen.getByRole("button", { name: "Options" });
    trigger.focus();
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("menu")).toBeInTheDocument();
    await userEvent.keyboard("{ArrowDown}{ArrowUp}{Enter}");
    expect(onRename).toHaveBeenCalled();
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();

    await userEvent.keyboard("{Enter}");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });
});

describe("Combobox", () => {
  const options = [
    { value: "tcs", label: "Tata Consultancy Services", hint: "TCS" },
    { value: "ril", label: "Reliance Industries", hint: "RELIANCE" },
  ];

  function Single() {
    const [value, setValue] = useState<string | null>(null);
    return <Combobox label="Company" options={options} value={value} onChange={setValue} placeholder="Any company" />;
  }
  function Multi() {
    const [value, setValue] = useState<string[]>([]);
    return <Combobox label="Scope" multiple options={options} value={value} onChange={setValue} placeholder="All companies" />;
  }

  it("filters by label or hint and picks one value", async () => {
    render(<Single />);
    const trigger = screen.getByRole("combobox", { name: /Company/ });
    expect(trigger).toHaveTextContent("Any company");
    await userEvent.click(trigger);
    await userEvent.keyboard("RELIANCE");
    expect(screen.queryByRole("option", { name: /Tata/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("option", { name: /Reliance Industries/ }));
    expect(trigger).toHaveTextContent("Reliance Industries");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });

  it("keeps the list open while several are chosen", async () => {
    render(<Multi />);
    const trigger = screen.getByRole("combobox", { name: /Scope/ });
    await userEvent.click(trigger);
    await userEvent.click(screen.getByRole("option", { name: /Tata/ }));
    await userEvent.click(screen.getByRole("option", { name: /Reliance/ }));
    expect(trigger).toHaveTextContent("Tata Consultancy Services, Reliance Industries");
    await userEvent.click(screen.getByRole("option", { name: /Tata/ }));
    expect(trigger).toHaveTextContent("Reliance Industries");
  });
});

describe("Search", () => {
  function Field() {
    const [value, setValue] = useState("");
    return <Search label="Search companies" value={value} onChange={setValue} shortcut={["/"]} />;
  }

  it("is labelled, shows its shortcut while empty, and clears by button or Escape", async () => {
    render(<Field />);
    const box = screen.getByRole("searchbox", { name: "Search companies" });
    expect(screen.getByText("/")).toBeInTheDocument();
    await userEvent.type(box, "tata");
    expect(screen.queryByText("/")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(box).toHaveValue("");
    await userEvent.type(box, "infy{Escape}");
    expect(box).toHaveValue("");
  });
});

describe("Tooltip and IconButton", () => {
  it("names an icon-only button, and shows its tooltip on focus", async () => {
    render(
      <Tooltip content="New research" shortcut={["N"]}>
        <IconButton label="New research">+</IconButton>
      </Tooltip>,
    );
    const button = screen.getByRole("button", { name: "New research" });
    await userEvent.tab();
    expect(button).toHaveFocus();
    expect(await screen.findByRole("tooltip")).toHaveTextContent("New research");
  });
});

describe("StatusPill", () => {
  it("always carries the word, whatever the tone", () => {
    render(
      <>
        <StatusPill tone="verified">Verified</StatusPill>
        <StatusPill tone="unverified">Could not verify</StatusPill>
        <ExtractionPill state="in_progress" />
        <ExtractionPill state="not_started" />
      </>,
    );
    for (const word of ["Verified", "Could not verify", "In progress", "Not started"]) {
      expect(screen.getByText(word)).toBeInTheDocument();
    }
  });
});

describe("ErrorState", () => {
  it("is an alert that says what failed and offers a retry", async () => {
    const onRetry = vi.fn();
    render(<ErrorState title="Filings did not load" error={new Error("Timed out")} onRetry={onRetry} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Filings did not load");
    expect(screen.getByRole("alert")).toHaveTextContent("Timed out");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(onRetry).toHaveBeenCalled();
  });
});

describe("CopyButton", () => {
  it("copies its value and confirms", async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
    render(<CopyButton value="L22210MH1995PLC084781" label="Copy CIN" />);
    await user.click(screen.getByRole("button", { name: "Copy CIN" }));
    expect(write).toHaveBeenCalledWith("L22210MH1995PLC084781");
    expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument();
  });
});

describe("Crumbs", () => {
  it("links every crumb but the last, which is the current page", () => {
    render(<Crumbs items={[{ label: "Companies", href: "/companies" }, { label: "TCS", href: "/companies/1" }, { label: "FY2025-26", href: "/x" }]} />);
    const nav = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(nav).getAllByRole("link").map((a) => a.textContent)).toEqual(["Companies", "TCS"]);
    expect(within(nav).getByText("FY2025-26")).toHaveAttribute("aria-current", "page");
  });
});

describe("Sparkline", () => {
  it("breaks the line at a missing year instead of inventing a value", () => {
    expect(sparkPaths([1, 2, null, 3, 4], 100, 20)).toHaveLength(2);
    expect(sparkPaths([null, null], 100, 20)).toEqual([]);
    // A flat series sits on the middle line.
    expect(sparkPaths([5, 5], 100, 20)[0]).toBe("M2.0 10.0 L98.0 10.0");
  });

  it("describes the trend in words", () => {
    render(<Sparkline label="Revenue" points={[{ label: "FY2023-24", value: 10 }, { label: "FY2024-25", value: 12 }]} />);
    expect(screen.getByRole("img")).toHaveAccessibleName("Revenue: up from FY2023-24 to FY2024-25, 2 years");
  });

  it("says so when there are too few years", () => {
    render(<Sparkline label="Revenue" points={[{ label: "FY2024-25", value: 12 }]} />);
    expect(screen.getByText("Not enough years for a trend")).toBeInTheDocument();
  });
});

describe("StatCard", () => {
  it("prints the figure with its unit and its change in words", () => {
    render(
      <StatCard
        label="Revenue from operations"
        period="FY2024-25"
        value="2,55,324"
        unit="₹ Cr"
        change={{ text: "+6.0%", direction: "up", sentiment: "positive", against: "vs FY2023-24" }}
      />,
    );
    const card = screen.getByRole("region", { name: "Revenue from operations" });
    expect(card).toHaveTextContent("2,55,324");
    expect(card).toHaveTextContent("₹ Cr");
    expect(card).toHaveTextContent("Up +6.0%");
    expect(card).toHaveTextContent("vs FY2023-24");
  });

  it("says a figure is missing rather than printing a blank", () => {
    render(<StatCard label="Total borrowings" empty="Not reported in this filing" />);
    expect(screen.getByText("Not reported in this filing")).toBeInTheDocument();
  });
});
