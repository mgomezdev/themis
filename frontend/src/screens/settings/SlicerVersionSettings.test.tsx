import { describe, it, expect, vi, afterEach } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { SlicerVersionSettings } from './SlicerVersionSettings';

const PROVIDER = { provider_id: 'laminus', supported: true, default: '2.5.1', versions: ['2.5.1', '2.2.0'], error: null };
const pin = (id: number, name: string, version: string, behind: boolean, installed: boolean | null) => ({
  printer_id: id, printer_name: name, provider_id: 'laminus', pinned_version: version, default_version: '2.5.1', behind, installed,
});

function stub(body: object, status = 200) {
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response(JSON.stringify(body), { status }))));
}

afterEach(() => vi.unstubAllGlobals());

describe('SlicerVersionSettings (BIZ-416)', () => {
  it('lists pinned printers and flags the ones behind the default or not installed', async () => {
    stub({ providers: [PROVIDER], pinned: [pin(1, 'Atlas', '2.2.0', true, true), pin(2, 'Boreas', '2.5.1', false, true),
                                             pin(3, 'Ceto', '1.0.0', true, false)] });
    render(<SlicerVersionSettings />);
    expect(await screen.findByText('2 pinned printers are behind the default.')).toBeTruthy();
    expect(screen.getByTestId('pinned-1').textContent).toBe('Atlas: 2.2.0 — behind the default (2.5.1)');
    expect(screen.getByTestId('pinned-2').textContent).toBe('Boreas: 2.5.1');
    expect(screen.getByTestId('pinned-3').textContent).toContain('not installed');
    expect(screen.getByText(/default 2.5.1 · installed 2.5.1, 2.2.0/)).toBeTruthy();
  });

  it('says nothing is pinned when no printer has a pin', async () => {
    stub({ providers: [PROVIDER], pinned: [] });
    render(<SlicerVersionSettings />);
    expect(await screen.findByText(/No printer is pinned/)).toBeTruthy();
    expect(screen.queryByText(/behind the default/)).toBeNull();
  });

  it('renders nothing when no provider can pin and nothing is pinned', async () => {
    stub({ providers: [{ ...PROVIDER, supported: false, versions: [], default: null }], pinned: [] });
    const { container } = render(<SlicerVersionSettings />);
    await act(async () => {});
    await act(async () => {});
    expect(container.textContent).toBe('');
  });
});
