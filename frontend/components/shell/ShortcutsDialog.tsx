"use client";

import { Fragment } from "react";

import { Dialog } from "@/components/ui/Dialog";
import { Shortcut } from "@/components/ui/Kbd";
import { SHORTCUTS, useModKey } from "@/lib/shortcuts";

/** Every keyboard shortcut in one place; `?` opens it. */
export function ShortcutsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const mod = useModKey();
  const groups = Array.from(new Set(SHORTCUTS.map((s) => s.group)));
  return (
    <Dialog open={open} onClose={onClose} title="Keyboard shortcuts">
      <dl className="grid grid-cols-[1fr_auto] items-center gap-x-6 gap-y-2 text-sm">
        {groups.map((group) => (
          <Fragment key={group}>
            <dt className="col-span-2 mt-2 text-xs font-medium text-fg-subtle first:mt-0">{group}</dt>
            {SHORTCUTS.filter((s) => s.group === group).map((s) => (
              <Fragment key={`${group}-${s.does}`}>
                <dt className="text-fg">{s.does}</dt>
                <dd className="justify-self-end">
                  <Shortcut keys={s.keys.map((k) => (k === "mod" ? mod : k))} />
                </dd>
              </Fragment>
            ))}
          </Fragment>
        ))}
      </dl>
    </Dialog>
  );
}
