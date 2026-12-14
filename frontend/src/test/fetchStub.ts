import { vi } from 'vitest';

/** One recorded request. `body` is the parsed JSON body (or the raw body when it isn't JSON). */
export interface Call { method: string; url: string; body: unknown }

/** Return `new Reply(status, body)` from a route to simulate an error response. */
export class Reply {
  constructor(public status: number, public body: unknown = null) {}
}

/** A real JSON `Response`, for hand-rolled `fetch` doubles. */
export function jsonResponse(body: unknown, status = 200): Response {
  return new Response([204, 205, 304].includes(status) ? null : JSON.stringify(body), { status });
}

type Route = unknown; // a static body, a Reply, or a function of the recorded call returning either

/**
 * Stub global fetch with routes keyed `"METHOD /exact/url"` (query string included as the app sent it).
 * A route is a static JSON body, a `Reply`, or a function of the recorded call returning either.
 * Unmatched requests reject loudly so a missing route can't silently pass a test.
 */
export function stubFetch(routes: Record<string, Route>) {
  const calls: Call[] = [];
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
    const method = (init?.method ?? 'GET').toUpperCase();
    let body: unknown = init?.body;
    if (typeof body === 'string') { try { body = JSON.parse(body); } catch { /* keep raw */ } }
    const call: Call = { method, url, body };
    calls.push(call);
    const route = routes[`${method} ${url}`];
    if (route === undefined) return Promise.reject(new Error(`unmocked fetch: ${method} ${url}`));
    const result = typeof route === 'function' ? (route as (c: Call) => unknown)(call) : route;
    // A route may answer with a promise (a request held open until the test releases it).
    return Promise.resolve(result).then(settled => {
      const reply = settled instanceof Reply ? settled : new Reply(200, settled);
      const nullBody = [204, 205, 304].includes(reply.status);
      return new Response(nullBody ? null : typeof reply.body === 'string' ? reply.body : JSON.stringify(reply.body), { status: reply.status, statusText: reply.status >= 200 && reply.status < 300 ? 'OK' : 'Error' });
    });
  }));
  return {
    calls,
    /** Recorded calls matching method and exact url. */
    to: (method: string, url: string) => calls.filter(c => c.method === method.toUpperCase() && c.url === url),
  };
}
