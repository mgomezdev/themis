import type { Page, Route } from '@playwright/test';

export interface Mocks { captured: { url: string; method: string; body: any }[]; }

const U1 = {
  id: 3, name: 'U1', printer_type: 'snapmaker_extended', connected: true, state: 'IDLE',
  machine_profile_override: null, machine_profile: 'Snapmaker U1 (0.4 nozzle)', machine_profile_reason: null, nozzle_variant: null,
  model_uuid: 'model-u1', model_label: 'Snapmaker U1', queue_on: true, enabled: true,
  awaiting_plate_clear: false, progress: 0, remaining_time: 0,
  temperatures: { nozzle: 27, bed: 25, extruders: [{index:0,temp:27},{index:1,temp:27},{index:2,temp:28},{index:3,temp:28}] },
  loaded_filaments: [
    { slot: 0, filament_id: null, name: 'PLA White', type: 'PLA', subtype: 'standard', manufacturer: null, color: '#ffffff', filament_profile: 'Generic PLA @System' },
    { slot: 1, filament_id: null, name: 'PETG Black', type: 'PETG', subtype: 'standard', manufacturer: null, color: '#000000', filament_profile: 'Generic PETG @System' },
    { slot: 2, filament_id: null, name: 'TPU Green', type: 'TPU', subtype: 'standard', manufacturer: null, color: '#00ff00', filament_profile: 'Generic TPU @System' },
    { slot: 3, filament_id: null, name: 'PLA Blue', type: 'PLA', subtype: 'standard', manufacturer: null, color: '#0000ff', filament_profile: 'Generic PLA @System' },
  ],
};
const MONO = {
  id: 1, name: 'Mono', printer_type: 'elegoo_centauri', connected: true, state: 'IDLE',
  machine_profile_override: null, machine_profile: 'Mono', machine_profile_reason: null, nozzle_variant: null,
  model_uuid: 'model-mono', model_label: 'Elegoo Mono', queue_on: true, enabled: true, awaiting_plate_clear: false,
  progress: 0, remaining_time: 0, temperatures: { nozzle: 25, bed: 25 }, loaded_filaments: [],
};
const PROFILES = { print_profiles: ['0.20mm Standard', '0.08 Extra Fine'], filament_profiles: ['Generic PLA @System', 'Generic PETG @System', 'Generic TPU @System'] };
const FILE = { id: 1, original_filename: 'multi.3mf', relative_path: 'multi.3mf', folder: '/', plate_count: 2, kind: '3mf',
  size_bytes: 0, uploaded_at: '2026-01-01T00:00:00Z', missing: false, tags: [], thumbnail_url: null,
  part_names: [], plate_thumbnails: [], sliced_version_count: 0, sliced_version: null };
const PLATES = [
  { plate_number: 1, estimated_time: 3600, filament_g: 12, thumbnail_path: null },
  { plate_number: 2, estimated_time: 1800, filament_g: 6, thumbnail_path: null },
];
const MODEL_FILAMENTS = [{ index: 1, color: '#F78E0E', type: 'PLA' }, { index: 2, color: '#003776', type: 'PLA' }];

type Json = (route: Route, body?: any) => Promise<void>;
const ok: Json = (route, body = {}) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });

export async function mockApi(page: Page, over: Partial<{
  printers: any[]; fleet: any[] | (() => any[]); profiles: any; files: any[]; plates: any[]; modelFilaments: any[]; jobDetails: any;
  /** GET /files/lost and GET /files/duplicates bodies (default: none). */
  lostFiles?: unknown[];
  duplicateFiles?: unknown[];
  /** GET /files/{id}/sliced-versions body (slicing cache), keyed by model file id. */
  slicedVersions: Record<number, any[]>;
  /** GET /files/{id}/plates per file id (default: `plates` for every file). */
  platesByFile: Record<number, any[]>;
  /** GET /queue body (a function so a test can make it change as the journey progresses). */
  queue: () => any[];
  /** GET /customers body (default: none, so New Job shows no customer select). */
  customers: any[];
  /** GET /plugins body (default: no plugin active). */
  plugins: any;
  /** Answer a mutating request (already recorded in `captured`); return undefined for the default `{id, status}` reply. */
  respond: (method: string, path: string, body: any) => any;
}> = {}): Promise<Mocks> {
  const printers = over.printers ?? [MONO, U1];
  const fleetOf = () => (typeof over.fleet === 'function' ? over.fleet() : over.fleet) ?? [MONO, U1];
  const profiles = over.profiles ?? PROFILES;
  const files = over.files ?? [FILE];
  const plates = over.plates ?? PLATES;
  const modelFilaments = over.modelFilaments ?? MODEL_FILAMENTS;
  const mocks: Mocks = { captured: [] };
  const FAKE_KEY = 'thm_e2e_fake_key';

  // Mock WebSocket for real-time updates (prevents hanging on ws connection).
  // Must use addInitScript so the mock is installed before the page scripts run
  // after navigation — evaluateHandle only runs in the pre-navigation context.
  // Also seed localStorage with a fake API key BEFORE the app loads, so AuthGate
  // finds a stored key on mount and renders children immediately.
  await page.addInitScript((key) => {
    window.localStorage.setItem('themis.apiKey', key);
    (window as any).WebSocket = class MockWebSocket {
      onmessage: ((e: MessageEvent) => void) | null = null;
      onopen: (() => void) | null = null;
      onclose: (() => void) | null = null;
      constructor(_url: string) {
        setTimeout(() => this.onopen?.(), 0);
      }
      send() {}
      close() {}
    };
  }, FAKE_KEY);

  await page.route('**/api/v1/**', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname.replace(/^\/api\/v1/, '');
    const method = req.method();

    // Session check (AuthGate/RoleSwitch): the seeded key is a staff key.
    if (path === '/auth/me') return ok(route, { local: false, role: 'staff', customer: null });

    if (method !== 'GET') {
      let body: any = null;
      try { body = req.postDataJSON(); } catch { /* no body */ }
      mocks.captured.push({ url: path, method, body });
      const answer = over.respond?.(method, path, body);
      return ok(route, answer !== undefined ? answer : { id: 123, status: 'queued' });
    }
    if (path === '/printers' || path === '/printers/') return ok(route, printers);
    if (path === '/printers/types') return ok(route, []);
    if (path === '/fleet') return ok(route, fleetOf());
    let m;
    if ((m = path.match(/^\/printers\/(\d+)\/profiles$/))) return ok(route, profiles);
    if ((m = path.match(/^\/printers\/(\d+)$/))) return ok(route, printers.find(p => p.id === +m[1]) ?? {});
    if (path === '/files') return ok(route, files);
    if (path === '/files/lost') return ok(route, over.lostFiles ?? []);
    if (path === '/files/duplicates') return ok(route, over.duplicateFiles ?? []);
    if (path === '/files/dirs') return ok(route, { name: 'All files', path: '', count: files.length, others: 0, children: {} });
    if (path === '/tags') return ok(route, []);
    if ((m = path.match(/^\/files\/(\d+)\/plates$/))) {
      const file = files.find(f => f.id === +m[1]) ?? files[0];
      return ok(route, { filename: file?.original_filename ?? '', plates: over.platesByFile?.[+m[1]] ?? plates });
    }
    if ((m = path.match(/^\/files\/(\d+)\/model-filaments$/))) return ok(route, modelFilaments);
    if ((m = path.match(/^\/files\/(\d+)\/sliced-versions$/))) return ok(route, over.slicedVersions?.[+m[1]] ?? []);
    if (/^\/files\/\d+\/links$/.test(path)) return ok(route, { prints: [], printed_by: [], completed_jobs: 0 });   // BIZ-392
    if (/^\/files\/\d+\/link-suggestions$/.test(path)) return ok(route, []);
    if (/^\/files\/(\d+\/parts|part-names)$/.test(path)) return ok(route, []);
    if (path === '/parts') return ok(route, []);
    // Inventory: no provider is active by default (so no spool pickers, scan button or status chip)
    if (path === '/plugins') return ok(route, over.plugins ?? { plugins: [], selections: {} });
    if (path === '/capabilities') return ok(route, { capabilities: [] });
    if (path === '/inventory/spools' || path === '/inventory/materials')
      return ok(route, { provider: 'none', stale: false, as_of: '2026-01-01T00:00:00Z', items: [] });
    if (path === '/inventory/pending-writes' || path === '/inventory/tracking') return ok(route, { provider: null, items: [] });
    if (path === '/inventory/sync-status') return ok(route, { provider: null, capabilities: [], enabled: false });
    if ((m = path.match(/^\/jobs\/(\d+)\/details$/)) || (m = path.match(/^\/jobs\/(\d+)$/)))
      return over.jobDetails ? ok(route, over.jobDetails) : ok(route, {});
    if (path === '/queue/config' || path === '/settings/queue') return ok(route, { check_interval_minutes: 5, slice_cache_use_latest_settings: true });
    if (path === '/queue') return ok(route, over.queue ? over.queue() : []);
    if (path === '/jobs' || path === '/jobs/history') return ok(route, []);
    if (path === '/orders' || path === '/projects' || path === '/projects/held-parts') return ok(route, []);
    if (path === '/customers') return ok(route, over.customers ?? []);                       // BIZ-423 New Job customer select
    if (path === '/machine-catalog') return ok(route, []);
    // A model's slicer profiles (BIZ-294): none mapped, and the provider offers no suggestions
    if (/^\/printer-models\/[^/]+\/slicer-profiles$/.test(path)) return ok(route, []);
    if (/^\/printer-models\/[^/]+\/slicer-profiles\/suggestions$/.test(path))
      return ok(route, { provider_plugin_id: null, available: false, candidates: [], variants: [], error: null });
    return ok(route, {});  // permissive default for any unlisted GET
  });
  return mocks;
}
