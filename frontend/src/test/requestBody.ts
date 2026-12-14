/** The parsed JSON body of a recorded `fetch` call's `init`. `T` is the shape the test expects the app to have sent;
 *  it throws when the call carried no string body, so a missing request can't pass as an empty one. */
export function jsonBodyOf<T = Record<string, unknown>>(init: { body?: unknown } | null | undefined): T {
  const body = init?.body;
  if (typeof body !== 'string') throw new Error('the recorded request has no string body');
  return JSON.parse(body) as T;
}
