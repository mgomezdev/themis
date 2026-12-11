import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { PowerBudgetSettings } from './PowerBudgetSettings';
import { jsonBodyOf } from '../../test/requestBody';

const CFG = { max_heating_printers: 0, max_heating_watts: 0, heating_timeout_minutes: 15 };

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

describe('PowerBudgetSettings (BIZ-412)', () => {
  it('saves the printer limit on blur and then offers the heat-up timeout', async () => {
    const m = stub();
    render(<PowerBudgetSettings />);
    const count = await screen.findByLabelText('Printers heating at once');
    expect(screen.queryByLabelText('Heat-up ends after')).toBeNull();     // no budget, no timeout to set
    fireEvent.change(count, { target: { value: '2' } });
    fireEvent.blur(count);
    await waitFor(() => expect(puts(m)).toContainEqual({ max_heating_printers: 2 }));
    const timeout = await screen.findByLabelText('Heat-up ends after');
    fireEvent.change(timeout, { target: { value: '0' } });
    fireEvent.blur(timeout);
    await waitFor(() => expect(puts(m)).toContainEqual({ heating_timeout_minutes: 1 }));     // clamped to the minimum
  });

  it('does not save an unchanged value', async () => {
    const m = stub();
    render(<PowerBudgetSettings />);
    fireEvent.blur(await screen.findByLabelText('Heating power budget'));
    expect(puts(m)).toEqual([]);
  });
});
