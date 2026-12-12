"use client";

import { OverlayLayer, type OverlayProps } from "./overlay";

/** A side panel that slides over the right edge: a row's preview, a record's
 *  detail, a diff. Non-modal by default, so the list beside it stays usable
 *  and the reader can move from row to row with the panel open. Escape
 *  closes it; focus goes in on open and back to the opener on close.
 *
 *  `modal` holds focus inside and dims the page, for a sheet that asks for
 *  input (an upload, a form). */
export function Sheet({
  modal = false,
  size = "md",
  ...props
}: OverlayProps & { modal?: boolean; size?: "md" | "lg" }) {
  return <OverlayLayer kind="drawer" modal={modal} size={size} {...props} />;
}
