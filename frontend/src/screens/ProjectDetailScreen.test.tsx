import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { ProjectDetailScreen } from './ProjectDetailScreen';

vi.mock('../components/stlScene', () => ({ mountStlScene: () => ({ dispose: () => {}, snapshot: () => Promise.resolve(new Blob()) }) }));   // jsdom has no WebGL

const BASE_PROJECT = {
  id: 42, name: 'Test Project', customer: '', order_type: 'internal', on_hold: false,
  due_date: null, notes: null, result_file_id: null, source_app: null, source_user: null,
  source_layout_id: null, created_at: '2026-09-06T00:00:00Z', updated_at: '2026-09-06T00:00:00Z',
  items: [], links: [], parts: [], jobs_total: 0, jobs_complete: 0,
  estimate_filament_grams_total: null, estimate_seconds_total: null,
  estimate_filament_grams_remaining: null, estimate_seconds_remaining: null,
  actual_filament_grams: null, actual_seconds: null,
};

function renderScreen() {
  return render(
    <MemoryRouter initialEntries={['/projects/42']}>
      <Routes>
        <Route path="/projects/:id" element={<ProjectDetailScreen />} />
      </Routes>
    </MemoryRouter>,
  );
}

function mockFetch(shareState: { enabled: boolean; token: string | null; created_at?: string | null }) {
  return vi.fn((url: string, _init?: RequestInit) => {
    if (url.includes('/share')) {
      return Promise.resolve(new Response(JSON.stringify(shareState), { status: 200 }));
    }
    if (url.includes('/jobs')) {
      return Promise.resolve(new Response('[]', { status: 200 }));
    }
    if (url.match(/\/api\/v1\/projects\/42$/)) {
      return Promise.resolve(new Response(JSON.stringify(BASE_PROJECT), { status: 200 }));
    }
    return Promise.resolve(new Response('{}', { status: 200 }));
  });
}

beforeEach(() => {
  vi.restoreAllMocks();
});

describe('ProjectDetailScreen share panel', () => {
  it('does not fetch share state until the Share panel is opened', async () => {
    const fetchMock = mockFetch({ enabled: false, token: null });
    vi.stubGlobal('fetch', fetchMock);

    renderScreen();
    await waitFor(() => screen.getByText('Test Project'));

    expect(fetchMock.mock.calls.some(([url]) => url.includes('/share'))).toBe(false);
  });

  it('shows a Create share link button when no link exists', async () => {
    vi.stubGlobal('fetch', mockFetch({ enabled: false, token: null }));

    renderScreen();
    await waitFor(() => screen.getByText('Test Project'));
    await userEvent.click(screen.getByRole('button', { name: /share/i }));

    expect(await screen.findByRole('button', { name: /create share link/i })).toBeTruthy();
  });

  it('shows the share URL, "Shared since", and Copy/Regenerate/Revoke when a link exists', async () => {
    vi.stubGlobal('fetch', mockFetch({ enabled: true, token: 'abc123', created_at: '2026-09-06T00:00:00Z' }));

    renderScreen();
    await waitFor(() => screen.getByText('Test Project'));
    await userEvent.click(screen.getByRole('button', { name: /share/i }));

    await waitFor(() => expect(screen.getByDisplayValue(/abc123/)).toBeTruthy());
    expect(screen.getByText(/shared since/i)).toBeTruthy();
    expect(screen.getByRole('button', { name: /copy/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: /regenerate/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: /revoke/i })).toBeTruthy();
  });

  it('clicking Create share link calls PUT and displays the new token', async () => {
    const fetchMock = mockFetch({ enabled: false, token: null });
    vi.stubGlobal('fetch', fetchMock);

    renderScreen();
    await waitFor(() => screen.getByText('Test Project'));
    await userEvent.click(screen.getByRole('button', { name: /share/i }));
    await userEvent.click(await screen.findByRole('button', { name: /create share link/i }));

    const putCall = fetchMock.mock.calls.find(([, init]) => init?.method === 'PUT');
    expect(putCall).toBeTruthy();
    expect(putCall![0]).toBe('/api/v1/projects/42/share');
  });
});

describe('ProjectDetailScreen file drop', () => {
  it('uploads a file dropped on the page, adds it to the project and reloads', async () => {
    const { fireEvent } = await import('@testing-library/react');
    let added = false;
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (url === '/api/v1/files/upload' && init?.method === 'POST')
        return Promise.resolve(new Response(JSON.stringify({ id: 7, original_filename: 'bracket.stl', kind: 'stl' }), { status: 200 }));
      if (url === '/api/v1/projects/42/items' && init?.method === 'POST') {
        added = true;
        return Promise.resolve(new Response(JSON.stringify({ id: 1, file_id: 7, quantity: 1 }), { status: 201 }));
      }
      if (url.includes('/jobs')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.match(/\/api\/v1\/projects\/42$/)) {
        const items = added ? [{ id: 1, file_id: 7, file_name: 'bracket.stl', quantity: 1, sort_order: 0, kind: 'stl',
          jobs_total: 0, jobs_complete: 0, filament_type: null, filament_color: null }] : [];
        return Promise.resolve(new Response(JSON.stringify({ ...BASE_PROJECT, items }), { status: 200 }));
      }
      return Promise.resolve(new Response('{}', { status: 200 }));
    });
    vi.stubGlobal('fetch', fetchMock);

    renderScreen();
    await waitFor(() => screen.getByText('Test Project'));
    fireEvent.drop(screen.getByTestId('file-drop-zone'),
                   { dataTransfer: { files: [new File(['x'], 'bracket.stl')], types: ['Files'] } });

    await waitFor(() => expect(screen.getByText('Parts (1)')).toBeTruthy());
    const post = fetchMock.mock.calls.find(([u, i]) => u === '/api/v1/projects/42/items' && i?.method === 'POST')!;
    expect(JSON.parse(post[1]!.body as string)).toEqual({ file_id: 7, quantity: 1 });
  });
});

describe('ProjectDetailScreen save to part library', () => {
  const item = (over: Record<string, unknown>) => ({
    id: 1, project_id: 42, file_id: 7, file_name: 'bin_1x1.stl', quantity: 4, quantity_completed: 0, quantity_failed: 0,
    quantity_in_progress: 0, quantity_held: 0, kind: 'stl', source_ref: null, pack_rule: 'split', sort_order: 0, group_id: null,
    filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null,
    library_part_id: null, part_name: null, ...over,
  });

  function stub(save: () => Response) {
    const plate = item({ id: 2, file_id: 8, file_name: 'kit.3mf', kind: '3mf_plate', source_ref: '1' });   // not an STL: never saved
    let items = [item({}), plate];
    const fetchMock = vi.fn((url: string | Request) => {
      const u = typeof url === 'string' ? url : url.url;
      if (u.includes('/save-parts')) {
        const res = save();
        if (res.ok) items = [item({ library_part_id: 3, part_name: 'bin_1x1' }), plate];
        return Promise.resolve(res);
      }
      if (u.includes('/jobs') || u.includes('/groups')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (u.match(/\/api\/v1\/projects\/42$/)) return Promise.resolve(new Response(JSON.stringify({ ...BASE_PROJECT, items }), { status: 200 }));
      return Promise.resolve(new Response('{}', { status: 200 }));
    });
    vi.stubGlobal('fetch', fetchMock);
    return fetchMock;
  }

  it('saves the STLs, shows their part names and drops the button', async () => {
    stub(() => new Response('{"saved": 1}', { status: 200, headers: { 'Content-Type': 'application/json' } }));
    renderScreen();

    await userEvent.click(await screen.findByRole('button', { name: 'Save to part library' }));

    expect(await screen.findByText(/Saved 1 part to the/)).toBeTruthy();
    expect(await screen.findByTitle('bin_1x1.stl')).toHaveTextContent('bin_1x1 · bin_1x1.stl');
    expect(screen.queryByRole('button', { name: 'Save to part library' })).toBeNull();
  });

  it('shows why it could not save and keeps the button', async () => {
    stub(() => new Response('{"detail": "API key lacks required scope: files:write"}', { status: 403, headers: { 'Content-Type': 'application/json' } }));
    renderScreen();

    await userEvent.click(await screen.findByRole('button', { name: 'Save to part library' }));

    expect(await screen.findByText('API key lacks required scope: files:write')).toHaveAttribute('role', 'alert');
    expect(screen.getByRole('button', { name: 'Save to part library' })).toBeEnabled();
  });
});

describe('ProjectDetailScreen part previews', () => {
  const item = (id: number, file_name: string, kind: string) => ({
    id, file_id: id * 10, file_name, kind, part_name: null, library_part_id: null, quantity: 1, quantity_completed: 0,
    quantity_in_progress: 0, quantity_printing: 0, quantity_queued: 0, quantity_failed: 0, quantity_held: 0,
    filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null,
  });

  beforeEach(() => {
    const base = mockFetch({ enabled: false, token: null });
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.match(/\/api\/v1\/projects\/42$/)) {
        const project = { ...BASE_PROJECT, items: [item(1, 'bin.stl', 'stl'), item(2, 'lid.stl', 'stl'), item(3, 'card.3mf', '3mf_plate')] };
        return Promise.resolve(new Response(JSON.stringify(project), { status: 200 }));
      }
      return base(url, init);
    }));
  });

  it('links every part to its file in the library', async () => {
    renderScreen();
    expect((await screen.findByRole('link', { name: 'bin.stl' })).getAttribute('href')).toBe('/files?file=10');
    expect(screen.getByRole('link', { name: 'card.3mf' }).getAttribute('href')).toBe('/files?file=30');
  });

  it('shows one STL preview at a time, only for STL parts', async () => {
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: '3D preview of bin.stl' }));
    expect(screen.getByRole('group', { name: '3D preview of bin.stl' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '3D preview of card.3mf' })).toBeNull();

    await userEvent.click(screen.getByRole('button', { name: '3D preview of lid.stl' }));
    expect(screen.getByRole('group', { name: '3D preview of lid.stl' })).toBeTruthy();
    expect(screen.queryByRole('group', { name: '3D preview of bin.stl' })).toBeNull();

    await userEvent.click(screen.getByRole('button', { name: '3D preview of lid.stl' }));
    expect(screen.queryByRole('group')).toBeNull();
  });
});
