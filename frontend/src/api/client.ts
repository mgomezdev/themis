import createClient from 'openapi-fetch';
import { getApiKey } from '../auth/apiKeyStore';
import type { paths } from './schema.request.gen';

let unauthorizedHandler: (() => void) | null = null;
let forbiddenHandler: ((message: string) => void) | null = null;

/** Registered by AuthGate on mount; called whenever an apiFetch response comes back 401
 *  (this browser's key was revoked/deleted elsewhere), so the gate can clear the stored
 *  key and fall back to the manual-entry form without every call site duplicating the check. */
export function setUnauthorizedHandler(fn: (() => void) | null): void {
  unauthorizedHandler = fn;
}

/** Registered by AuthGate on mount; called whenever an apiFetch response comes back 403
 *  (valid key, missing scope), so the gate can show a consistent user-facing message. */
export function setForbiddenHandler(fn: ((message: string) => void) | null): void {
  forbiddenHandler = fn;
}

export async function apiFetch(url: string, init?: RequestInit): Promise<Response> {
  const key = getApiKey();
  const headers = new Headers(init?.headers);
  if (key) headers.set('X-Api-Key', key);
  const resp = await fetch(url, { ...init, headers });
  if (resp.status === 401) unauthorizedHandler?.();
  if (resp.status === 403) {
    const cloned = resp.clone();
    try {
      const data = await cloned.json();
      const message = typeof data?.detail === 'string' ? data.detail : "This API key doesn't have permission to do that.";
      forbiddenHandler?.(message);
    } catch {
      forbiddenHandler?.("This API key doesn't have permission to do that.");
    }
  }
  return resp;
}

/** Same-origin base for the typed client: `new Request()` needs an absolute URL, `typedFetch` strips it back off. */
const ORIGIN = typeof window !== 'undefined' ? window.location.origin : 'http://localhost';

/** A `Request` that keeps the JSON text it was built with, so the transport can replay it without awaiting the body
 *  (which would let a later call overtake it: requests must reach `fetch` in the order callers made them). */
class SentRequest extends Request {
  readonly bodyText: string | undefined;
  constructor(input: RequestInfo | URL, init?: RequestInit) {
    super(input, init);
    this.bodyText = typeof init?.body === 'string' ? init.body : undefined;
  }
}

/** The typed client's transport. openapi-fetch hands over a `Request`; this replays it through `apiFetch` as the
 *  `(url, init)` pair every call site used before, so the API key, the 401/403 hooks and the relative URL are unchanged.
 *  A fake `fetch` that answers with a bare `{ ok, status, json() }` object is lifted into a real `Response`. */
async function typedFetch(request: Request): Promise<Response> {
  const url = new URL(request.url);
  const body = (request as SentRequest).bodyText || undefined;
  // A GET carries no `method`, as before: callers (and test doubles) tell GET from a write by its absence.
  const init: RequestInit = { headers: request.headers, ...(request.method === 'GET' ? {} : { method: request.method }), ...(body === undefined ? {} : { body }) };
  const resp = await apiFetch(url.pathname + url.search, init);
  if (resp instanceof Response) return resp;
  return liftFake(resp);
}

/** Bodies a fake `fetch` answer carried, kept apart so an error message reads the one (`text()` or `json()`) its module always did. */
const fakeBodies = new WeakMap<Response, { text?: string; json?: unknown; hasJson: boolean }>();

async function liftFake(fake: Partial<Response> & Pick<Response, 'status'>): Promise<Response> {
  const ok = fake.ok ?? (fake.status === undefined || (fake.status >= 200 && fake.status < 300));
  const status = fake.status ?? (ok ? 200 : 500);
  const hasJson = typeof fake.json === 'function';
  if (ok) {
    // A success body was always read with json(), so that wins even when text() says otherwise.
    const body = hasJson ? JSON.stringify(await fake.json!()) : await fake.text!();
    return new Response([204, 205, 304].includes(status) ? null : body, { status, statusText: fake.statusText ?? '' });
  }
  const text = typeof fake.text === 'function' ? await fake.text().catch(() => undefined) : undefined;
  const json = hasJson ? await fake.json!().catch(() => undefined) : undefined;
  const lifted = new Response(text ?? JSON.stringify(json) ?? '', { status, statusText: fake.statusText ?? '' });
  fakeBodies.set(lifted, { text, json, hasJson });
  return lifted;
}

/** Typed REST client: paths, path/query params and JSON bodies are checked against `schema.request.gen.ts` (the generated
 *  request view of openapi.json: a field with a server default is optional). Response bodies are typed by each module. */
export const api = createClient<paths>({ baseUrl: ORIGIN, fetch: typedFetch, Request: SentRequest });

const errorTexts = new WeakMap<Response, string>();
api.use({
  // openapi-fetch consumes an error body itself, so keep the raw text for the per-module error messages.
  async onResponse({ response }) {
    if (!response.ok) errorTexts.set(response, await response.clone().text().catch(() => ''));
    return undefined;
  },
});

/** What a non-2xx response carried, as the hand-written `request()` helpers used to read it off the `Response`. */
export interface ErrorInfo {
  status: number;
  statusText: string;
  /** The raw body text ('' when unreadable). */
  text: string;
  /** The body parsed as JSON, or undefined when it isn't JSON. */
  json: unknown;
}

export function errorInfo(response: Response): ErrorInfo {
  const fake = fakeBodies.get(response);
  const text = fake ? (fake.text ?? '') : (errorTexts.get(response) ?? '');
  let json: unknown;
  if (fake?.hasJson) json = fake.json;
  else { try { json = JSON.parse(text); } catch { json = undefined; } }
  return { status: response.status, statusText: response.statusText, text, json };
}

/** The settled result of a typed-client call. */
export interface Settled { data?: unknown; error?: unknown; response: Response }

/** Builds a module's `request<T>(call)`: awaits a typed-client call, returns its body, or throws what `toError` makes of a non-2xx. */
export function makeRequest(toError: (e: ErrorInfo) => Error) {
  return async function request<T>(call: Promise<Settled>): Promise<T> {
    const { data, response } = await call;
    if (!response.ok) throw toError(errorInfo(response));
    return data as T;
  };
}

/** `"<status> <body text>"`, the message most modules throw. */
export const statusAndText = (e: ErrorInfo): Error => new Error(`${e.status} ${e.text}`);

/** `URLSearchParams` query encoding (a space is `+`, an array repeats the key), for the calls that always built theirs that way. */
export function urlSearchQuery(query: Record<string, unknown>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (Array.isArray(value)) for (const v of value) params.append(key, String(v));
    else if (value !== undefined && value !== null) params.set(key, String(value));
  }
  return params.toString();
}

/** Multipart uploads stay on `apiFetch`: the typed client can't carry a `FormData` body. Same contract as `makeRequest`. */
export async function uploadForm<T>(url: string, form: FormData, toError: (e: ErrorInfo) => Error, method = 'POST'): Promise<T> {
  const resp = await apiFetch(url, { method, body: form });
  if (!resp.ok) {
    const copy = () => (typeof resp.clone === 'function' ? resp.clone() : resp);
    const text = typeof resp.text === 'function' ? await copy().text().catch(() => '') : '';
    const json: unknown = typeof resp.json === 'function' ? await copy().json().catch(() => undefined) : undefined;
    throw toError({ status: resp.status, statusText: resp.statusText, text, json });
  }
  if (resp.status === 204) return undefined as T;
  return resp.json();
}

/** A string `detail` from a JSON error body, if there is one. */
export const detailOf = (e: ErrorInfo): string | undefined => {
  const d = (e.json as { detail?: unknown } | null | undefined)?.detail;
  return typeof d === 'string' ? d : undefined;
};

/** A string `detail` if the body has one, else the bare status. */
export const detailOrStatus = (e: ErrorInfo): Error => new Error(detailOf(e) ?? `${e.status}`);

/** Like `detailOrStatus`, but a FastAPI validation error (`detail: [{ msg }]`) reads as its first message. */
export const validationDetailOrStatus = (e: ErrorInfo): Error => {
  const detail = (e.json as { detail?: unknown } | null | undefined)?.detail;
  const first = Array.isArray(detail) ? (detail[0] as { msg?: unknown } | undefined)?.msg : undefined;
  return new Error(typeof detail === 'string' ? detail : first ? String(first) : `${e.status}`);
};

export function withKeyParam(url: string): string {
  const key = getApiKey();
  if (!key) return url;
  const sep = url.includes('?') ? '&' : '?';
  return `${url}${sep}key=${encodeURIComponent(key)}`;
}

/** Opens an authenticated /ws connection (key carried as ?key=, the one endpoint that can't take
 *  a header). Shared by every hook that opens its own /ws socket (queue/orders/fleet). */
export function openAuthedWebSocket(): WebSocket {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const key = getApiKey();
  return new WebSocket(`${proto}//${window.location.host}/ws?key=${encodeURIComponent(key ?? '')}`);
}

const RECONNECT_MIN_MS = 1000;
const RECONNECT_MAX_MS = 30_000;

/** A live-data /ws connection that survives the server going away (restart, deploy, network blip).
 *  Messages go to `onMessage`; when the socket drops it reconnects with 1 s, 2 s, 4 s ... (max 30 s)
 *  back-off, and once a retried connection is open calls `onReconnect` so the caller can refetch whatever it
 *  missed. Returns a function that closes the socket for good. */
export function openLiveSocket(onMessage: (e: MessageEvent) => void, onReconnect?: () => void): () => void {
  let ws: WebSocket | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let closedByCaller = false;
  let attempts = 0;
  let delay = RECONNECT_MIN_MS;

  function connect() {
    const socket = openAuthedWebSocket();
    const isRetry = attempts++ > 0;   // anything after the first attempt may have missed events, even if the first never opened
    ws = socket;
    socket.onmessage = onMessage;
    socket.onopen = () => {
      delay = RECONNECT_MIN_MS;
      if (isRetry) onReconnect?.();
    };
    socket.onclose = () => {
      if (closedByCaller) return;
      timer = setTimeout(connect, delay);
      delay = Math.min(delay * 2, RECONNECT_MAX_MS);
    };
  }
  connect();

  return () => {
    closedByCaller = true;
    if (timer) clearTimeout(timer);
    ws?.close();
  };
}
