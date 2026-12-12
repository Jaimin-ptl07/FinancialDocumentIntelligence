"use client";

/** The design-system reference (`/design-system`, development only): every
 *  token and primitive, drawn in the light and the dark theme side by side.
 *
 *  Each theme pane is a `data-theme-scope`, which re-declares the tokens for
 *  its subtree. Layers that portal to <body> (menus, tooltips, dialogs,
 *  sheets, toasts) follow the PAGE theme, so the header's theme switch is how
 *  to see those in the other theme. All company figures here are samples. */

import { Building2, FileUp, MessageSquareText, MoreHorizontal, Plus, Search as SearchIcon } from "lucide-react";
import { type ReactNode, useState } from "react";

import { Button, IconButton } from "@/components/ui/Button";
import { cn } from "@/components/ui/cn";
import { Combobox } from "@/components/ui/Combobox";
import { CopyButton, Identifier } from "@/components/ui/CopyButton";
import { Crumbs } from "@/components/ui/Crumbs";
import { type DataColumn, DataTable } from "@/components/ui/DataTable";
import { Dialog } from "@/components/ui/Dialog";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState, PageTitle } from "@/components/ui/Feedback";
import { Input } from "@/components/ui/Input";
import { Kbd, Shortcut } from "@/components/ui/Kbd";
import { Menu, MenuContent, MenuItem, MenuLabel, MenuSeparator, MenuTrigger } from "@/components/ui/Menu";
import { Search } from "@/components/ui/Search";
import { Select } from "@/components/ui/Select";
import { Sheet } from "@/components/ui/Sheet";
import { Skeleton, SkeletonText } from "@/components/ui/Skeleton";
import { Sparkline } from "@/components/ui/Sparkline";
import { StatCard } from "@/components/ui/StatCard";
import { ExtractionPill, type ExtractionState, StatusPill } from "@/components/ui/StatusPill";
import { Tabs } from "@/components/ui/Tabs";
import { useToast } from "@/components/ui/Toast";
import { Tooltip } from "@/components/ui/Tooltip";
import { formatChange, formatFiscalYear, formatMoney, formatRelative, moneyParts, type MoneyScale, type NegativeStyle } from "@/lib/format";
import { useNumberPreferences } from "@/lib/preferences";
import { useTheme } from "@/lib/theme";

type Pane = "both" | "light" | "dark";

export function Showcase() {
  const [pane, setPane] = useState<Pane>("both");
  const [theme, setTheme] = useTheme();
  return (
    <div className="min-h-screen bg-canvas text-fg">
      <header className="sticky top-0 z-20 flex flex-wrap items-center justify-between gap-4 border-b border-line bg-surface-1 px-6 py-3">
        <div>
          <h1 className="text-md font-semibold tracking-tight">FDI design system</h1>
          <p className="text-xs text-fg-muted">Quiet precision. Tokens and primitives, in both themes. Development only.</p>
        </div>
        <div className="flex items-center gap-4">
          <Segmented
            label="Show"
            value={pane}
            onChange={setPane}
            options={[
              { value: "both", label: "Both" },
              { value: "light", label: "Light" },
              { value: "dark", label: "Dark" },
            ]}
          />
          <Segmented
            label="Page theme (menus, dialogs, tooltips)"
            value={theme ?? "light"}
            onChange={(t) => setTheme(t)}
            options={[
              { value: "light", label: "Light" },
              { value: "dark", label: "Dark" },
            ]}
          />
        </div>
      </header>
      <div className={cn("grid", pane === "both" ? "grid-cols-1 2xl:grid-cols-2" : "grid-cols-1")}>
        {(["light", "dark"] as const)
          .filter((t) => pane === "both" || pane === t)
          .map((t) => (
            <section
              key={t}
              data-theme-scope={t}
              aria-label={`${t} theme`}
              className="min-w-0 border-line bg-canvas p-6 text-fg 2xl:border-r"
            >
              <p className="mb-6 text-xs font-medium text-fg-muted">{t === "light" ? "Light" : "Dark"}</p>
              <Specimens />
            </section>
          ))}
      </div>
    </div>
  );
}

function Segmented<T extends string>({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: T;
  onChange: (value: T) => void;
  options: { value: T; label: string }[];
}) {
  return (
    <div role="group" aria-label={label} className="flex items-center gap-2">
      <span className="text-xs text-fg-muted">{label}</span>
      <div className="flex rounded-md border border-line bg-surface-2 p-0.5">
        {options.map((o) => (
          <button
            key={o.value}
            type="button"
            aria-pressed={value === o.value}
            onClick={() => onChange(o.value)}
            className={cn(
              "transition-ui focus-ring rounded-sm px-2 py-0.5 text-xs font-medium",
              value === o.value ? "bg-surface-1 text-fg shadow-sm" : "text-fg-muted hover:text-fg",
            )}
          >
            {o.label}
          </button>
        ))}
      </div>
    </div>
  );
}

function Block({ title, note, children }: { title: string; note?: string; children: ReactNode }) {
  return (
    <section className="mb-10">
      <h2 className="text-md font-semibold tracking-tight">{title}</h2>
      {note ? <p className="mt-1 max-w-prose text-sm text-fg-muted">{note}</p> : null}
      <div className="mt-4">{children}</div>
    </section>
  );
}

function Row({ label, children }: { label?: string; children: ReactNode }) {
  return (
    <div className="mb-4">
      {label ? <p className="mb-2 text-xs font-medium text-fg-muted">{label}</p> : null}
      <div className="flex flex-wrap items-center gap-3">{children}</div>
    </div>
  );
}

// ------------------------------------------------------------------ tokens

const SWATCHES: { group: string; tokens: { name: string; className: string; text?: string }[] }[] = [
  {
    group: "Surfaces",
    tokens: [
      { name: "--bg", className: "bg-canvas" },
      { name: "--surface-1", className: "bg-surface-1" },
      { name: "--surface-2", className: "bg-surface-2" },
      { name: "--surface-3", className: "bg-surface-3" },
    ],
  },
  {
    group: "Borders and text",
    tokens: [
      { name: "--border-subtle", className: "bg-line" },
      { name: "--border-strong", className: "bg-line-strong" },
      { name: "--text-primary", className: "bg-fg" },
      { name: "--text-secondary", className: "bg-fg-muted" },
      { name: "--text-tertiary", className: "bg-fg-subtle" },
    ],
  },
  {
    group: "Accent: interaction only",
    tokens: [
      { name: "--accent", className: "bg-accent" },
      { name: "--accent-hover", className: "bg-accent-hover" },
      { name: "--accent-subtle", className: "bg-accent-subtle" },
    ],
  },
  {
    group: "Meaning",
    tokens: [
      { name: "--positive", className: "bg-positive" },
      { name: "--negative", className: "bg-negative" },
      { name: "--warning", className: "bg-warning" },
      { name: "--verified", className: "bg-verified" },
      { name: "--unverified", className: "bg-unverified" },
      { name: "--positive-subtle", className: "bg-positive-subtle" },
      { name: "--negative-subtle", className: "bg-negative-subtle" },
      { name: "--warning-subtle", className: "bg-warning-subtle" },
      { name: "--verified-subtle", className: "bg-verified-subtle" },
      { name: "--unverified-subtle", className: "bg-unverified-subtle" },
    ],
  },
];

const TYPE: { name: string; className: string; use: string }[] = [
  { name: "2xl · 32", className: "text-2xl font-semibold tracking-tight", use: "Headline figures" },
  { name: "xl · 24", className: "text-xl font-semibold tracking-tight", use: "Page titles" },
  { name: "lg · 20", className: "text-lg font-semibold", use: "Card and panel titles" },
  { name: "md · 16", className: "text-md font-semibold", use: "Section headings" },
  { name: "base · 14", className: "text-base", use: "Body" },
  { name: "sm · 13", className: "text-sm", use: "Table data, controls" },
  { name: "xs · 12", className: "text-xs", use: "Captions, pills, table headers" },
];

const SPACE = ["size-1", "size-2", "size-3", "size-4", "size-5", "size-6", "size-8", "size-10", "size-12", "size-16"];

// ------------------------------------------------------------- sample data

interface SampleCompany {
  id: string;
  name: string;
  ticker: string;
  cin: string;
  sector: string | null;
  filings: number;
  latest: string;
  state: ExtractionState;
  activity: string;
}

// A fixed "now", so the server and the browser print the same relative times.
const NOW = new Date("2026-12-12T12:00:00+05:30");
const ago = (hours: number) => new Date(NOW.getTime() - hours * 3600_000).toISOString();

const COMPANIES: SampleCompany[] = [
  { id: "tcs", name: "Tata Consultancy Services", ticker: "NSE: TCS", cin: "L22210MH1995PLC084781", sector: null, filings: 3, latest: "2025-26", state: "extracted", activity: ago(3) },
  { id: "ril", name: "Reliance Industries", ticker: "NSE: RELIANCE", cin: "L17110MH1973PLC019786", sector: null, filings: 2, latest: "2025-26", state: "in_progress", activity: ago(26) },
  { id: "infy", name: "Infosys", ticker: "NSE: INFY", cin: "L85110KA1981PLC013115", sector: null, filings: 1, latest: "2024-25", state: "failed", activity: ago(24 * 9) },
  { id: "hdfc", name: "HDFC Bank", ticker: "NSE: HDFCBANK", cin: "L65920MH1994PLC080618", sector: null, filings: 0, latest: "", state: "not_started", activity: ago(24 * 70) },
];

const COLUMNS: DataColumn<SampleCompany>[] = [
  {
    key: "name",
    header: "Company",
    pinned: true,
    sortValue: (c) => c.name,
    cell: (c) => (
      <div className="min-w-0">
        <p className="truncate font-medium text-fg">{c.name}</p>
        <p className="font-mono text-xs text-fg-muted">{c.ticker}</p>
      </div>
    ),
  },
  { key: "cin", header: "CIN", cell: (c) => <Identifier value={c.cin} label="CIN" /> },
  { key: "sector", header: "Sector", isEmpty: (c) => !c.sector, cell: (c) => c.sector ?? "—" },
  { key: "filings", header: "Filings", numeric: true, sortValue: (c) => c.filings, cell: (c) => c.filings },
  { key: "latest", header: "Latest FY", sortValue: (c) => c.latest, cell: (c) => <span className="tabular">{formatFiscalYear(c.latest)}</span> },
  { key: "state", header: "Extraction", cell: (c) => <ExtractionPill state={c.state} /> },
  {
    key: "activity",
    header: "Last activity",
    sortValue: (c) => new Date(c.activity),
    cell: (c) => <time dateTime={c.activity} className="text-fg-muted">{formatRelative(c.activity, NOW)}</time>,
  },
];

const REVENUE = [
  { label: "FY2021-22", value: 191754 },
  { label: "FY2022-23", value: 225458 },
  { label: "FY2023-24", value: 240893 },
  { label: "FY2024-25", value: 255324 },
];

// ---------------------------------------------------------------- specimens

function Specimens() {
  const { toast } = useToast();
  const [prefs, setPrefs] = useNumberPreferences();
  const [query, setQuery] = useState("");
  const [sector, setSector] = useState("");
  const [company, setCompany] = useState<string | null>("tcs");
  const [scope, setScope] = useState<string[]>(["tcs", "infy"]);
  const [dialog, setDialog] = useState(false);
  const [sheet, setSheet] = useState(false);
  const [selected, setSelected] = useState<string | null>("ril");
  const money = { scale: prefs.scale, negatives: prefs.negatives };
  const revenue = moneyParts(255324e7, money);
  const options = COMPANIES.map((c) => ({ value: c.id, label: c.name, hint: c.ticker.replace("NSE: ", "") }));

  return (
    <>
      <Block title="Colour" note="Neutral surfaces, one accent for interaction, and five hues that each carry one meaning. No pure black or white.">
        {SWATCHES.map((g) => (
          <Row key={g.group} label={g.group}>
            {g.tokens.map((t) => (
              <div key={t.name} className="w-32">
                <div className={cn("h-10 rounded-md border border-line", t.className)} />
                <p className="mt-1 font-mono text-xs text-fg-muted">{t.name}</p>
              </div>
            ))}
          </Row>
        ))}
        <Row label="Text on surfaces">
          {(["bg-canvas", "bg-surface-1", "bg-surface-2", "bg-surface-3"] as const).map((bg) => (
            <div key={bg} className={cn("w-44 rounded-md border border-line p-3", bg)}>
              <p className="text-sm text-fg">Primary text</p>
              <p className="text-sm text-fg-muted">Secondary text</p>
              <p className="text-sm text-fg-subtle">Tertiary text</p>
              <p className="text-sm text-accent">Link text</p>
            </div>
          ))}
        </Row>
      </Block>

      <Block title="Type" note="Inter for everything; tabular numerals on every figure. IBM Plex Mono only for identifiers and code. Labels are sentence case.">
        <div className="flex flex-col gap-3">
          {TYPE.map((t) => (
            <div key={t.name} className="flex items-baseline gap-4">
              <span className="w-20 shrink-0 font-mono text-xs text-fg-muted">{t.name}</span>
              <span className={cn("min-w-0 truncate", t.className)}>Revenue from operations</span>
              <span className="shrink-0 text-xs text-fg-subtle">{t.use}</span>
            </div>
          ))}
          <div className="flex items-baseline gap-4">
            <span className="w-20 shrink-0 font-mono text-xs text-fg-muted">figures</span>
            <span className="tabular text-base">₹2,55,324 Cr · ₹1,11,111 Cr · 24.6%</span>
            <span className="text-xs text-fg-subtle">tabular-nums</span>
          </div>
          <div className="flex items-baseline gap-4">
            <span className="w-20 shrink-0 font-mono text-xs text-fg-muted">mono</span>
            <span className="font-mono text-sm">L22210MH1995PLC084781 · INE467B01029</span>
            <span className="text-xs text-fg-subtle">CIN, ISIN, exchange codes</span>
          </div>
        </div>
      </Block>

      <Block title="Space, radius, elevation" note="A 4px grid. Three radii: controls 4–6, cards 10. Borders separate; shadow is only under floating surfaces.">
        <Row label="Space: 4, 8, 12, 16, 20, 24, 32, 40, 48, 64">
          {SPACE.map((s) => (
            <div key={s} className={cn("rounded-sm bg-accent-subtle", s)} />
          ))}
        </Row>
        <Row label="Radius">
          <div className="flex size-16 items-center justify-center rounded-sm border border-line-strong bg-surface-1 text-xs text-fg-muted">4</div>
          <div className="flex size-16 items-center justify-center rounded-md border border-line-strong bg-surface-1 text-xs text-fg-muted">6</div>
          <div className="flex size-16 items-center justify-center rounded-lg border border-line-strong bg-surface-1 text-xs text-fg-muted">10</div>
        </Row>
        <Row label="Elevation">
          <div className="flex h-16 w-32 items-center justify-center rounded-lg border border-line bg-surface-1 text-xs text-fg-muted">Card: border</div>
          <div className="flex h-16 w-32 items-center justify-center rounded-md border border-line bg-surface-3 text-xs text-fg-muted shadow-pop">Menu, toast</div>
          <div className="flex h-16 w-32 items-center justify-center rounded-lg border border-line bg-surface-3 text-xs text-fg-muted shadow-overlay">Dialog, sheet</div>
        </Row>
      </Block>

      <Block title="Button" note="One primary button per view. Icon-only buttons must carry a label.">
        <Row label="Variants">
          <Button variant="primary">Add company</Button>
          <Button>Upload report</Button>
          <Button variant="ghost">Cancel</Button>
          <Button variant="danger">Delete</Button>
        </Row>
        <Row label="Sizes">
          <Button size="sm">Small</Button>
          <Button>Medium</Button>
          <Button size="lg">Large</Button>
          <Button variant="primary" size="lg">
            <Plus aria-hidden="true" className="size-4" />
            Add company
          </Button>
        </Row>
        <Row label="States">
          <Button disabled>Disabled</Button>
          <Button variant="primary" busy busyLabel="Uploading">
            Upload
          </Button>
          <IconButton label="More actions">
            <MoreHorizontal aria-hidden="true" className="size-4" />
          </IconButton>
          <IconButton label="Search" size="sm">
            <SearchIcon aria-hidden="true" className="size-3.5" />
          </IconButton>
        </Row>
      </Block>

      <Block title="Fields">
        <div className="grid max-w-3xl grid-cols-1 gap-4 md:grid-cols-2">
          <Input label="Company name" placeholder="Tata Consultancy Services Limited" />
          <Input label="CIN" defaultValue="L22210MH1995" error="A CIN has 21 characters." />
          <div>
            <p className="eyebrow field-label">Search</p>
            <Search label="Search companies" value={query} onChange={setQuery} placeholder="Name, alias, NSE/BSE, ISIN or CIN" shortcut={["/"]} />
          </div>
          <Select
            label="Sector"
            value={sector}
            onChange={(e) => setSector(e.target.value)}
            options={[
              { value: "", label: "Any sector" },
              { value: "it", label: "Information technology" },
              { value: "energy", label: "Energy" },
              { value: "bank", label: "Banking" },
            ]}
          />
          <Combobox label="Company" showLabel options={options} value={company} onChange={setCompany} searchPlaceholder="Find a company" />
          <Combobox
            label="Research scope"
            showLabel
            multiple
            options={options}
            value={scope}
            onChange={setScope}
            placeholder="All companies"
            searchPlaceholder="Find a company"
          />
        </div>
      </Block>

      <Block title="Tabs">
        <Tabs
          label="Company sections"
          items={[
            { id: "overview", label: "Overview" },
            { id: "reports", label: "Reports" },
            { id: "financials", label: "Financials" },
            { id: "research", label: "Research" },
            { id: "activity", label: "Activity" },
          ]}
          renderPanel={(id) => <p className="pt-3 text-sm text-fg-muted">The {id} panel.</p>}
        />
      </Block>

      <Block title="Status" note="Colour is never the only signal: every pill has an icon and a word.">
        <Row label="Extraction status">
          <ExtractionPill state="extracted" />
          <ExtractionPill state="in_progress" />
          <ExtractionPill state="failed" />
          <ExtractionPill state="not_started" />
        </Row>
        <Row label="Verification">
          <StatusPill tone="verified">Verified</StatusPill>
          <StatusPill tone="unverified">Could not verify</StatusPill>
          <StatusPill tone="negative">Contradicted</StatusPill>
        </Row>
        <Row label="Other tones">
          <StatusPill>Draft</StatusPill>
          <StatusPill tone="info">Consolidated</StatusPill>
          <StatusPill tone="warning">Awaiting approval</StatusPill>
          <StatusPill tone="positive">Published</StatusPill>
        </Row>
      </Block>

      <Block title="Tooltip, keys, menu" note="Tooltips teach the shortcut. Menus move with the arrow keys and close on Escape.">
        <Row>
          <Tooltip content="New research" shortcut={["N"]}>
            <Button>
              <MessageSquareText aria-hidden="true" className="size-3.5" />
              New research
            </Button>
          </Tooltip>
          <span className="flex items-center gap-2 text-sm text-fg-muted">
            Open the palette <Shortcut keys={["⌘", "K"]} />
          </span>
          <span className="flex items-center gap-2 text-sm text-fg-muted">
            Move rows <Kbd>J</Kbd> <Kbd>K</Kbd>
          </span>
          <Menu>
            <MenuTrigger asChild>
              <Button>Row menu</Button>
            </MenuTrigger>
            <MenuContent>
              <MenuLabel>Tata Consultancy Services</MenuLabel>
              <MenuItem icon={<Building2 className="size-4" />} shortcut={["↵"]}>
                Open
              </MenuItem>
              <MenuItem icon={<MessageSquareText className="size-4" />}>Research this company</MenuItem>
              <MenuItem icon={<FileUp className="size-4" />}>Upload filing</MenuItem>
              <MenuSeparator />
              <MenuItem tone="danger">Remove from workspace</MenuItem>
            </MenuContent>
          </Menu>
        </Row>
      </Block>

      <Block title="Dialog, sheet, toast">
        <Row>
          <Button onClick={() => setDialog(true)}>Open dialog</Button>
          <Button onClick={() => setSheet(true)}>Open sheet</Button>
          <Button onClick={() => toast({ title: "Company added", description: "Tata Consultancy Services is ready for its first filing.", state: "verified" })}>
            Show toast
          </Button>
          <Button onClick={() => toast({ title: "Upload failed", description: "The file is not a PDF.", state: "failed" })}>Show error toast</Button>
        </Row>
        <Dialog
          open={dialog}
          onClose={() => setDialog(false)}
          title="Delete this conversation?"
          description="Its messages are deleted. Its runs stay in the Audit log."
          footer={
            <>
              <Button onClick={() => setDialog(false)}>Keep it</Button>
              <Button variant="danger" onClick={() => setDialog(false)}>
                Delete
              </Button>
            </>
          }
        />
        <Sheet open={sheet} onClose={() => setSheet(false)} title="Tata Consultancy Services" description="NSE: TCS · 3 filings">
          <div className="flex flex-col items-start gap-4">
            <Identifier value="L22210MH1995PLC084781" label="CIN" />
            <div className="w-full">
              <SkeletonText lines={4} />
            </div>
            <Button variant="primary">Open company</Button>
          </div>
        </Sheet>
      </Block>

      <Block title="Loading, empty, error" note="Every list has all three. An empty state offers one action; an error offers a retry.">
        <div className="grid max-w-3xl grid-cols-1 gap-4 md:grid-cols-2">
          <div className="rounded-lg border border-line bg-surface-1 p-4">
            <Skeleton width="40%" height="1.25rem" />
            <div className="mt-3">
              <SkeletonText lines={3} />
            </div>
          </div>
          <EmptyState
            title="No companies yet"
            description="Add a company to start uploading its annual reports."
            action={<Button variant="primary">Add company</Button>}
          />
          <ErrorState title="Companies did not load" error="The server took too long to answer." onRetry={() => undefined} />
          <ErrorState compact title="Filings did not load" onRetry={() => undefined} />
        </div>
      </Block>

      <Block
        title="Data table"
        note="Sortable, sticky header, column visibility, row actions on hover. Sector is empty on every row, so it starts hidden. Focus a row, then J/K to move and Enter to open."
      >
        <DataTable
          caption="Companies"
          tableId="design-system"
          columns={COLUMNS}
          rows={COMPANIES}
          rowKey={(c) => c.id}
          rowLabel={(c) => c.name}
          selectedKey={selected}
          onRowOpen={(c) => setSelected(c.id)}
          initialSort={{ key: "name", direction: "ascending" }}
          toolbar={<Search className="w-72" label="Search sample companies" value={query} onChange={setQuery} placeholder="Search" />}
          rowActions={(c) => (
            <>
              <Tooltip content="Research this company">
                <IconButton label={`Research ${c.name}`} size="sm">
                  <MessageSquareText aria-hidden="true" className="size-3.5" />
                </IconButton>
              </Tooltip>
              <Tooltip content="Upload filing">
                <IconButton label={`Upload a filing for ${c.name}`} size="sm">
                  <FileUp aria-hidden="true" className="size-3.5" />
                </IconButton>
              </Tooltip>
            </>
          )}
        />
        <div className="mt-4">
          <DataTable caption="Loading sample" columns={COLUMNS} rows={[]} rowKey={(c) => c.id} loading />
        </div>
      </Block>

      <Block title="Stat card and sparkline" note="A headline figure with its unit, its change and its trend. Sample figures.">
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
          <StatCard
            label="Revenue from operations"
            period="FY2024-25"
            value={revenue?.figure}
            unit={revenue?.unit}
            change={{ text: formatChange(255324, 240893) ?? "", direction: "up", sentiment: "positive", against: "vs FY2023-24" }}
            trend={{ points: REVENUE, label: "Revenue" }}
          />
          <StatCard
            label="Profit after tax"
            period="FY2024-25"
            value={moneyParts(-1204e7, money)?.figure}
            unit="₹ Cr"
            change={{ text: "−112.4%", direction: "down", sentiment: "negative", against: "vs FY2023-24" }}
            trend={{ points: [{ label: "FY2022-23", value: 9200 }, { label: "FY2023-24", value: 9700 }, { label: "FY2024-25", value: -1204 }], label: "Profit after tax" }}
          />
          <StatCard label="EBITDA margin" period="FY2024-25" loading />
          <StatCard label="Total borrowings" period="FY2024-25" empty="Not reported in this filing" />
        </div>
        <Row label="Sparkline alone, with a gap year">
          <Sparkline label="Revenue" points={[{ label: "FY2020-21", value: 10 }, { label: "FY2021-22", value: 14 }, { label: "FY2022-23", value: null }, { label: "FY2023-24", value: 13 }, { label: "FY2024-25", value: 19 }]} tone="accent" />
        </Row>
      </Block>

      <Block title="Breadcrumbs and page title">
        <div className="flex flex-col gap-4">
          <Crumbs items={[{ label: "Companies", href: "/companies" }, { label: "Tata Consultancy Services", href: "/companies" }, { label: "FY2025-26" }]} />
          <PageTitle
            title="Companies"
            description="Every issuer you hold filings for, with its latest year and extraction status."
            actions={<Button variant="primary">Add company</Button>}
          />
        </div>
      </Block>

      <Block title="Number formatting" note="Indian grouping and ₹ by default. The scale and the negative style are the reader's choice; the unit is always printed.">
        <Row>
          <Segmented<MoneyScale>
            label="Scale"
            value={prefs.scale}
            onChange={(scale) => setPrefs({ scale })}
            options={[
              { value: "crore", label: "Crore" },
              { value: "lakh", label: "Lakh" },
              { value: "million", label: "Million" },
            ]}
          />
          <Segmented<NegativeStyle>
            label="Negatives"
            value={prefs.negatives}
            onChange={(negatives) => setPrefs({ negatives })}
            options={[
              { value: "parentheses", label: "(1,204)" },
              { value: "minus", label: "−1,204" },
            ]}
          />
        </Row>
        <table className="mt-2 w-full max-w-xl text-sm">
          <caption className="sr-only">Formatting samples</caption>
          <thead>
            <tr className="text-left text-xs text-fg-muted">
              <th scope="col" className="py-1 font-medium">Amount in rupees</th>
              <th scope="col" className="py-1 text-right font-medium">Shown as</th>
            </tr>
          </thead>
          <tbody>
            {[2553240000000, 48500000, -12040000000, 0].map((n) => {
              const parts = moneyParts(n, money);
              return (
                <tr key={n} className="border-t border-line">
                  <td className="tabular py-1.5 text-fg-muted">{n.toLocaleString("en-IN")}</td>
                  <td className={cn("tabular py-1.5 text-right", parts?.negative && prefs.negatives === "minus" && "text-negative")}>
                    {formatMoney(n, money)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        <Row label="Fiscal years, however they arrive">
          {["2025-26", "FY 2025-2026", "FY26", "FY2026"].map((fy) => (
            <span key={fy} className="text-sm text-fg-muted">
              <span className="font-mono text-xs">{fy}</span> → <span className="tabular text-fg">{formatFiscalYear(fy)}</span>
            </span>
          ))}
        </Row>
        <Row label="Copy">
          <span className="flex items-center gap-1 text-sm">
            INE467B01029 <CopyButton value="INE467B01029" label="Copy ISIN" />
          </span>
        </Row>
      </Block>
    </>
  );
}
