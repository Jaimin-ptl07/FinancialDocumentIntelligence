/** The technical text of a failure, for admins. The server has taken out keys
 *  and passwords, and cut what is very long. */
export function TechnicalError({ text, cut }: { text: string | null; cut: boolean }) {
  if (!text) return <p className="m-0 text-sm text-fg-muted">No technical error was recorded.</p>;
  return (
    <div className="flex flex-col gap-1">
      <pre className="m-0 max-h-64 overflow-auto whitespace-pre-wrap break-words font-mono text-xs text-fg">{text}</pre>
      {cut ? <p className="m-0 text-xs text-fg-muted">The rest of it is not shown.</p> : null}
    </div>
  );
}
