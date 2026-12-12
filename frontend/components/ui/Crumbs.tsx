import { ChevronRight } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

export interface CrumbItem {
  label: ReactNode;
  /** Absent on the last crumb: the page itself is not a link. */
  href?: string;
}

/** A breadcrumb trail: Companies › Tata Consultancy Services › FY2025-26. */
export function Crumbs({ items }: { items: readonly CrumbItem[] }) {
  if (items.length === 0) return null;
  return (
    <nav aria-label="Breadcrumb" className="min-w-0">
      <ol className="flex min-w-0 items-center gap-1 text-sm">
        {items.map((item, i) => {
          const last = i === items.length - 1;
          return (
            <li key={i} className="flex min-w-0 items-center gap-1">
              {i > 0 ? <ChevronRight aria-hidden="true" className="size-3.5 shrink-0 text-fg-subtle" /> : null}
              {item.href && !last ? (
                <Link
                  href={item.href}
                  className="transition-ui focus-ring truncate rounded-sm text-fg-muted hover:text-fg"
                >
                  {item.label}
                </Link>
              ) : (
                <span aria-current={last ? "page" : undefined} className="truncate font-medium text-fg">
                  {item.label}
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
