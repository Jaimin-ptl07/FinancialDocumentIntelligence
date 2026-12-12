import { Ban, type LucideIcon } from "lucide-react";

import { presentStatus } from "@/lib/claims";
import { type PillTone, StatusPill } from "@/components/ui";

const TONES: Record<string, { tone: PillTone; icon?: LucideIcon }> = {
  tick: { tone: "verified" },
  flag: { tone: "unverified" },
  struck: { tone: "negative", icon: Ban },
};

/** A Claim's verification status: an icon and the word, in the colour that
 *  means it -- never the colour alone. Verified is the check; not verified
 *  and inconclusive are the question mark; contradicted is struck out. */
export function StatusMark({ status }: { status: string }) {
  const s = presentStatus(status);
  const { tone, icon } = TONES[s.mark];
  return (
    <StatusPill tone={tone} icon={icon} title={s.meaning}>
      {s.label}
    </StatusPill>
  );
}
