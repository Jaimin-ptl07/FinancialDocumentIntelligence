import { notFound } from "next/navigation";

import { Showcase } from "@/components/design-system/Showcase";

export const metadata = { title: "Design system · FDI" };

/** Every token and primitive, in both themes. A working reference for
 *  whoever builds a screen, so it exists in development only: a production
 *  build answers 404. */
export default function DesignSystemPage() {
  if (process.env.NODE_ENV === "production") notFound();
  return <Showcase />;
}
