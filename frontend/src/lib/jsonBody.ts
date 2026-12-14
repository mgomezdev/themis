/** `JSON.parse` that hands back `unknown`, so the caller has to narrow before it reads a field. */
export function parseJson(text: string): unknown {
  return JSON.parse(text);
}

/** The string `detail` of a FastAPI error body, if `body` is an object carrying one. */
export function detailOfBody(body: unknown): string | undefined {
  if (typeof body !== 'object' || body === null || !('detail' in body)) return undefined;
  return typeof body.detail === 'string' ? body.detail : undefined;
}
