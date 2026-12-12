"use client";

import { FileSearch, TriangleAlert } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useId, useState } from "react";

import { Button, Input } from "@/components/ui";
import { login } from "@/lib/auth";
import { safeReturnPath } from "@/lib/returnTo";

/** The Gated demo's front door (ADR-0002). Accounts are made by the admin
 *  CLI, so there is no sign-up or reset link here -- an Invitee who cannot get
 *  in asks the operator. */
function LoginForm() {
  const router = useRouter();
  const next = useSearchParams().get("next");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const titleId = useId();

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setPending(true);
    setError(null);
    try {
      await login(email, password);
      router.replace(safeReturnPath(next));
    } catch (cause) {
      setError((cause as Error).message || "Sign-in failed.");
      setPending(false);
    }
  };

  return (
    <main className="flex min-h-dvh items-center justify-center bg-canvas p-4 text-fg">
      <div className="flex w-full max-w-sm flex-col gap-6">
        <div className="flex items-center gap-3">
          <span aria-hidden="true" className="flex size-9 items-center justify-center rounded-md bg-accent text-accent-fg">
            <FileSearch className="size-5" />
          </span>
          <p className="m-0 text-sm font-semibold leading-tight text-fg">
            Financial Document Intelligence
          </p>
        </div>

        <form onSubmit={submit} aria-labelledby={titleId}
          className="flex flex-col gap-4 rounded-lg border border-line bg-surface-1 p-6 shadow-sm">
          <h1 id={titleId} className="m-0 text-lg font-semibold tracking-tight text-fg">Sign in</h1>

          {error ? (
            <div role="alert" className="flex items-start gap-2 rounded-md border border-negative-line bg-negative-subtle px-3 py-2 text-sm text-fg">
              <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-negative" />
              <span>{error}</span>
            </div>
          ) : null}

          <Input label="Email" type="email" autoComplete="username" required autoFocus
            value={email} onChange={(e) => setEmail(e.target.value)} />
          <Input label="Password" type="password" autoComplete="current-password" required
            value={password} onChange={(e) => setPassword(e.target.value)} />

          <Button type="submit" variant="primary" size="lg" busy={pending} busyLabel="Signing in" className="justify-center">
            Sign in
          </Button>
        </form>

        <p className="m-0 text-balance text-center text-xs text-fg-muted">
          Accounts are created by your administrator. Ask them if you cannot sign in.
        </p>
      </div>
    </main>
  );
}

export default function LoginPage() {
  return (
    // useSearchParams opts the page out of static prerender unless it sits
    // under a Suspense boundary.
    <Suspense>
      <LoginForm />
    </Suspense>
  );
}
