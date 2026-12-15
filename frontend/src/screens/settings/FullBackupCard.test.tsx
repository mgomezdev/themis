import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { FullBackupCard } from './FullBackupCard';
import { jsonBodyOf } from '../../test/requestBody';

const BASE: Record<string, unknown> = {
  enabled: false, interval_hours: 24, keep: 7, folder: null, effective_folder: '/data/backups', include_library: true,
  max_file_mb: 0, last_run_at: null, last_error: null, backups: [], pending_restore: null,
};

function stub(state: Record<string, unknown> = {}) {
  let current: Record<string, unknown> = { ...BASE, ...state };
  const calls: Array<[string, RequestInit | undefined]> = [];
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
    calls.push([url, init]);
    if (url === '/api/v1/backups/config') current = { ...current, ...jsonBodyOf(init) };
    if (url === '/api/v1/backups/restore' && init?.method === 'POST') {
      current = { ...current, pending_restore: { format: 1, schema_version: 95, created_at: '2026-12-01T00:00:00Z', include_library: true,
                                                 include_credentials: false, max_file_mb: 0, files: 3, skipped: [] } };
      return Promise.resolve(new Response(JSON.stringify({ manifest: current.pending_restore, restart_required: true }), { status: 200 }));
    }
    if (url === '/api/v1/backups/restore' && init?.method === 'DELETE') {
      current = { ...current, pending_restore: null };
      return Promise.resolve(new Response(null, { status: 204 }));
    }
    return Promise.resolve(new Response(JSON.stringify(current), { status: 200 }));
  }));
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

describe('FullBackupCard (BIZ-415)', () => {
  it('turns on scheduled backups and saves the retention count', async () => {
    const calls = stub();
    render(<FullBackupCard />);
    fireEvent.click(await screen.findByRole('switch', { name: 'Scheduled backups' }));
    const keep = await screen.findByLabelText('Backups to keep');
    fireEvent.change(keep, { target: { value: '3' } });
    fireEvent.blur(keep);
    await waitFor(() => {
      const puts = calls.filter(([u, i]) => u === '/api/v1/backups/config' && i?.method === 'PUT').map(([, i]) => jsonBodyOf(i));
      expect(puts).toEqual([{ enabled: true }, { keep: 3 }]);
    });
  });

  it('stages a restore and can cancel it', async () => {
    const calls = stub();
    render(<FullBackupCard />);
    const input = await screen.findByLabelText('Restore a backup');
    fireEvent.change(input, { target: { files: [new File(['zip'], 'b.zip', { type: 'application/zip' })] } });
    expect(await screen.findByText(/restart Themis to restore it/)).toBeTruthy();
    expect(await screen.findByTestId('pending-restore')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByTestId('pending-restore')).toBeNull());
    expect(calls.some(([u, i]) => u === '/api/v1/backups/restore' && i?.method === 'DELETE')).toBe(true);
  });

  it('downloads with the chosen options', async () => {
    const calls = stub({ include_library: false });
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: vi.fn(() => 'blob:x'), revokeObjectURL: vi.fn() }));
    render(<FullBackupCard />);
    fireEvent.click(await screen.findByRole('button', { name: 'Download full backup' }));
    await waitFor(() => expect(calls.some(([u]) => u.startsWith('/api/v1/backups/archive?'))).toBe(true));
    const url = calls.find(([u]) => u.startsWith('/api/v1/backups/archive?'))![0];
    expect(url).toContain('include_library=false');
    expect(url).not.toContain('include_credentials');
    expect(screen.queryByLabelText('Include credentials')).toBeNull();
  });

  it('warns about a stored archive an older Themis made with credentials, and only that one', async () => {
    stub({ backups: [
      { name: 'themis-backup-old.zip', size: 1024, created_at: '2026-11-01T00:00:00Z', holds_credentials: true },
      { name: 'themis-backup-new.zip', size: 1024, created_at: '2026-12-01T00:00:00Z', holds_credentials: false },
    ] });
    render(<FullBackupCard />);
    const warnings = await screen.findAllByTestId('holds-credentials');
    expect(warnings).toHaveLength(1);
    expect(warnings[0]!.parentElement?.textContent).toContain('themis-backup-old.zip');
  });
});
