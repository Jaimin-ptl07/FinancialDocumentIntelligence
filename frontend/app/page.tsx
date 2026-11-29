import { redirect } from "next/navigation";

/** Companies are the entry point (S9, #38): an Invitee starts from the
 *  issuer, not a file. The filings ledger lives on at /documents. */
export default function Home() {
  redirect("/companies");
}
