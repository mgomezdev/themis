import createClient from 'openapi-fetch';
import { getApiKey } from '../auth/apiKeyStore';
import type { paths } from './schema.request.gen';
import { detailOfBody, parseJson } from '../lib/jsonBody';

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
      const data: unknown = await cloned.json();
      const message = detailOfBody(data) ?? "This API key doesn't have permission to do that.";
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
 *  `(url, init)` pair every call site used before, so the API key, the 401/403 hooks and the relative URL are unchanged. */
async function typedFetch(request: Request): Promise<Response> {
  const url = new URL(request.url);
  const body = (request as SentRequest).bodyText || undefined;
  // A GET carries no `method`, as before: callers (and test doubles) tell GET from a write by its absence.
  const init: RequestInit = { headers: request.headers, ...(request.method === 'GET' ? {} : { method: request.method }), ...(body === undefined ? {} : { body }) };
  return apiFetch(url.pathname + url.search, init);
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
  const text = errorTexts.get(response) ?? '';
  let json: unknown;
  try { json = JSON.parse(text); } catch { json = undefined; }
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
type QueryScalar = string | number | boolean;
export function urlSearchQuery(query: Record<string, QueryScalar | QueryScalar[] | null | undefined>): string {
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
    const text = await resp.clone().text().catch(() => '');
    const json: unknown = await resp.clone().json().catch(() => undefined);
    throw toError({ status: resp.status, statusText: resp.statusText, text, json });
  }
  if (resp.status === 204) return undefined as T;
  return resp.json() as Promise<T>;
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
  return new Error(typeof detail === 'string' ? detail : typeof first === 'string' && first ? first.replace(/^Value error, /, '') : `${e.status}`);
};

export function withKeyParam(url: string): string {
  const key = getApiKey();
  if (!key) return url;
  const sep = url.includes('?') ? '&' : '?';
  return `${url}${sep}key=${encodeURIComponent(key)}`;
}

/** The JSON payload of a /ws text frame, as `unknown`; throws on anything that isn't JSON (callers ignore malformed frames). */
export function parseFrame(e: MessageEvent): unknown {
  const raw: unknown = e.data;
  return parseJson(typeof raw === 'string' ? raw : '');
}

/** Opens an authenticated /ws connection (key carried as ?key=, the one endpoint that can't take
 *  a header). Live data goes through `openLiveSocket`, which shares one. */
export function openAuthedWebSocket(): WebSocket {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const key = getApiKey();
  return new WebSocket(`${proto}//${window.location.host}/ws?key=${encodeURIComponent(key ?? '')}`);
}

const RECONNECT_MIN_MS = 1000;
const RECONNECT_MAX_MS = 30_000;

interface LiveListener { onMessage: (e: MessageEvent) => void; onReconnect?: () => void }

/** The tab's one /ws connection while anything listens: it opens with the first listener and closes with the last. */
let live: { listeners: Set<LiveListener>; close: () => void } | null = null;

function tell(listeners: Set<LiveListener>, fn: (l: LiveListener) => void) {
  for (const l of [...listeners]) {
    try { fn(l); } catch (err) { console.error(err); }      // one listener's bug must not keep the frame from the others
  }
}

function connectLive(listeners: Set<LiveListener>): () => void {
  let ws: WebSocket | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let closed = false;
  let attempts = 0;
  let delay = RECONNECT_MIN_MS;

  function connect() {
    const socket = openAuthedWebSocket();
    const isRetry = attempts++ > 0;   // anything after the first attempt may have missed events, even if the first never opened
    ws = socket;
    socket.onmessage = e => { if (!closed) tell(listeners, l => l.onMessage(e)); };
    socket.onopen = () => {
      delay = RECONNECT_MIN_MS;
      if (isRetry && !closed) tell(listeners, l => l.onReconnect?.());
    };
    socket.onclose = () => {
      if (closed) return;
      timer = setTimeout(connect, delay);
      delay = Math.min(delay * 2, RECONNECT_MAX_MS);
    };
  }
  connect();

  return () => {
    closed = true;
    if (timer) clearTimeout(timer);
    ws?.close();
  };
}

/** Listens to the live-data /ws connection, which every listener in the tab shares and which survives the server going away
 *  (restart, deploy, network blip). Messages go to `onMessage`; when the socket drops it reconnects with 1 s, 2 s, 4 s ...
 *  (max 30 s) back-off, and once a retried connection is open calls `onReconnect` so the caller can refetch whatever it
 *  missed. Returns a function that stops listening. */
export function openLiveSocket(onMessage: (e: MessageEvent) => void, onReconnect?: () => void): () => void {
  const listener: LiveListener = { onMessage, ...(onReconnect ? { onReconnect } : {}) };
  if (!live) {
    const listeners = new Set([listener]);
    live = { listeners, close: connectLive(listeners) };
  } else {
    live.listeners.add(listener);
  }
  const mine = live;
  return () => {
    mine.listeners.delete(listener);
    if (mine.listeners.size === 0 && live === mine) {
      live = null;
      mine.close();
    }
  };
}

/** `fn`, at most once per `ms` however often it is asked for (a burst of live frames becomes one refetch at its end). */
export function coalesced(fn: () => void, ms: number): { call: () => void; cancel: () => void } {
  let timer: ReturnType<typeof setTimeout> | null = null;
  return {
    call: () => { timer ??= setTimeout(() => { timer = null; fn(); }, ms); },
    cancel: () => { if (timer) { clearTimeout(timer); timer = null; } },
  };
}
