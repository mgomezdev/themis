import { describe, it, expect, vi, beforeEach } from 'vitest';
import { api, apiFetch, errorInfo, makeRequest, setForbiddenHandler, setUnauthorizedHandler, urlSearchQuery } from './client';

beforeEach(() => {
  vi.resetAllMocks();
  setUnauthorizedHandler(null);
  setForbiddenHandler(null);
});

describe('apiFetch', () => {
  it('calls forbiddenHandler on 403 with JSON detail', async () => {
    const handler = vi.fn();
    setForbiddenHandler(handler);

    vi.stubGlobal('fetch', vi.fn(async () =>
      new Response(JSON.stringify({ detail: 'Missing required scope' }), { status: 403 })));

    const resp = await apiFetch('/api/test');

    expect(resp.status).toBe(403);
    expect(handler).toHaveBeenCalledWith('Missing required scope');
  });

  it('calls forbiddenHandler with generic message when response has no detail', async () => {
    const handler = vi.fn();
    setForbiddenHandler(handler);

    vi.stubGlobal('fetch', vi.fn(async () =>
      new Response(JSON.stringify({}), { status: 403 })));

    const resp = await apiFetch('/api/test');

    expect(resp.status).toBe(403);
    expect(handler).toHaveBeenCalledWith("This API key doesn't have permission to do that.");
  });

  it('calls forbiddenHandler with generic message when response is not valid JSON', async () => {
    const handler = vi.fn();
    setForbiddenHandler(handler);

    vi.stubGlobal('fetch', vi.fn(async () =>
      new Response('not json', { status: 403 })));

    const resp = await apiFetch('/api/test');

    expect(resp.status).toBe(403);
    expect(handler).toHaveBeenCalledWith("This API key doesn't have permission to do that.");
  });

  it('does not call handler if no handler registered', async () => {
    // No handler registered
    vi.stubGlobal('fetch', vi.fn(async () =>
      new Response(JSON.stringify({ detail: 'test' }), { status: 403 })));

    const resp = await apiFetch('/api/test');

    expect(resp.status).toBe(403);
    // Should not throw
  });
});

describe('typed api client', () => {
  it('replays a request through apiFetch as (relative url, init): key header, JSON body, no method on a GET', async () => {
    localStorage.clear();
    const f = vi.fn(async () => new Response(JSON.stringify({ ok: true }), { status: 200 }));
    vi.stubGlobal('fetch', f);

    await api.GET('/api/v1/alarms', { params: { query: { status: 'active' } } });
    await api.POST('/api/v1/alarms/acknowledge-all', { params: { query: { printer_id: 3 } } });
    await api.PUT('/api/v1/alarms/settings', { body: { min_severity: 'error' } });

    const calls = f.mock.calls as unknown as [string, RequestInit][];
    expect(calls[0]![0]).toBe('/api/v1/alarms?status=active');
    expect(calls[0]![1].method).toBeUndefined();
    expect(calls[1]![0]).toBe('/api/v1/alarms/acknowledge-all?printer_id=3');
    expect(calls[1]![1].method).toBe('POST');
    expect(calls[2]![0]).toBe('/api/v1/alarms/settings');
    expect(calls[2]![1].method).toBe('PUT');
    expect(calls[2]![1].body).toBe('{"min_severity":"error"}');
    expect(new Headers(calls[2]![1].headers).get('Content-Type')).toBe('application/json');
  });

  it('keeps the 401 / 403 hooks, and hands a module the raw error text it throws from', async () => {
    const unauthorized = vi.fn();
    const forbidden = vi.fn();
    setUnauthorizedHandler(unauthorized);
    setForbiddenHandler(forbidden);

    vi.stubGlobal('fetch', vi.fn(async () => new Response('{"detail":"nope"}', { status: 403, statusText: 'Forbidden' })));
    const { response } = await api.GET('/api/v1/tags');
    expect(forbidden).toHaveBeenCalledWith('nope');
    expect(errorInfo(response)).toMatchObject({ status: 403, statusText: 'Forbidden', text: '{"detail":"nope"}', json: { detail: 'nope' } });

    vi.stubGlobal('fetch', vi.fn(async () => new Response('', { status: 401 })));
    await api.GET('/api/v1/tags');
    expect(unauthorized).toHaveBeenCalledOnce();
  });

  it('makeRequest returns the body, maps a non-2xx through toError, and treats 204 as no body', async () => {
    const request = makeRequest(e => new Error(`${e.status}:${e.text}`));
    vi.stubGlobal('fetch', vi.fn(async () => new Response('[{"id":1}]', { status: 200 })));
    expect(await request(api.GET('/api/v1/tags'))).toEqual([{ id: 1 }]);

    vi.stubGlobal('fetch', vi.fn(async () => new Response('boom', { status: 500 })));
    await expect(request(api.GET('/api/v1/tags'))).rejects.toThrow('500:boom');

    vi.stubGlobal('fetch', vi.fn(async () => new Response(null, { status: 204 })));
    expect(await request(api.DELETE('/api/v1/tags/{tag_id}', { params: { path: { tag_id: 1 } } }))).toBeUndefined();
  });

  it('lifts a bare { ok, json() } fetch double, reading a failure from the body method the caller always used', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => [1, 2] })));
    expect(await makeRequest(() => new Error('x'))(api.GET('/api/v1/tags'))).toEqual([1, 2]);

    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 503, json: async () => ({ detail: 'down' }), text: async () => 'unavailable' })));
    const { response } = await api.GET('/api/v1/tags');
    expect(errorInfo(response)).toMatchObject({ status: 503, text: 'unavailable', json: { detail: 'down' } });
  });

  it('sends calls to fetch in the order they were made', async () => {
    const urls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (u: string) => { urls.push(u); return new Response('{}'); }));
    const slow = api.PUT('/api/v1/alarms/settings', { body: { min_severity: 'info' } });
    const fast = api.GET('/api/v1/tags');
    await Promise.all([slow, fast]);
    expect(urls).toEqual(['/api/v1/alarms/settings', '/api/v1/tags']);
  });
});

describe('urlSearchQuery', () => {
  it('encodes like URLSearchParams: + for a space, a repeated key per array item, nothing for null/undefined', () => {
    expect(urlSearchQuery({ search: 'a b', tags: ['x', 'y'], none: undefined, nil: null, n: 0 })).toBe('search=a+b&tags=x&tags=y&n=0');
  });
});
