// A Report's status as the API gives it, from the same examples the tests use.

import { readFileSync } from "node:fs";

const states = JSON.parse(readFileSync(new URL("../../test/processing-states.json", import.meta.url), "utf8"));

export const STATES = Object.keys(states).filter((name) => name !== "base");

export const processingIn = (state, over = {}) => ({ ...states.base, ...states[state], ...over });
