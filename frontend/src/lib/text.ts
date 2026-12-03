/** `String(v)` for a value that is a scalar in practice but typed `unknown` (JSON fields, form values). */
export function asText(v: unknown): string {
  return String(v);
}
