"use client";

import { OverlayLayer, type OverlayProps } from "./overlay";

/** A right-hand detail drawer over the content area. Non-modal by default:
 *  the page beside it stays usable (inspect Evidence while reading), so
 *  there is no scrim and Tab is not trapped -- but Escape still closes it and
 *  focus goes in on open and back on close. `modal` turns it into a side
 *  sheet that holds focus like a Dialog. */
export function Drawer({ modal = false, ...props }: OverlayProps & { modal?: boolean }) {
  return <OverlayLayer kind="drawer" modal={modal} {...props} />;
}
