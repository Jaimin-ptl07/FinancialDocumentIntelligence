"use client";

/** The page's one live region for Reports (mounted in app/providers.tsx). A
 *  Report may be shown twice, in the upload drawer and in the row behind it;
 *  its changed status is still said once. */

import { useSyncExternalStore } from "react";

/** Long enough to be read out; an old status must not be found here later. */
const KEPT_MS = 10_000;

type Said = { docId: string; text: string };
let said: readonly Said[] = [];
const listeners = new Set<() => void>();

function set(next: readonly Said[]) {
  said = next;
  listeners.forEach((changed) => changed());
}

const NOTHING: readonly Said[] = [];
const subscribe = (changed: () => void) => {
  listeners.add(changed);
  return () => void listeners.delete(changed);
};

export function announce(docId: string, text: string) {
  if (said.some((s) => s.docId === docId && s.text === text)) return;
  const entry = { docId, text };
  set([...said.filter((s) => s.docId !== docId), entry]);
  setTimeout(() => set(said.filter((s) => s !== entry)), KEPT_MS);
}

export function Announcements() {
  const shown = useSyncExternalStore(subscribe, () => said, () => NOTHING);
  return (
    <div role="status" aria-atomic="false" className="sr-only">
      {shown.map(({ docId, text }) => (
        <p key={docId}>{text}</p>
      ))}
    </div>
  );
}
