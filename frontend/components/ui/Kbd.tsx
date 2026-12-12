import type { ReactNode } from "react";

import { cn } from "./cn";

/** A key, as printed on the keyboard: `<Kbd>⌘</Kbd><Kbd>K</Kbd>`. */
export function Kbd({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <kbd
      className={cn(
        "inline-flex h-5 min-w-5 items-center justify-center rounded-sm border border-line bg-surface-2 px-1",
        "font-sans text-xs font-medium text-fg-muted",
        className,
      )}
    >
      {children}
    </kbd>
  );
}

/** A shortcut of one or more keys, e.g. `keys={["⌘", "K"]}`. */
export function Shortcut({ keys, className }: { keys: readonly string[]; className?: string }) {
  return (
    <span className={cn("inline-flex items-center gap-0.5", className)}>
      {keys.map((k) => (
        <Kbd key={k}>{k}</Kbd>
      ))}
    </span>
  );
}
