import Link from "next/link";

import { buttonClass } from "@/components/ui/Button";

export default function NotFound() {
  return (
    <div className="mx-auto flex max-w-md flex-col items-start gap-3 p-8">
      <h1 className="text-lg font-semibold text-fg">Page not found</h1>
      <p className="text-sm text-fg-muted">
        Nothing lives at this address. It may have been moved, or the link may be mistyped.
      </p>
      <Link href="/companies" className={buttonClass("primary")}>
        Go to Companies
      </Link>
    </div>
  );
}
