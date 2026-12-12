import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

/** Join class names and let a later utility win over an earlier one of the
 *  same kind, so a caller's `className` can adjust a primitive. */
export function cn(...parts: ClassValue[]): string {
  return twMerge(clsx(parts));
}
