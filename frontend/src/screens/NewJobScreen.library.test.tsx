import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { NewJobScreen } from './NewJobScreen';

const FILES = [{ id: 7, original_filename: 'lib_part.3mf', relative_path: 'Job Uploads/lib_part.3mf',
  folder: '/Job Uploads', size_bytes: 1000, plate_count: 1, uploaded_at: 't', missing: false, tags: [], thumbnail_url: null }];
const LOST = { ...FILES[0]!, id: 8, original_filename: 'gone.3mf', missing: true };

beforeEach(() => {
  vi.restoreAllMocks();
  vi.stubGlobal('fetch', vi.fn((url: string) => {
    if (url.startsWith('/api/v1/files/7/plates')) return Promise.resolve(new Response(JSON.stringify(
      [{ plate_number: 1, thumbnail_path: null, estimated_time: 0, filament_g: 0 }]), { status: 200 }));
    if (url.startsWith('/api/v1/files')) return Promise.resolve(new Response(JSON.stringify([...FILES, LOST]), { status: 200 }));
    if (url.startsWith('/api/v1/printers')) return Promise.resolve(new Response('[]', { status: 200 }));
    return Promise.resolve(new Response('[]', { status: 200 }));
  }));
});

describe('NewJob library picker', () => {
  it('offers a Pick from library option that lists library files', async () => {
    render(<MemoryRouter><NewJobScreen /></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', { name: /Pick from library/i }));
    await waitFor(() => expect(screen.getByText('lib_part.3mf')).toBeInTheDocument());
    expect(screen.queryByText('gone.3mf')).toBeNull();                          // lost: there is nothing to print
  });

  it('says so when it is opened with a lost file, instead of failing on its plates', async () => {
    render(<MemoryRouter initialEntries={[{ pathname: '/queue/new', state: { libraryFileId: 8 } }]}><NewJobScreen /></MemoryRouter>);
    expect(await screen.findByText(/gone\.3mf is lost: it is not on the disk any more/)).toBeInTheDocument();
  });
});
