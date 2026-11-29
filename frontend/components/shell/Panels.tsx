"use client";

/** A desktop-first multi-panel layout (S9, #38): every panel side by side at
 *  >= 1280px; below that the panels become tabs rather than overflow. The
 *  tab strip is a real ARIA tablist (arrow keys move between tabs), and
 *  `active` can be driven by the caller -- e.g. opening Evidence switches to
 *  the Evidence panel on a narrow screen. */

import { useId, useRef } from "react";

export interface PanelSpec {
  id: string;
  label: string;
  width?: "narrow" | "wide" | "fill";
  content: React.ReactNode;
}

export function Panels({
  panels,
  active,
  onActivate,
  label,
}: {
  panels: PanelSpec[];
  active: string;
  onActivate: (id: string) => void;
  label: string;
}) {
  const base = useId();
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);

  const onKeyDown = (event: React.KeyboardEvent, index: number) => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const next = (index + step + panels.length) % panels.length;
    onActivate(panels[next].id);
    tabs.current[next]?.focus();
  };

  return (
    <div className="workspace">
      <div role="tablist" aria-label={label} className="workspace-tabs">
        {panels.map((p, i) => (
          <button
            key={p.id}
            ref={(el) => {
              tabs.current[i] = el;
            }}
            type="button"
            role="tab"
            id={`${base}-tab-${p.id}`}
            aria-controls={`${base}-panel-${p.id}`}
            aria-selected={active === p.id}
            tabIndex={active === p.id ? 0 : -1}
            className={active === p.id ? "btn btn-primary" : "btn"}
            onClick={() => onActivate(p.id)}
            onKeyDown={(e) => onKeyDown(e, i)}
          >
            {p.label}
          </button>
        ))}
      </div>
      <div className="workspace-body">
        {panels.map((p) => (
          <div
            key={p.id}
            id={`${base}-panel-${p.id}`}
            role="region"
            aria-label={p.label}
            className="workspace-panel"
            data-active={active === p.id}
            data-width={p.width ?? "fill"}
          >
            {p.content}
          </div>
        ))}
      </div>
    </div>
  );
}
