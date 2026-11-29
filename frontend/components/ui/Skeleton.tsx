/** A placeholder block while data loads. Hidden from assistive tech: the
 *  region it sits in carries `aria-busy`, and a screen reader hears the
 *  content when it arrives, not a pile of grey boxes. */
export function Skeleton({ width = "100%", height = "1em" }: { width?: string; height?: string }) {
  return <span className="ui-skeleton" aria-hidden="true" style={{ width, height }} />;
}

/** A few lines of placeholder text, the last one shorter. */
export function SkeletonText({ lines = 3 }: { lines?: number }) {
  return (
    <span aria-hidden="true" style={{ display: "grid", gap: "var(--sp-2)" }}>
      {Array.from({ length: lines }, (_, i) => (
        <Skeleton key={i} width={i === lines - 1 && lines > 1 ? "60%" : "100%"} />
      ))}
    </span>
  );
}
