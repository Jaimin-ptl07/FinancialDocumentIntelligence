"use client";

/** The selected operation's editor: a header that says what runs live, then
 *  tabs -- Prompt, Model, Test, History.
 *
 *  Every tab's panel stays mounted and the unselected ones are hidden, not
 *  unmounted: an editor holding unsaved text keeps it across a tab switch,
 *  and the gate on the Test tab still sees that the edits are unsaved.
 *
 *  "Test" is the draft's evaluation run and its approval: the registry has
 *  no way to try a prompt against sample input, so nothing here pretends to.
 *  Checking that a deployment answers is the "Test call" on the Model tab.
 *  In prod nothing is drafted, so there is no Test tab.
 *
 *  The tab is `?tab=` in the address, beside `?op=`; without it, Prompt. */

import { useQuery } from "@tanstack/react-query";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { type KeyboardEvent, useId, useRef } from "react";

import { listRegistryOperations } from "@/lib/api/v1client";
import { draftTitle, promptNames, registryOperationsKey, useRegistryAccess, useSessionGeneration } from "@/lib/llmRegistry";
import { Button, EmptyState, ErrorState, Skeleton, SkeletonText, StatusPill, buttonClass } from "@/components/ui";
import Link from "next/link";
import { EvalPanels } from "./EvalPanel";
import { HistoryPanels } from "./HistoryPanel";
import { ModelDraft } from "./ModelDraft";
import { GatePill } from "./OperationList";
import { PromptDrafts } from "./PromptDraft";

export type EditorTab = "prompt" | "model" | "test" | "history";
const TAB_IDS: readonly EditorTab[] = ["prompt", "model", "test", "history"];

export const editorHref = (operation: string, tab: EditorTab) =>
  `/prompts?op=${encodeURIComponent(operation)}${tab === "prompt" ? "" : `&tab=${tab}`}`;

export function OperationEditor({ operation }: { operation: string }) {
  const access = useRegistryAccess();
  const generation = useSessionGeneration();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const base = useId();
  const refs = useRef<Partial<Record<EditorTab, HTMLButtonElement | null>>>({});
  const operations = useQuery({
    queryKey: registryOperationsKey(generation),
    queryFn: listRegistryOperations,
    enabled: access.isAdmin,
  });

  if (!access.isAdmin) return null;
  if (operations.isError) {
    return <ErrorState title="This operation did not load" error={operations.error} onRetry={() => void operations.refetch()} />;
  }
  if (operations.isPending) {
    return (
      <div aria-busy="true" className="flex flex-col gap-4 rounded-lg border border-line bg-surface-1 p-4">
        <Skeleton width="35%" height="1.5rem" />
        <SkeletonText lines={5} />
      </div>
    );
  }
  const op = operations.data.find((o) => o.operation === operation);
  if (!op) {
    return (
      <EmptyState title="No such operation"
        description={`The registry has no operation named "${operation}".`}
        action={<Link href="/prompts" className={buttonClass()}>See all operations</Link>} />
    );
  }

  const prod = access.context?.env === "prod";
  const tabs: { id: EditorTab; label: string }[] = [
    { id: "prompt", label: "Prompt" },
    { id: "model", label: "Model" },
    ...(prod ? [] : [{ id: "test" as const, label: op.drafts.length > 0 ? `Test (${op.drafts.length})` : "Test" }]),
    { id: "history", label: "History" },
  ];
  const asked = params.get("tab") as EditorTab | null;
  const tab: EditorTab = asked && TAB_IDS.includes(asked) && tabs.some((t) => t.id === asked) ? asked : "prompt";

  const select = (id: EditorTab) => {
    const next = new URLSearchParams(params.toString());
    if (id === "prompt") next.delete("tab");
    else next.set("tab", id);
    router.replace(`${pathname}?${next.toString()}`, { scroll: false });
  };
  const onKeyDown = (event: KeyboardEvent, index: number) => {
    let to: number | undefined;
    if (event.key === "ArrowRight") to = (index + 1) % tabs.length;
    else if (event.key === "ArrowLeft") to = (index - 1 + tabs.length) % tabs.length;
    else if (event.key === "Home") to = 0;
    else if (event.key === "End") to = tabs.length - 1;
    if (to === undefined) return;
    event.preventDefault();
    select(tabs[to].id);
    refs.current[tabs[to].id]?.focus();
  };

  const names = promptNames(op);
  const panel = (id: EditorTab) => ({
    role: "tabpanel" as const,
    id: `${base}-panel-${id}`,
    "aria-labelledby": `${base}-tab-${id}`,
    hidden: tab !== id,
    className: "pt-4",
  });

  return (
    <section aria-label={`Operation ${operation}`} className="flex min-w-0 flex-col gap-4">
      <header className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="m-0 font-mono text-lg font-medium text-fg">{op.operation}</h2>
          {op.review_only ? <StatusPill title="No eval gates this operation; the admin's review does">Review only</StatusPill> : null}
          {prod ? <StatusPill tone="info" title="Drafting is done on local">Read-only in prod</StatusPill> : null}
        </div>
        <dl className="m-0 flex flex-wrap gap-x-6 gap-y-1 text-sm">
          <div className="flex items-baseline gap-2">
            <dt className="text-fg-muted">Live prompt</dt>
            <dd className="m-0 font-mono text-xs text-fg">
              {op.prompts.length > 0 ? op.prompts.map((p) => `${p.name} v${p.version}`).join(", ") : <span className="font-sans text-sm text-fg-muted">None</span>}
            </dd>
          </div>
          <div className="flex items-baseline gap-2">
            <dt className="text-fg-muted">Live model</dt>
            <dd className="m-0 font-mono text-xs text-fg">
              {op.model ? `${op.model.model} (${op.model.deployment}) v${op.model.version}` : <span className="font-sans text-sm text-fg-muted">None</span>}
            </dd>
          </div>
          {op.drafts.map((d) => (
            <div key={`${d.kind}:${d.name}:${d.version}`} className="flex items-center gap-2">
              <dt className="text-fg-muted">{draftTitle(d)}</dt>
              <dd className="m-0"><GatePill draft={d} /></dd>
            </div>
          ))}
        </dl>
      </header>

      <div>
        <div role="tablist" aria-label={`${operation} editor`} className="ui-tablist">
          {tabs.map((t, i) => (
            <button key={t.id} type="button" role="tab" id={`${base}-tab-${t.id}`}
              ref={(el) => { refs.current[t.id] = el; }}
              aria-selected={t.id === tab} aria-controls={`${base}-panel-${t.id}`}
              tabIndex={t.id === tab ? 0 : -1} className="ui-tab"
              onClick={() => select(t.id)} onKeyDown={(e) => onKeyDown(e, i)}>
              {t.label}
            </button>
          ))}
        </div>

        <div {...panel("prompt")}>
          <PromptDrafts operation={operation} />
        </div>
        <div {...panel("model")}>
          <ModelDraft operation={operation} />
        </div>
        {prod ? null : (
          <div {...panel("test")}>
            <div className="flex flex-col gap-4">
              <p className="m-0 max-w-prose text-sm text-fg-muted">
                A draft is tested by its evaluation run: the saved draft is run over the evaluation set and compared
                with what is live. A draft cannot be tried against one sample input here. To check that a deployment
                answers, use Test call on the Model tab.
              </p>
              <EvalPanels operation={operation}
                emptyAction={names.length > 0
                  ? <Button onClick={() => select("prompt")}>Edit the prompt</Button>
                  : <Button onClick={() => select("model")}>Edit the model</Button>} />
            </div>
          </div>
        )}
        <div {...panel("history")}>
          <HistoryPanels operation={operation} />
        </div>
      </div>
    </section>
  );
}
