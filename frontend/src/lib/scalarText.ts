/** Display text for a JSON scalar (string, number, boolean); `undefined` for null, objects and arrays, which have no
 *  honest one-line text (`String({})` is "[object Object]"). Callers pick their own fallback. */
export function scalarText(v: unknown): string | undefined {
  return typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean' ? String(v) : undefined;
}
