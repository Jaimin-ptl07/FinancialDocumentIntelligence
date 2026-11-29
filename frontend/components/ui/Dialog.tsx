"use client";

import { OverlayLayer, type OverlayProps } from "./overlay";

/** A modal dialog: a scrim behind, focus held inside, Escape or the scrim
 *  closes it, and focus returns to whatever opened it. */
export function Dialog({ size = "md", ...props }: OverlayProps & { size?: "md" | "lg" }) {
  return <OverlayLayer kind="dialog" modal size={size} {...props} />;
}
