import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { PrinterHoldSettings } from './PrinterHoldSettings';
import { jsonBodyOf } from '../../test/requestBody';

const CFG = { hold_alarm_severity: 'error', hold_on_print_halt: false, hold_offline_minutes: 0, hold_on_external_use: true };

function stub() {
  const fetchMock = vi.fn((_url: string, init?: RequestInit) => {
    const body = init?.method === 'PUT' ? { ...CFG, ...jsonBodyOf(init) } : CFG;
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

const puts = (m: ReturnType<typeof stub>) => m.mock.calls.filter(c => c[1]?.method === 'PUT').map(c => jsonBodyOf(c[1]));

afterEach(() => vi.unstubAllGlobals());

describe('PrinterHoldSettings (BIZ-414)', () => {
  it('switches alarm holds off with "off" and saves the toggles', async () => {
    const m = stub();
    render(<PrinterHoldSettings />);
    const select = await screen.findByLabelText<HTMLSelectElement>('Hold a printer on an alarm');
    expect(select.value).toBe('error');
    fireEvent.change(select, { target: { value: 'off' } });
    await waitFor(() => expect(puts(m)).toContainEqual({ hold_alarm_severity: 'off' }));
    fireEvent.click(screen.getByRole('switch', { name: 'Hold a printer after a halted print' }));
    await waitFor(() => expect(puts(m)).toContainEqual({ hold_on_print_halt: true }));
    const minutes = screen.getByLabelText('Hold a printer offline for');
    fireEvent.change(minutes, { target: { value: '15' } });
    fireEvent.blur(minutes);
    await waitFor(() => expect(puts(m)).toContainEqual({ hold_offline_minutes: 15 }));
  });
});
