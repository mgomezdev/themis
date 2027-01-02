import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getQueueConfig, saveQueueConfig, useFilePlates, useQueue } from './queue';
import { asFileId } from './ids';
import { useFleetData } from './fleet';
import { useOrders } from './orders';
import { Reply, stubFetch } from '../test/fetchStub';

class FakeWS {
  static instances: FakeWS[] = [];
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((e: MessageEvent) => void) | null = null;
  closed = false;
  constructor(public url: string) { FakeWS.instances.push(this); }
  close() { this.closed = true; }
  send(msg: unknown) { this.onmessage?.({ data: typeof msg === 'string' ? msg : JSON.stringify(msg) } as MessageEvent); }
}
const sock = () => FakeWS.instances[FakeWS.instances.length - 1];

beforeEach(() => { FakeWS.instances = []; vi.stubGlobal('WebSocket', FakeWS); });
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const job = (id: number, status = 'queued', extra: object = {}) => ({ id, status, queue_position: id, materials: ['PLA'], ...extra });

/** Spy on setTimeout (passing through, so waitFor keeps working) to find the reconnect the socket schedules.
 *  Faking timers instead would hang Testing Library's async helpers. */
function watchTimers() { return vi.spyOn(globalThis, 'setTimeout'); }

/** Drop the socket, run the 1 s back-off timer it scheduled, and open the replacement, as a restarted server would allow. */
async function reconnect(timers: ReturnType<typeof watchTimers>) {
  const before = FakeWS.instances.length;
  await act(() => {
    sock()!.onclose!();
    const retry = timers.mock.calls.filter(([, ms]) => ms === 1000).pop();
    expect(retry).toBeTruthy();
    (retry![0] as () => void)();
   return Promise.resolve(); });
  expect(FakeWS.instances).toHaveLength(before + 1);
  await act(() => { sock()!.onopen!();  return Promise.resolve(); });
}

describe('useQueue', () => {
  it('starts empty, loads the queue, and reloads on refetch()', async () => {
    let queue = [job(1)];
    const api = stubFetch({ 'GET /api/v1/queue': () => queue });
    const { result } = renderHook(() => useQueue());

    await waitFor(() => expect(result.current.jobs.map(j => j.id)).toEqual([1]));
    queue = [job(1), job(2)];
    act(() => result.current.refetch());

    await waitFor(() => expect(result.current.jobs.map(j => j.id)).toEqual([1, 2]));
    expect(api.to('GET', '/api/v1/queue')).toHaveLength(2);
  });

  it('stays empty (and logs) when the first load fails, then recovers on the next refetch', async () => {
    const log = vi.spyOn(console, 'error').mockImplementation(() => {});
    let fail = true;
    stubFetch({ 'GET /api/v1/queue': () => (fail ? new Reply(500, 'db locked') : [job(1)]) });
    const { result } = renderHook(() => useQueue());
    await waitFor(() => expect(log).toHaveBeenCalled());
    expect(result.current.jobs).toEqual([]);

    fail = false;
    act(() => result.current.refetch());

    await waitFor(() => expect(result.current.jobs.map(j => j.id)).toEqual([1]));
  });

  it('a queue_update replaces the list but keeps the details it already had for surviving jobs', async () => {
    stubFetch({ 'GET /api/v1/queue': [job(1, 'queued', { materials: ['PETG'] }), job(2)] });
    const { result } = renderHook(() => useQueue());
    await waitFor(() => expect(result.current.jobs).toHaveLength(2));

    act(() => sock()!.send({ type: 'queue_update', data: [{ id: 2, status: 'printing', queue_position: 1 }, { id: 3, status: 'queued', queue_position: 2 }] }));

    expect(result.current.jobs.map(j => [j.id, j.status])).toEqual([[2, 'printing'], [3, 'queued']]);   // job 1 gone, job 3 new
    expect(result.current.jobs[0]!.materials).toEqual(['PLA']);                                          // enriched field survived
  });

  it('a job_update patches a known job, adds an unknown one, and removes finished or cancelled ones', async () => {
    stubFetch({ 'GET /api/v1/queue': [job(1), job(2), job(3)] });
    const { result } = renderHook(() => useQueue());
    await waitFor(() => expect(result.current.jobs).toHaveLength(3));

    act(() => sock()!.send({ type: 'job_update', data: job(1, 'printing') }));
    expect(result.current.jobs.find(j => j.id === 1)).toMatchObject({ status: 'printing', materials: ['PLA'] });
    act(() => sock()!.send({ type: 'job_update', data: job(4) }));
    expect(result.current.jobs.map(j => j.id)).toEqual([1, 2, 3, 4]);
    act(() => sock()!.send({ type: 'job_update', data: job(2, 'complete') }));
    act(() => sock()!.send({ type: 'job_update', data: job(3, 'cancelled') }));

    expect(result.current.jobs.map(j => j.id)).toEqual([1, 4]);
  });

  it('ignores malformed frames and message types it does not handle', async () => {
    stubFetch({ 'GET /api/v1/queue': [job(1)] });
    const { result } = renderHook(() => useQueue());
    await waitFor(() => expect(result.current.jobs).toHaveLength(1));

    act(() => sock()!.send('not json'));
    act(() => sock()!.send({ type: 'printer_state', data: { id: 9 } }));
    act(() => sock()!.send({ type: 'queue_update', data: 'nope' }));

    expect(result.current.jobs.map(j => j.id)).toEqual([1]);
  });

  it('survives frames whose envelope or fields are the wrong shape, and still applies the next good frame', async () => {
    stubFetch({ 'GET /api/v1/queue': [job(1)] });
    const { result } = renderHook(() => useQueue());
    await waitFor(() => expect(result.current.jobs).toHaveLength(1));

    for (const bad of [null, 7, 'x', [], {}, { type: 5, data: {} }, { type: 'job_update' }, { type: 'job_update', data: 'x' },
                       { type: 'job_update', data: {} }, { type: 'queue_update', data: [null, { id: 1, status: 'printing', queue_position: 1 }] }]) {
      act(() => sock()!.send(bad));
    }
    // the stray null entry is skipped, the valid one in the same frame applies
    expect(result.current.jobs.map(j => [j.id, j.status])).toEqual([[1, 'printing']]);
    act(() => sock()!.send({ type: 'job_update', data: { id: 1, status: 'complete' } }));
    expect(result.current.jobs).toEqual([]);
  });

  it('closes its socket on unmount', () => {
    stubFetch({ 'GET /api/v1/queue': [] });
    const { unmount } = renderHook(() => useQueue());
    const socket = sock();

    unmount();

    expect(socket!.closed).toBe(true);
   return Promise.resolve(); });

  it('after the connection drops and returns, reloads the queue to pick up what it missed', async () => {
    const timers = watchTimers();
    let queue = [job(1)];
    const api = stubFetch({ 'GET /api/v1/queue': () => queue });
    const { result } = renderHook(() => useQueue());
    await waitFor(() => expect(result.current.jobs.map(j => j.id)).toEqual([1]));
    queue = [job(1), job(2, 'printing')];                                   // happened while the socket was down

    await reconnect(timers);

    await waitFor(() => expect(result.current.jobs.map(j => j.id)).toEqual([1, 2]));
    expect(api.to('GET', '/api/v1/queue')).toHaveLength(2);
    expect(FakeWS.instances).toHaveLength(2);
    act(() => sock()!.send({ type: 'job_update', data: job(2, 'complete') }));   // and live updates flow on the new socket
    expect(result.current.jobs.map(j => j.id)).toEqual([1]);
  });
});

const fleetPrinter = (id: number, over: object = {}) => ({
  id, name: `P${id}`, printer_type: 'bambu', enabled: true, queue_on: true, connected: true, awaiting_plate_clear: false,
  no_snapshots_while_idle: false, loaded_filaments: [], state: 'IDLE', progress: 0, remaining_time: 0, layer_num: null,
  total_layers: null, temperatures: {}, capabilities: {}, current_print: null, fan_model: 0, fan_aux: 0, fan_box: 0, ...over,
});

describe('useFleetData', () => {
  it('loads printers and merges printer_state frames by id', async () => {
    stubFetch({ 'GET /api/v1/fleet': [fleetPrinter(1), fleetPrinter(2)] });
    const { result } = renderHook(() => useFleetData());
    await waitFor(() => expect(result.current[0]).toHaveLength(2));

    act(() => sock()!.send({ type: 'printer_state', data: { id: 2, state: 'RUNNING', progress: 41.6 } }));

    const printers = result.current[0];
    expect(printers.map(p => p.id)).toEqual(['1', '2']);
    expect(printers[1]).toMatchObject({ status: 'printing', progress: 42, name: 'P2' });
    act(() => sock()!.send({ type: 'printer_state', data: { state: 'RUNNING' } }));            // no id: ignored
    act(() => sock()!.send('garbage'));
    expect(result.current[0]).toHaveLength(2);
  });

  it('a topology update refetches the authoritative fleet row', async () => {
    let fleet = [fleetPrinter(1)];
    const api = stubFetch({ 'GET /api/v1/fleet': () => fleet });
    const { result } = renderHook(() => useFleetData());
    await waitFor(() => expect(result.current[0]).toHaveLength(1));
    fleet = [fleetPrinter(1, { name: 'Updated topology' })];
    act(() => sock()!.send({ type: 'printer_topology', data: { printer_id: 1, revision: 2 } }));
    await waitFor(() => expect(result.current[0][0]!.name).toBe('Updated topology'));
    expect(api.calls.filter(c => c.url === '/api/v1/fleet')).toHaveLength(2);
  });

  it('ignores a printer_configured frame with no printer id and keeps applying valid ones', async () => {
    stubFetch({ 'GET /api/v1/fleet': [fleetPrinter(1, { configured: false })] });
    const { result } = renderHook(() => useFleetData());
    await waitFor(() => expect(result.current[0]).toHaveLength(1));

    act(() => sock()!.send({ type: 'printer_configured', data: {} }));
    act(() => sock()!.send({ type: 'printer_configured', data: null }));
    expect(result.current[0][0]).toMatchObject({ configured: false });
    act(() => sock()!.send({ type: 'printer_configured', data: { printer_id: 1, configured: true, config_error: null } }));
    expect(result.current[0][0]).toMatchObject({ configured: true });
  });

  it('a printer_configured frame updates that printer\'s setup status (BIZ-369)', async () => {
    stubFetch({ 'GET /api/v1/fleet': [fleetPrinter(1, { configured: false, config_error: 'Missing Access Code' }), fleetPrinter(2)] });
    const { result } = renderHook(() => useFleetData());
    await waitFor(() => expect(result.current[0]).toHaveLength(2));
    expect(result.current[0][0]).toMatchObject({ configured: false, configError: 'Missing Access Code' });
    expect(result.current[0][1]).toMatchObject({ configured: true, configError: null });     // an older server omits it

    act(() => sock()!.send({ type: 'printer_configured', data: { printer_id: 1, configured: true, config_error: null } }));

    expect(result.current[0][0]).toMatchObject({ configured: true, configError: null, name: 'P1' });
    expect(result.current[0][1]).toMatchObject({ configured: true });
  });

  it('a state frame for a printer it has not loaded yet triggers one refetch instead of rendering the partial frame', async () => {
    // The live frame is the vendor serializer's output: no name, loaded_filaments or enabled. Rendering it
    // threw in toFleetPrinter (loaded_filaments[0]) and blanked the page right after "Add printer".
    let fleet = [fleetPrinter(1)];
    const api = stubFetch({ 'GET /api/v1/fleet': () => fleet });
    const { result } = renderHook(() => useFleetData());
    await waitFor(() => expect(result.current[0]).toHaveLength(1));
    fleet = [fleetPrinter(1), fleetPrinter(3)];

    const frame = { id: 3, printer_type: 'elegoo_centauri', connected: true, state: 'IDLE', progress: 0, temperatures: {} };
    act(() => sock()!.send({ type: 'printer_state', data: frame }));
    act(() => sock()!.send({ type: 'printer_state', data: frame }));

    await waitFor(() => expect(result.current[0].map(p => p.id)).toEqual(['1', '3']));
    expect(result.current[0][1]!.name).toBe('P3');
    expect(api.to('GET', '/api/v1/fleet')).toHaveLength(2);                                   // one refetch, not one per frame
  });

  it('reloads the fleet after a reconnect and closes its socket on unmount', async () => {
    const timers = watchTimers();
    let fleet = [fleetPrinter(1)];
    const api = stubFetch({ 'GET /api/v1/fleet': () => fleet });
    const { result, unmount } = renderHook(() => useFleetData());
    await waitFor(() => expect(result.current[0]).toHaveLength(1));
    fleet = [fleetPrinter(1, { state: 'RUNNING' })];

    await reconnect(timers);

    await waitFor(() => expect(result.current[0][0]!.status).toBe('printing'));
    expect(api.to('GET', '/api/v1/fleet')).toHaveLength(2);
    const live = sock();
    unmount();
    expect(live!.closed).toBe(true);
  });
});

describe('useOrders', () => {
  const order = (id: number, progress: number) => ({ id, title: `O${id}`, progress });

  it('refetches when a job or queue update arrives, but not for other frames', async () => {
    let orders = [order(1, 0)];
    const api = stubFetch({ 'GET /api/v1/orders': () => orders });
    const { result } = renderHook(() => useOrders());
    await waitFor(() => expect(result.current.orders).toHaveLength(1));
    orders = [order(1, 0.5)];

    act(() => sock()!.send({ type: 'printer_state', data: {} }));
    act(() => sock()!.send('garbage'));
    expect(api.to('GET', '/api/v1/orders')).toHaveLength(1);
    act(() => sock()!.send({ type: 'job_update', data: {} }));

    await waitFor(() => expect((result.current.orders[0] as unknown as { progress: number }).progress).toBe(0.5));
    orders = [order(1, 1)];
    act(() => sock()!.send({ type: 'queue_update', data: [] }));
    await waitFor(() => expect((result.current.orders[0] as unknown as { progress: number }).progress).toBe(1));
  });

  it('reloads orders after a reconnect and stops listening after unmount', async () => {
    const timers = watchTimers();
    let orders = [order(1, 0)];
    const api = stubFetch({ 'GET /api/v1/orders': () => orders });
    const { result, unmount } = renderHook(() => useOrders());
    await waitFor(() => expect(result.current.orders).toHaveLength(1));
    orders = [order(1, 0), order(2, 0)];

    await reconnect(timers);

    await waitFor(() => expect(result.current.orders).toHaveLength(2));
    expect(api.to('GET', '/api/v1/orders')).toHaveLength(2);
    const live = sock();
    unmount();
    expect(live!.closed).toBe(true);
  });
});

describe('useFilePlates', () => {
  it('asks again for a file whose plates failed to load, and hands out new getters only when plates arrive', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    let fail = true;
    const { to } = stubFetch({ 'GET /api/v1/files/901/plates': () => (fail ? new Reply(500) : { filename: 'a.3mf', plates: [{ plate_number: 1 }] }),
      'GET /api/v1/files/902/plates': { filename: 'b.3mf', plates: [] } });
    const { result, rerender } = renderHook(({ ids }: { ids: number[] }) => useFilePlates(ids.map(asFileId)), { initialProps: { ids: [901] } });
    await waitFor(() => expect(console.error).toHaveBeenCalled());
    const before = result.current;
    rerender({ ids: [901] });
    expect(result.current).toBe(before);

    fail = false;
    rerender({ ids: [901, 902] });
    await waitFor(() => expect(result.current.getFileName(asFileId(901))).toBe('a.3mf'));
    expect(result.current.getPlate(asFileId(901), 1)).toEqual({ plate_number: 1 });
    expect(to('GET', '/api/v1/files/901/plates')).toHaveLength(2);
    expect(result.current).not.toBe(before);
  });
});

describe('getQueueConfig', () => {
  it('is one request however many ask at once, but never joins a read that a save may have overtaken', async () => {
    let interval = 5;
    let hold: Promise<void> | null = null;
    const { to } = stubFetch({
      'GET /api/v1/settings/queue': async () => { const read = interval; await hold; return { check_interval_minutes: read }; },
      'PUT /api/v1/settings/queue': (c: { body: { check_interval_minutes: number } }) => { interval = c.body.check_interval_minutes; return {}; } });
    await Promise.all([getQueueConfig(), getQueueConfig(), getQueueConfig()]);
    expect(to('GET', '/api/v1/settings/queue')).toHaveLength(1);

    let answerEarly = () => {};
    hold = new Promise<void>(r => { answerEarly = r; });
    const early = getQueueConfig();                                    // read before the save, answered after it
    await saveQueueConfig({ check_interval_minutes: 9 });
    hold = null;
    expect((await getQueueConfig()).check_interval_minutes).toBe(9);
    answerEarly();
    expect((await early).check_interval_minutes).toBe(5);
    expect(to('GET', '/api/v1/settings/queue')).toHaveLength(3);
  });
});

describe('fewer requests and renders', () => {
  it('a burst of job updates is one orders refetch', async () => {
    const api = stubFetch({ 'GET /api/v1/orders': [] });
    renderHook(() => useOrders());
    await waitFor(() => expect(api.to('GET', '/api/v1/orders')).toHaveLength(1));
    const timers = watchTimers();
    act(() => { for (let i = 0; i < 5; i++) sock()!.send({ type: 'job_update', data: { id: i } }); });
    const due = timers.mock.calls.filter(([, ms]) => ms === 500);
    expect(due).toHaveLength(1);
    act(() => (due[0]![0] as () => void)());
    await waitFor(() => expect(api.to('GET', '/api/v1/orders')).toHaveLength(2));
  });

  it('useFleetData hands out the same list until the fleet changes', async () => {
    stubFetch({ 'GET /api/v1/fleet': [{ id: 1, name: 'A', printer_type: 'bambu', connected: true, loaded_filaments: [] }] });
    const { result, rerender } = renderHook(() => useFleetData());
    await waitFor(() => expect(result.current[0]).toHaveLength(1));
    const before = result.current[0];
    rerender();
    expect(result.current[0]).toBe(before);
  });
});
