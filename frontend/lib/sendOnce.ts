/** What starts work, and may cost money, is sent with an `Idempotency-Key`:
 *  the server answers the same key again with its first answer, and starts
 *  nothing twice.
 *
 *      const sendOnce = useSendOnce();
 *      useMutation({ mutationFn: () => sendOnce(body, (key) => start(body, key)) })
 *
 *  One press of a button is one key. The same content gets the same key
 *  again until it was answered: a double click, or a press after a timeout,
 *  is the same action. Once it was refused or answered, the next press is
 *  another action. So is other content, such as a cost that is accepted anew.
 *
 *  So `content` is all that decides what is done, also what the request does
 *  not say: the version a run will use, the attempt a Retry follows. What a
 *  screen cannot know is why a key is kept for some minutes only after its
 *  request failed: a press long after that means to start again. */

import { useCallback, useState } from "react";

import { ApiError } from "./auth";

export const UNANSWERED_FOR_MS = 5 * 60_000;

const newKey = (): string =>
  // `randomUUID` is missing where the page is not served over https.
  typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");

/** Whether the server may have started it, or still will. */
function mayHaveStarted(error: unknown): boolean {
  if (!(error instanceof ApiError) || error.status < 400 || error.status >= 500) return true;
  // The sign-in ran out, or the request took too long: an earlier one may have got through.
  if (error.status === 401 || error.status === 408) return true;
  return (error.problem as { reason?: string } | undefined)?.reason === "request_in_progress";
}

/** A key without an answer. `failedAt`: when a request with it last failed. */
type Unanswered = { key: string; underWay: number; failedAt: number };

const isTheSameAction = (sent: Unanswered) => sent.underWay > 0 || Date.now() - sent.failedAt < UNANSWERED_FOR_MS;

export function useSendOnce() {
  const [unanswered] = useState(() => new Map<string, Unanswered>());
  return useCallback(
    async <T>(content: unknown, send: (key: string) => Promise<T>): Promise<T> => {
      const action = JSON.stringify(content);
      const before = unanswered.get(action);
      const sent = before && isTheSameAction(before) ? before : { key: newKey(), underWay: 0, failedAt: 0 };
      unanswered.set(action, sent);
      sent.underWay += 1;
      const forget = () => {
        if (unanswered.get(action) === sent) unanswered.delete(action);
      };
      try {
        const answer = await send(sent.key);
        forget();
        return answer;
      } catch (error) {
        if (mayHaveStarted(error)) sent.failedAt = Date.now();
        else forget();
        throw error;
      } finally {
        sent.underWay -= 1;
      }
    },
    [unanswered],
  );
}
