import { describe, it, expect, vi, afterEach } from 'vitest';
import { thumbSrcs } from '../test/printerThumbs';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { JobDispatchExplainer, PrinterDispatchExplainer } from './DispatchExplainer';
import { asJobId, asPrinterId } from '../api/ids';

function stub(body: unknown) {
  const m = vi.fn((_url: string) => Promise.resolve(new Response(JSON.stringify(body), { status: 200 })));
  vi.stubGlobal('fetch', m);
  return m;
}

afterEach(() => vi.unstubAllGlobals());

describe('JobDispatchExplainer (BIZ-411)', () => {
  it('lists each printer with its verdict and the job-level reason', async () => {
    const m = stub({
      job_id: 7, status: 'queued', job_reason: 'Its project isn\'t queued yet',
      printers: [
        { printer_id: 1, printer_name: 'Atlas', eligible: true, reason: null, rule: null, level: null },
        { printer_id: 2, printer_name: 'Boreas', eligible: false, reason: 'Bed too small', rule: 'bed', level: 'job' },
      ],
    });
    render(<JobDispatchExplainer jobId={asJobId(7)} />);
    expect(await screen.findByText('Bed too small')).toBeTruthy();
    expect(screen.getByText('✓ eligible')).toBeTruthy();
    expect(thumbSrcs()).toEqual(['/api/v1/printers/1/image', '/api/v1/printers/2/image']);
    expect(screen.getByText("Its project isn't queued yet")).toBeTruthy();
    expect(m.mock.calls[0]![0]).toBe('/api/v1/jobs/7/dispatch');
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await waitFor(() => expect(m).toHaveBeenCalledTimes(2));
  });
});

describe('PrinterDispatchExplainer (BIZ-411)', () => {
  it('names the next job when the printer takes work', async () => {
    stub({
      printer_id: 3, printer_name: 'Atlas', eligible: true, reason: null, rule: null, next_job_id: 9,
      jobs: [
        { job_id: 8, name: 'a.3mf · plate 1', eligible: false, reason: 'Left for a printer the job prefers', rule: 'preference', level: 'job' },
        { job_id: 9, name: 'b.3mf · plate 2', eligible: true, reason: null, rule: null, level: null },
      ],
    });
    render(<PrinterDispatchExplainer printerId={asPrinterId(3)} />);
    expect(await screen.findByText('b.3mf · plate 2', { selector: 'b' })).toBeTruthy();
    expect(screen.getByText('Left for a printer the job prefers')).toBeTruthy();
  });

  it('says why a printer takes no work', async () => {
    stub({ printer_id: 3, printer_name: 'Atlas', eligible: false, reason: 'Waiting for power slot', rule: 'power', next_job_id: null, jobs: [] });
    render(<PrinterDispatchExplainer printerId={asPrinterId(3)} />);
    expect(await screen.findByText('Waiting for power slot')).toBeTruthy();
    expect(screen.getByText(/Takes no queue work/)).toBeTruthy();
  });
});
