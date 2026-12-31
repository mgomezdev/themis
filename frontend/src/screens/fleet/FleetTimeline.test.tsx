import { describe, it, expect, vi, afterEach } from 'vitest';
import { thumbSrcs } from '../../test/printerThumbs';
import { render, screen, waitFor, fireEvent, act } from '@testing-library/react';
import { stubFetch, Reply } from '../../test/fetchStub';

const live = vi.hoisted(() => ({ onMessage: null as null | ((e: MessageEvent) => void) }));
vi.mock('../../api/client', async importOriginal => ({
  ...(await importOriginal<typeof import('../../api/client')>()),
  openLiveSocket: (onMessage: (e: MessageEvent) => void) => { live.onMessage = onMessage; return () => {}; },
}));

import type { Printer } from '../../data/types';
import { FleetTimeline } from './FleetTimeline';
import { gridLines, HOUR_PX, ticks } from './forecastLayout';

const item = (id: number, over: object = {}) => ({ job_id: id, name: `job${id}.3mf · plate 1`, status: 'queued',
  start: '2026-12-01T07:00:00+00:00', end: '2026-12-01T08:00:00+00:00', estimated: false, draggable: true, planned: false, ...over });
const FORECAST = {
  generated_at: '2026-12-01T07:00:00+00:00', horizon_end: '2026-12-03T07:00:00+00:00',
  lanes: [
    { printer_id: 1, name: 'Atlas', online: true, items: [item(10, { status: 'printing', draggable: false }), item(11, { estimated: true })],
      unavailable: [] },
    { printer_id: 2, name: 'Boreas', online: false, items: [],
      unavailable: [{ start: '2026-12-01T18:00:00+00:00', end: '2026-12-02T08:00:00+00:00', reason: 'Off schedule: Day' }] },
  ],
  unplaced: [{ job_id: 12, name: 'job12.3mf · plate 1', reason: 'No printer that can take it is available' }],
};

const fleetEntry = (id: number, status: Printer['status']) => ({ id: String(id), status }) as Printer;

afterEach(() => vi.restoreAllMocks());

function drag(jobId: number, toPrinter: number) {
  const dataTransfer = { setData: vi.fn(), getData: vi.fn() };
  fireEvent.dragStart(screen.getByTestId(`item-${jobId}`), { dataTransfer });
  fireEvent.dragOver(screen.getByTestId(`lane-${toPrinter}`), { dataTransfer });
  fireEvent.drop(screen.getByTestId(`lane-${toPrinter}`), { dataTransfer });
}

describe('FleetTimeline (BIZ-397)', () => {
  it('shows a lane per printer with its jobs, unavailable time and the jobs it could not place', async () => {
    stubFetch({ 'GET /api/v1/fleet/forecast': FORECAST });
    render(<FleetTimeline printers={[]} />);
    expect(await screen.findByText('Atlas')).toBeTruthy();
    expect(screen.getByText('offline')).toBeTruthy();
    expect(screen.getByLabelText('Unavailable: Off schedule: Day')).toBeTruthy();
    expect(screen.getByTestId('item-10').getAttribute('draggable')).toBe('false');     // printing: can't move
    expect(screen.getByTestId('item-11').getAttribute('draggable')).toBe('true');
    expect(screen.getByTestId('item-11').textContent).toContain('~');                   // no estimate
    expect(screen.getByText(/Not on the timeline: job12/)).toBeTruthy();
  });

  it('shows a print started outside Themis, which has no job and cannot be moved', async () => {
    const outside = { ...item(0, { name: 'benchy.gcode', status: 'printing', draggable: false }), job_id: null };
    stubFetch({ 'GET /api/v1/fleet/forecast': { ...FORECAST, lanes: [FORECAST.lanes[0], { ...FORECAST.lanes[1], items: [outside] }] } });
    render(<FleetTimeline printers={[]} />);
    const bar = await screen.findByTestId('outside-2');
    expect(bar.textContent).toBe('benchy.gcode');
    expect(bar.style.width).toBe(`${HOUR_PX}px`);                                       // 07:00-08:00
    expect(bar.title).toContain('printing, not a Themis job');
    expect(bar.getAttribute('draggable')).toBe('false');
  });

  it('shows each printer\'s picture in its lane, moving by the printer\'s live status, not its job\'s', async () => {
    stubFetch({ 'GET /api/v1/fleet/forecast': FORECAST });                              // Atlas (1) has a printing job, Boreas (2) none
    const { rerender } = render(<FleetTimeline printers={[fleetEntry(1, 'printing'), fleetEntry(2, 'idle')]} />);
    await screen.findByText('Atlas');
    expect(thumbSrcs()).toEqual(['/api/v1/printers/1/image?animated=true', '/api/v1/printers/2/image']);
    rerender(<FleetTimeline printers={[fleetEntry(1, 'paused'), fleetEntry(2, 'printing')]} />);
    expect(thumbSrcs()).toEqual(['/api/v1/printers/1/image', '/api/v1/printers/2/image?animated=true']);
  });

  it('dropping a job on another lane plans it there and reloads', async () => {
    const api = stubFetch({ 'GET /api/v1/fleet/forecast': FORECAST, 'PUT /api/v1/jobs/11/planned-printer': { id: 11 } });
    render(<FleetTimeline printers={[]} />);
    await screen.findByText('Atlas');
    drag(11, 2);
    await waitFor(() => expect(api.to('PUT', '/api/v1/jobs/11/planned-printer')[0]?.body).toEqual({ printer_id: 2 }));
    await waitFor(() => expect(api.to('GET', '/api/v1/fleet/forecast')).toHaveLength(2));
  });

  it('clicking the pin of a planned job clears its plan and reloads', async () => {
    const planned = { ...FORECAST, lanes: [{ ...FORECAST.lanes[0], items: [item(11, { planned: true })] }, FORECAST.lanes[1]] };
    const api = stubFetch({ 'GET /api/v1/fleet/forecast': planned, 'PUT /api/v1/jobs/11/planned-printer': { id: 11 } });
    render(<FleetTimeline printers={[]} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Clear the plan for job11.3mf · plate 1' }));
    await waitFor(() => expect(api.to('PUT', '/api/v1/jobs/11/planned-printer')[0]?.body).toEqual({ printer_id: null }));
    await waitFor(() => expect(api.to('GET', '/api/v1/fleet/forecast')).toHaveLength(2));
  });

  it('shows the reason when clearing the plan is refused', async () => {
    const planned = { ...FORECAST, lanes: [{ ...FORECAST.lanes[0], items: [item(11, { planned: true })] }, FORECAST.lanes[1]] };
    stubFetch({ 'GET /api/v1/fleet/forecast': planned,
      'PUT /api/v1/jobs/11/planned-printer': new Reply(409, { detail: 'Job 11 is already printing' }) });
    render(<FleetTimeline printers={[]} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Clear the plan for job11.3mf · plate 1' }));
    expect((await screen.findByRole('alert')).textContent).toContain("Can't clear the plan: Job 11 is already printing");
  });

  it('a planned job that is no longer movable has no clear button', async () => {
    const planned = { ...FORECAST, lanes: [{ ...FORECAST.lanes[0], items: [item(11, { planned: true, draggable: false })] }, FORECAST.lanes[1]] };
    stubFetch({ 'GET /api/v1/fleet/forecast': planned });
    render(<FleetTimeline printers={[]} />);
    expect((await screen.findByTestId('item-11')).textContent).toContain('📌');
    expect(screen.queryByRole('button', { name: /Clear the plan/ })).toBeNull();
  });

  it('shows the reason when the printer refuses the job', async () => {
    stubFetch({ 'GET /api/v1/fleet/forecast': FORECAST,
      'PUT /api/v1/jobs/11/planned-printer': new Reply(422, { detail: "Boreas isn't one of this job's printers (model or compatibility)" }) });
    render(<FleetTimeline printers={[]} />);
    await screen.findByText('Atlas');
    drag(11, 2);
    expect((await screen.findByRole('alert')).textContent).toBe("Can't move it there: Boreas isn't one of this job's printers (model or compatibility)");
  });

  it('a printing job cannot be dropped anywhere', async () => {
    const api = stubFetch({ 'GET /api/v1/fleet/forecast': FORECAST });
    render(<FleetTimeline printers={[]} />);
    await screen.findByText('Atlas');
    drag(10, 2);
    await act(async () => {});
    expect(api.to('PUT', '/api/v1/jobs/10/planned-printer')).toHaveLength(0);
  });

  it('refetches when the queue changes', async () => {
    const timeout = vi.spyOn(globalThis, 'setTimeout');
    const api = stubFetch({ 'GET /api/v1/fleet/forecast': FORECAST });
    render(<FleetTimeline printers={[]} />);
    await screen.findByText('Atlas');
    act(() => live.onMessage?.(new MessageEvent('message', { data: JSON.stringify({ type: 'queue_update', data: [] }) })));
    const debounce = timeout.mock.calls.find(([, ms]) => ms === 500);
    expect(debounce).toBeTruthy();
    act(() => (debounce![0] as () => void)());
    await waitFor(() => expect(api.to('GET', '/api/v1/fleet/forecast')).toHaveLength(2));
  });
});

describe('timeline time marks', () => {
  it('marks whole hours and half hours at their place on the time axis', () => {
    const origin = Date.parse('2026-12-01T07:10:00Z');
    expect(gridLines(origin, 2)).toEqual([
      [HOUR_PX / 3, false],        // 07:30
      [HOUR_PX * 5 / 6, true],     // 08:00
      [HOUR_PX * 4 / 3, false],    // 08:30
      [HOUR_PX * 11 / 6, true],    // 09:00
    ]);
    expect(gridLines(origin, 2).filter(([, hour]) => hour).map(([x]) => x)).toEqual(ticks(origin, 2).map(([x]) => x));
  });

  it('draws a line per mark, classed so the hour ones are stronger', async () => {
    stubFetch({ 'GET /api/v1/fleet/forecast': FORECAST });
    const { container } = render(<FleetTimeline printers={[]} />);
    await screen.findByText('Atlas');
    const lines = [...container.querySelectorAll('.timeline-marks line')]
      .map(l => [l.getAttribute('class'), Number(l.getAttribute('x1')), Number(l.getAttribute('x2')), l.getAttribute('y1')]);
    expect(lines).toHaveLength(96);
    // the forecast starts at 07:00 UTC: an hour line at the origin, a half-hour one (below the labels) half an hour in
    expect(lines.slice(0, 3)).toEqual([
      ['hour', 0.5, 0.5, '0'],
      ['half', HOUR_PX / 2 + 0.5, HOUR_PX / 2 + 0.5, '20'],
      ['hour', HOUR_PX + 0.5, HOUR_PX + 0.5, '0'],
    ]);
  });
});
