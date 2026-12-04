import { describe, it, expect, vi, beforeEach } from 'vitest';
import { jsonBodyOf } from '../test/requestBody';
import {
  uploadFile, getFilePlates, getPrinterProfiles, createJob,
  getQueue, cancelJob, reorderQueue, getEmbeddedSettings, updateJobConfigs,
} from './queue';
import { jsonResponse } from '../test/fetchStub';
import { asFileId, asJobId, asPrinterId } from './ids';

const mockFetch = vi.fn();
vi.stubGlobal('fetch', mockFetch);

function mockOk(body: unknown) {
  mockFetch.mockResolvedValueOnce(jsonResponse(body));
}

function mockErr(status: number, text: string) {
  mockFetch.mockResolvedValueOnce(new Response(text, { status, statusText: text }));
}

beforeEach(() => vi.clearAllMocks());

describe('uploadFile', () => {
  it('POSTs to /api/v1/files/upload and returns the uploaded file record', async () => {
    // Upload now returns the library file record (id/folder/plate_count), not a plates array.
    mockOk({ id: 1, original_filename: 'model.3mf', folder: '/Job Uploads', plate_count: 1 });

    const file = new File(['content'], 'model.3mf', { type: 'application/octet-stream' });
    const result = await uploadFile(file);

    expect(mockFetch).toHaveBeenCalledWith('/api/v1/files/upload', expect.objectContaining({ method: 'POST' }));
    expect(result.id).toBe(1);
    expect(result.plate_count).toBe(1);
  });

  it('throws on non-ok response', async () => {
    mockErr(422, 'Only .3mf files are accepted');
    const file = new File(['x'], 'model.stl');
    await expect(uploadFile(file)).rejects.toThrow('422');
  });
});

describe('getFilePlates', () => {
  it('fetches plates for a file', async () => {
    const plates = [{ plate_number: 1, estimated_time: 100, filament_g: 10, thumbnail_path: null }];
    mockOk({ filename: 'model.3mf', plates });
    const result = await getFilePlates(asFileId(5));
    expect(mockFetch).toHaveBeenCalledWith('/api/v1/files/5/plates', expect.any(Object));
    expect(result).toEqual(plates);
  });
});

describe('getPrinterProfiles', () => {
  it('fetches print and filament profiles', async () => {
    mockOk({ print_profiles: ['0.20mm Standard'], filament_profiles: ['Bambu PLA'] });
    const result = await getPrinterProfiles(asPrinterId(1));
    expect(mockFetch).toHaveBeenCalledWith('/api/v1/printers/1/profiles', expect.any(Object));
    expect(result.print_profiles).toContain('0.20mm Standard');
  });
});

describe('createJob', () => {
  it('POSTs to /api/v1/jobs', async () => {
    const job = { id: 1, uploaded_file_id: 1, plate_number: 1, order_id: null, assigned_printer_id: null, queue_position: 1, status: 'queued', overrides: null, block_reason: null, created_at: '', updated_at: '' };
    mockOk(job);
    const result = await createJob({
      uploaded_file_id: asFileId(1),
      plate_number: 1,
      printer_configs: [{ printer_id: asPrinterId(2), print_profile: '0.20mm', filament_profile: 'PLA' }],
    });
    expect(mockFetch).toHaveBeenCalledWith('/api/v1/jobs', expect.objectContaining({ method: 'POST' }));
    expect(result.id).toBe(1);
  });
});

describe('getQueue', () => {
  it('fetches active queue', async () => {
    mockOk([]);
    const result = await getQueue();
    expect(mockFetch).toHaveBeenCalledWith('/api/v1/queue', expect.any(Object));
    expect(Array.isArray(result)).toBe(true);
  });
});

describe('cancelJob', () => {
  it('POSTs to cancel endpoint', async () => {
    const job = { id: 3, uploaded_file_id: 1, plate_number: 1, order_id: null, assigned_printer_id: null, queue_position: null, status: 'cancelled', overrides: null, block_reason: null, created_at: '', updated_at: '' };
    mockOk(job);
    const result = await cancelJob(asJobId(3));
    expect(mockFetch).toHaveBeenCalledWith('/api/v1/jobs/3/cancel', expect.objectContaining({ method: 'POST' }));
    expect(result.status).toBe('cancelled');
  });
});

describe('reorderQueue', () => {
  it('PATCHes to reorder endpoint', async () => {
    mockOk([]);
    await reorderQueue([{ job_id: asJobId(1), queue_position: 3.0 }]);
    expect(mockFetch).toHaveBeenCalledWith('/api/v1/queue/reorder', expect.objectContaining({ method: 'PATCH' }));
  });
});

describe('getEmbeddedSettings', () => {
  it('fetches from /api/v1/files/{id}/embedded-settings', async () => {
    const settings = [{ key: 'fill_pattern', label: 'Fill pattern', value: 'grid' }];
    mockOk(settings);
    const result = await getEmbeddedSettings(asFileId(7));
    expect(mockFetch).toHaveBeenCalledWith('/api/v1/files/7/embedded-settings', expect.any(Object));
    expect(result).toEqual(settings);
  });
});

describe('createJob with overrides', () => {
  it('includes overrides in POST body', async () => {
    mockOk({ id: 42, status: 'queued', uploaded_file_id: 1, plate_number: 1,
             order_id: null, assigned_printer_id: null, queue_position: 1,
             overrides: { fill_pattern: 'grid' }, block_reason: null,
             created_at: '', updated_at: '' });
    await createJob({
      uploaded_file_id: asFileId(1), plate_number: 1,
      printer_configs: [{ printer_id: asPrinterId(1), print_profile: 'p' }],
      overrides: { fill_pattern: 'grid' },
    });
    const body = jsonBodyOf<{ overrides: unknown }>(mockFetch.mock.calls[0]![1] as RequestInit);
    expect(body.overrides).toEqual({ fill_pattern: 'grid' });
  });
});

describe('updateJobConfigs with overrides', () => {
  it('includes overrides in PATCH body', async () => {
    mockOk({ id: 1, status: 'queued', uploaded_file_id: 1, plate_number: 1,
             order_id: null, assigned_printer_id: null, queue_position: null,
             overrides: { layer_height: '0.15' }, block_reason: null,
             created_at: '', updated_at: '' });
    await updateJobConfigs(asJobId(1), [{ printer_id: asPrinterId(2), print_profile: 'p' }], { layer_height: '0.15' });
    const body = jsonBodyOf<{ overrides: unknown }>(mockFetch.mock.calls[0]![1] as RequestInit);
    expect(body.overrides).toEqual({ layer_height: '0.15' });
  });
});
