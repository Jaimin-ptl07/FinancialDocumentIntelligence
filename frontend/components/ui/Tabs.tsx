"use client";

/** An ARIA tablist: arrow keys move between tabs (wrapping), Home/End jump,
 *  and only the selected tab is in the Tab order. Controlled (`value` +
 *  `onChange`) or uncontrolled (`defaultValue`). The selected panel is
 *  rendered by the caller via `renderPanel`, so an unselected panel is not
 *  mounted. */

import type { KeyboardEvent, ReactNode } from "react";
import { useId, useRef, useState } from "react";

export interface TabItem {
  id: string;
  label: ReactNode;
  disabled?: boolean;
}

export function Tabs({
  items,
  value,
  defaultValue,
  onChange,
  label,
  renderPanel,
}: {
  items: TabItem[];
  value?: string;
  defaultValue?: string;
  onChange?: (id: string) => void;
  /** The tablist's accessible name. */
  label: string;
  renderPanel?: (id: string) => ReactNode;
}) {
  const base = useId();
  const [inner, setInner] = useState(defaultValue ?? items[0]?.id);
  const selected = value ?? inner;
  const refs = useRef<(HTMLButtonElement | null)[]>([]);

  const select = (id: string) => {
    if (value === undefined) setInner(id);
    onChange?.(id);
  };

  const enabled = items.map((t, i) => (t.disabled ? -1 : i)).filter((i) => i >= 0);

  const onKeyDown = (event: KeyboardEvent, index: number) => {
    const at = enabled.indexOf(index);
    let next: number | undefined;
    if (event.key === "ArrowRight") next = enabled[(at + 1) % enabled.length];
    else if (event.key === "ArrowLeft") next = enabled[(at - 1 + enabled.length) % enabled.length];
    else if (event.key === "Home") next = enabled[0];
    else if (event.key === "End") next = enabled[enabled.length - 1];
    if (next === undefined) return;
    event.preventDefault();
    select(items[next].id);
    refs.current[next]?.focus();
  };

  return (
    <div>
      <div role="tablist" aria-label={label} className="ui-tablist">
        {items.map((t, i) => {
          const isSelected = t.id === selected;
          return (
            <button
              key={t.id}
              ref={(el) => {
                refs.current[i] = el;
              }}
              type="button"
              role="tab"
              id={`${base}-tab-${t.id}`}
              aria-controls={renderPanel && isSelected ? `${base}-panel-${t.id}` : undefined}
              aria-selected={isSelected}
              tabIndex={isSelected ? 0 : -1}
              disabled={t.disabled}
              className="ui-tab"
              onClick={() => select(t.id)}
              onKeyDown={(e) => onKeyDown(e, i)}
            >
              {t.label}
            </button>
          );
        })}
      </div>
      {renderPanel && selected !== undefined ? (
        <div
          role="tabpanel"
          id={`${base}-panel-${selected}`}
          aria-labelledby={`${base}-tab-${selected}`}
          tabIndex={0}
        >
          {renderPanel(selected)}
        </div>
      ) : null}
    </div>
  );
}
