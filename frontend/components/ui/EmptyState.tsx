import type { ReactNode } from "react";

/** What a screen says when it has nothing to show yet: what this place is
 *  for, and the one thing to do next. */
export function EmptyState({
  title,
  description,
  action,
  eyebrow,
}: {
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  eyebrow?: ReactNode;
}) {
  return (
    <div className="ui-empty">
      {eyebrow ? <div className="eyebrow">{eyebrow}</div> : null}
      <p className="display" style={{ fontSize: "var(--text-md)" }}>
        {title}
      </p>
      {description ? (
        <p style={{ fontSize: "var(--text-sm)", color: "var(--ink-soft)", maxWidth: "56ch" }}>{description}</p>
      ) : null}
      {action ? <div style={{ marginTop: "var(--sp-2)" }}>{action}</div> : null}
    </div>
  );
}
