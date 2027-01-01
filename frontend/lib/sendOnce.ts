/** What starts work, and may cost money, is sent with an `Idempotency-Key`:
 *  the server answers the same key again with its first answer, and starts
 *  nothing twice.
 *
 *      const sendOnce = useSendOnce();
 *      useMutation({ mutationFn: () => sendOnce(body, (key) => start(body, key)) })
 *
 *  One press of a button is one key. The same content gets the same key
 *  again until it was answered: a double click, or a press after a timeout,
 *  is the same action. Other content is another action, such as a cost that
 *  is accepted anew. So `content` is all that the request says, with what
 *  tells this action from the same one later (the attempt it follows). */

import { useCallback, useState } from "react";

const newKey = (): string =>
  // `randomUUID` is missing where the page is not served over https.
  typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");

export function useSendOnce() {
  const [unanswered] = useState(() => new Map<string, string>());
  return useCallback(
    async <T>(content: unknown, send: (key: string) => Promise<T>): Promise<T> => {
      const action = JSON.stringify(content);
      const key = unanswered.get(action) ?? newKey();
      unanswered.set(action, key);
      const answer = await send(key);
      if (unanswered.get(action) === key) unanswered.delete(action);
      return answer;
    },
    [unanswered],
  );
}
