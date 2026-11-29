"use client";

/** Which Companies a Conversation is about (UX3, #84): none (every Report
 *  FDI holds) or one or more. A button names the scope; it opens a small
 *  search-and-tick list. Controlled: the parent decides what a change does
 *  (remember it for a new Conversation, or PATCH an existing one). */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";

import { listCompanies } from "@/lib/api/v1client";

export interface ScopeCompany {
  company_id: string;
  name: string;
}

export const MAX_SCOPE = 10;

export function scopeLabel(scope: readonly ScopeCompany[]): string {
  if (scope.length === 0) return "All companies";
  if (scope.length === 1) return scope[0].name;
  if (scope.length === 2) return `${scope[0].name} + ${scope[1].name}`;
  return `${scope[0].name} + ${scope.length - 1} more`;
}

export function ScopePicker({
  value,
  onChange,
  disabled,
}: {
  value: readonly ScopeCompany[];
  onChange: (next: ScopeCompany[]) => void;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const base = useId();
  const root = useRef<HTMLDivElement>(null);
  const companies = useQuery({
    queryKey: ["companies", "scope", query.trim()],
    queryFn: () => listCompanies(query),
    enabled: open,
  });

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (root.current && !root.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  const chosen = new Set(value.map((c) => c.company_id));
  const toggle = (c: ScopeCompany) =>
    onChange(
      chosen.has(c.company_id)
        ? value.filter((x) => x.company_id !== c.company_id)
        : value.length >= MAX_SCOPE
          ? [...value]
          : [...value, c],
    );

  return (
    <div ref={root} className="chat-scope">
      <button
        type="button"
        className="btn btn-sm btn-ghost"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={`${base}-scope`}
        disabled={disabled}
        onClick={() => setOpen((o) => !o)}
      >
        <span aria-hidden="true">◎</span>
        <span className="sr-only">Scope: </span>
        {scopeLabel(value)}
      </button>
      {open ? (
        <div
          id={`${base}-scope`}
          role="dialog"
          aria-label="Choose the companies to research"
          className="chat-scope-pop"
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.stopPropagation();
              setOpen(false);
            }
          }}
        >
          <label className="sr-only" htmlFor={`${base}-q`}>
            Find a company
          </label>
          <input
            id={`${base}-q`}
            className="input"
            placeholder="Find a company"
            value={query}
            autoFocus
            onChange={(e) => setQuery(e.target.value)}
          />
          {value.length > 0 ? (
            <ul aria-label="In scope" className="chat-scope-chosen">
              {value.map((c) => (
                <li key={c.company_id}>
                  <button
                    type="button"
                    className="btn btn-sm"
                    aria-label={`Remove ${c.name}`}
                    onClick={() => toggle(c)}
                  >
                    {c.name} <span aria-hidden="true">×</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
          <ul aria-label="Companies" className="chat-scope-list">
            {(companies.data?.companies ?? []).map((c) => {
              const item = { company_id: c.id, name: c.name };
              const checked = chosen.has(c.id);
              return (
                <li key={c.id}>
                  <label>
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={!checked && value.length >= MAX_SCOPE}
                      onChange={() => toggle(item)}
                    />
                    <span>{c.name}</span>
                  </label>
                </li>
              );
            })}
            {companies.isSuccess && (companies.data?.companies ?? []).length === 0 ? (
              <li className="chat-muted">No company matches.</li>
            ) : null}
            {companies.isError ? <li role="alert">{(companies.error as Error).message}</li> : null}
          </ul>
          <div className="chat-scope-foot">
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => onChange([])} disabled={!value.length}>
              All companies
            </button>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => setOpen(false)}>
              Done
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
