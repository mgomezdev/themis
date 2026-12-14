import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { NewJobScreen } from './NewJobScreen';
import { Reply, stubFetch } from '../test/fetchStub';
import { pickPrinter } from '../test/pickPrinter';

const PRINTER = {
  id: 1, name: 'Barnabus', printer_type: 'elegoo_centauri', model_uuid: 'model-ecc', model_label: 'Elegoo Centauri Carbon', connection_config: {}, awaiting_plate_clear: false,
  orca_printer_profiles: ['Elegoo Centauri Carbon'], machine_profile: 'Elegoo Centauri Carbon',
  enabled: true, connected: true, loaded_filaments: [],
};
const plate = (n: number) => ({ plate_number: n, estimated_time: 300, filament_g: 10, thumbnail_path: null });
const PROFILE = '0.20mm Standard @ECC';

function Where() { return <div data-testid="where">{useLocation().pathname}</div>; }
const where = () => screen.getByTestId('where').textContent;

function open(plates = [plate(1)], over: Record<string, unknown> = {}, entry = '/queue/new') {
  const api = stubFetch({
    'GET /api/v1/printers': [PRINTER],
    'GET /api/v1/projects': [],
    'GET /api/v1/files': [],
    'GET /api/v1/plugins': { plugins: [], selections: {} },
    'POST /api/v1/files/upload': { id: 42, original_filename: 'model.3mf' },
    'GET /api/v1/files/42/plates': { filename: 'model.3mf', plates },
    'GET /api/v1/files/42/model-filaments': [],
    'GET /api/v1/files/42/embedded-settings': [],
    'GET /api/v1/printers/1/profiles?file_id=42': { print_profiles: [PROFILE], filament_profiles: [] },
    'POST /api/v1/jobs/check-overrides': { has_embedded_settings: false, has_findings: false, setting_changes: [], slot_warning: null },
    'POST /api/v1/jobs': { id: 1, status: 'queued' },
    'GET /api/v1/settings/queue': { slice_cache_use_latest_settings: true },
    ...Object.fromEntries([1, 2, 3, 4].map(n => [`GET /api/v1/files/42/sliced-versions?plate=${n}`, []])),
    ...over,
  });
  render(
    <MemoryRouter initialEntries={[entry]}>
      <Where />
      <Routes>
        <Route path="/queue/new" element={<NewJobScreen />} />
        <Route path="/queue" element={<div>QUEUE PAGE</div>} />
      </Routes>
    </MemoryRouter>,
  );
  return api;
}

const fileInput = () => document.querySelector('input[type="file"]') as HTMLInputElement;
const addButton = () => screen.getByRole('button', { name: /add.*job/i });
async function upload(name = 'model.3mf', user: Pick<ReturnType<typeof userEvent.setup>, 'upload'> = userEvent) {
  await user.upload(fileInput(), new File(['x'], name));
}
/** Pick Barnabus and its print profile for whichever plate tab is showing. */
async function configureActivePlate() {
  await pickPrinter('Barnabus');
  await userEvent.selectOptions(await screen.findByTestId('print-profile-select'), PROFILE);
}
const jobPosts = (api: ReturnType<typeof stubFetch>) => api.to('POST', '/api/v1/jobs');

afterEach(() => vi.unstubAllGlobals());

describe('NewJobScreen - upload failures', () => {
  it('shows the server error and leaves the dropzone ready for another try', async () => {
    let attempts = 0;
    const api = open([plate(1)], {
      'POST /api/v1/files/upload': () => (++attempts === 1 ? new Reply(413, 'file too large') : { id: 42, original_filename: 'model.3mf' }),
    });

    await upload('big.3mf');
    expect(await screen.findByText('Upload failed: 413 file too large')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '+ Printer' })).toBeNull();
    expect(screen.getAllByText(/Drop a \.3mf, \.stl, \.gcode or \.gcode\.3mf file/i).length).toBeGreaterThan(0);

    await upload('model.3mf');

    expect(await screen.findByRole('button', { name: '+ Printer' })).toBeTruthy();
    expect(screen.queryByText(/Upload failed/)).toBeNull();          // the error goes away with the next attempt
    expect(api.to('POST', '/api/v1/files/upload')).toHaveLength(2);
  });

  it('rejects other file types before uploading anything', async () => {
    const api = open();

    await upload('notes.txt', userEvent.setup({ applyAccept: false }));

    expect(await screen.findByText('Only .3mf, .stl, .gcode and .gcode.3mf files are supported.')).toBeTruthy();
    expect(api.to('POST', '/api/v1/files/upload')).toEqual([]);
  });

  it('says so when the uploaded file\'s plates cannot be read', async () => {
    open([plate(1)], { 'GET /api/v1/files/42/plates': new Reply(422, 'not a valid 3mf') });

    await upload();

    expect(await screen.findByText('Upload failed: 422 not a valid 3mf')).toBeTruthy();
    expect(addButton().hasAttribute('disabled')).toBe(true);
  });
});

const project = (id: number, name: string, stage = 'queued') => ({ id, name, stage, customer: '', order_type: 'customer' });

describe('NewJobScreen - linking a project', () => {
  it('offers projects that can take jobs (not drafts) and sends the chosen one with the job', async () => {
    const api = open([plate(1)], {
      'GET /api/v1/projects': [project(1, 'Vela Robotics'), project(2, 'R&D oven', 'planning'), project(3, 'Idea', 'draft')],
    });
    await upload();
    await configureActivePlate();

    expect(await screen.findByText('Vela Robotics')).toBeTruthy();
    expect(screen.getByText('R&D oven')).toBeTruthy();
    expect(screen.queryByText('Idea')).toBeNull();                 // a draft project cannot have jobs yet
    await userEvent.click(screen.getByText('Vela Robotics'));
    await userEvent.click(addButton());

    await screen.findByText(/1 job added to queue/);
    expect(jobPosts(api)[0]!.body).toMatchObject({ project_id: 1 });
  });

  it('starts linked to the project in ?project=<id> (Add job from a project page)', async () => {
    const api = open([plate(1)], { 'GET /api/v1/projects': [project(7, 'Gate hinges')] }, '/queue/new?project=7');
    await upload();
    await configureActivePlate();

    await userEvent.click(addButton());

    await screen.findByText(/1 job added to queue/);
    expect(jobPosts(api)[0]!.body).toMatchObject({ project_id: 7 });
  });

  it('can clear the link and create a standalone job', async () => {
    const api = open([plate(1)], { 'GET /api/v1/projects': [project(7, 'Gate hinges')] }, '/queue/new?project=7');
    await upload();
    await configureActivePlate();

    await userEvent.click(await screen.findByText('None — standalone job'));
    await userEvent.click(addButton());

    await screen.findByText(/1 job added to queue/);
    expect(jobPosts(api)[0]!.body).toMatchObject({ project_id: null });
  });
});

describe('NewJobScreen - customer of a standalone job (BIZ-423)', () => {
  const CUSTOMERS = [{ id: 5, name: '', company: 'Vela Robotics', email: null, phone: '1', enabled: true, created_at: '',
                       notes: null, has_password: false, project_count: 0, active_project_count: 0, outstanding: 0, last_project_at: null }];

  it('sends the chosen customer with a job that has no project', async () => {
    const api = open([plate(1)], { 'GET /api/v1/customers': CUSTOMERS });
    await upload();
    await configureActivePlate();
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: 'Customer' }), '5');
    await userEvent.click(addButton());
    await screen.findByText(/1 job added to queue/);
    expect(jobPosts(api)[0]!.body).toMatchObject({ project_id: null, customer_id: 5 });
  });

  it('offers no customer once a project is linked: the project decides', async () => {
    const api = open([plate(1)], { 'GET /api/v1/customers': CUSTOMERS, 'GET /api/v1/projects': [project(7, 'Gate hinges')] },
                     '/queue/new?project=7');
    await upload();
    await configureActivePlate();
    expect(screen.queryByRole('combobox', { name: 'Customer' })).toBeNull();
    await userEvent.click(addButton());
    await screen.findByText(/1 job added to queue/);
    expect(jobPosts(api)[0]!.body).not.toHaveProperty('customer_id');
  });
});

describe('NewJobScreen - creating the job', () => {
  it('sends the plate, printer and profile, reports success, and offers the queue', async () => {
    const api = open();
    await upload();
    await configureActivePlate();

    await userEvent.click(addButton());

    expect(await screen.findByText(/1 job added to queue/)).toBeTruthy();
    expect(jobPosts(api).map(c => c.body)).toEqual([{
      uploaded_file_id: 42, plate_number: 1, project_id: null, overrides: null,
      printer_configs: [{
        printer_id: 1, print_profile: PROFILE, filament_profile: null, filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null, tool_index: null, filament_map: null,
      }],
      model_targets: [],
    }]);
    expect(screen.getAllByText(/Drop a \.3mf, \.stl, \.gcode or \.gcode\.3mf file/i).length).toBeGreaterThan(0);   // ready for the next file
    await userEvent.click(screen.getByRole('button', { name: 'view queue' }));
    expect(where()).toBe('/queue');
  });

  it('can target any printer of a model instead of a specific printer', async () => {
    const api = open();
    await upload();

    await pickPrinter('Any Elegoo Centauri Carbon');
    await userEvent.selectOptions(await screen.findByTestId('print-profile-select'), PROFILE);
    await userEvent.click(addButton());

    expect(await screen.findByText(/1 job added to queue/)).toBeTruthy();
    expect(jobPosts(api).map(c => c.body)).toEqual([{
      uploaded_file_id: 42, plate_number: 1, project_id: null, overrides: null,
      printer_configs: [],
      model_targets: [{
        model_uuid: 'model-ecc', print_profile: PROFILE, filament_profile: null,
        filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null,
      }],
    }]);
  });

  it('can target Any printer, sent as a model target with a null model (BIZ-357)', async () => {
    const api = open();
    await upload();

    await pickPrinter('Any printer');
    await userEvent.selectOptions(await screen.findByTestId('print-profile-select'), PROFILE);
    await userEvent.click(addButton());

    expect(await screen.findByText(/1 job added to queue/)).toBeTruthy();
    expect(jobPosts(api).map(c => c.body)).toEqual([{
      uploaded_file_id: 42, plate_number: 1, project_id: null, overrides: null,
      printer_configs: [],
      model_targets: [{
        model_uuid: null, print_profile: PROFILE, filament_profile: null,
        filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null,
      }],
    }]);
  });

  it('queues a .gcode file without a print profile, warning about the printer match and skipping slicing reads', async () => {
    localStorage.clear();
    const api = open([plate(1)], { 'POST /api/v1/files/upload': { id: 42, original_filename: 'part.gcode' } });
    await upload('part.gcode');

    expect(await screen.findByTestId('gcode-warning')).toBeTruthy();
    await pickPrinter('Barnabus');
    expect(screen.queryByTestId('print-profile-select')).toBeNull();   // nothing to slice
    await userEvent.click(addButton());

    expect(await screen.findByText(/1 job added to queue/)).toBeTruthy();
    expect(jobPosts(api).map(c => c.body)).toEqual([{
      uploaded_file_id: 42, plate_number: 1, project_id: null, overrides: null,
      printer_configs: [{
        printer_id: 1, print_profile: '', filament_profile: null, filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null, tool_index: null, filament_map: null,
      }],
      model_targets: [],
    }]);
    expect(api.to('GET', '/api/v1/files/42/embedded-settings')).toEqual([]);
    expect(api.to('GET', '/api/v1/files/42/model-filaments')).toEqual([]);
  });

  it('treats a .gcode.3mf sliced archive as pre-sliced, not as a model to slice (BIZ-190)', async () => {
    localStorage.clear();
    const api = open([plate(1)], { 'POST /api/v1/files/upload': { id: 42, original_filename: 'part.gcode.3mf' } });
    await upload('part.gcode.3mf');

    expect(await screen.findByTestId('gcode-warning')).toBeTruthy();
    await pickPrinter('Barnabus');
    expect(screen.queryByTestId('print-profile-select')).toBeNull();
    await userEvent.click(addButton());

    expect(await screen.findByText(/1 job added to queue/)).toBeTruthy();
    expect(jobPosts(api).map(c => (c.body as { printer_configs: { print_profile: string }[] }).printer_configs[0]!.print_profile)).toEqual(['']);
    expect(api.to('GET', '/api/v1/files/42/embedded-settings')).toEqual([]);
    expect(api.to('GET', '/api/v1/files/42/model-filaments')).toEqual([]);
  });

  it('shows why the server refused the job and keeps everything editable for a retry', async () => {
    let attempts = 0;
    const api = open([plate(1)], {
      'POST /api/v1/jobs': () => (++attempts === 1 ? new Reply(422, { detail: 'Printer 1 has no such profile' }) : { id: 1, status: 'queued' }),
    });
    await upload();
    await configureActivePlate();

    await userEvent.click(addButton());

    expect(await screen.findByText('Failed to create job: 422 {"detail":"Printer 1 has no such profile"}')).toBeTruthy();
    expect(screen.queryByText(/added to queue/)).toBeNull();
    expect((screen.getByTestId<HTMLSelectElement>('print-profile-select')).value).toBe(PROFILE);   // nothing was reset
    expect(addButton().hasAttribute('disabled')).toBe(false);

    await userEvent.click(addButton());

    expect(await screen.findByText(/1 job added to queue/)).toBeTruthy();
    expect(screen.queryByText(/Failed to create job/)).toBeNull();
    expect(jobPosts(api)).toHaveLength(2);
  });

  it('drops the old error as soon as the retry starts and locks the button while it runs', async () => {
    let attempts = 0;
    let release!: () => void;
    const gate = new Promise<void>(r => { release = r; });
    open([plate(1)], {
      'POST /api/v1/jobs': () => (++attempts === 1 ? new Reply(500, 'disk full') : gate.then(() => ({ id: 1, status: 'queued' }))),
    });
    await upload();
    await configureActivePlate();
    await userEvent.click(addButton());
    await screen.findByText('Failed to create job: 500 disk full');

    await userEvent.click(addButton());

    expect(screen.queryByText(/Failed to create job/)).toBeNull();
    const busy = screen.getByRole('button', { name: /Adding to queue/ });
    expect(busy.hasAttribute('disabled')).toBe(true);
    release();
    expect(await screen.findByText(/1 job added to queue/)).toBeTruthy();
  });

  it('shows a server error (5xx) the same way', async () => {
    open([plate(1)], { 'POST /api/v1/jobs': new Reply(500, 'database is locked') });
    await upload();
    await configureActivePlate();

    await userEvent.click(addButton());

    expect(await screen.findByText('Failed to create job: 500 database is locked')).toBeTruthy();
  });

  it('cannot be submitted until a printer and profile are chosen', async () => {
    const api = open();
    await upload();
    await screen.findByRole('button', { name: '+ Printer' });
    expect(addButton().hasAttribute('disabled')).toBe(true);

    await pickPrinter('Barnabus');
    expect(addButton().hasAttribute('disabled')).toBe(true);          // printer but no profile yet
    await userEvent.selectOptions(await screen.findByTestId('print-profile-select'), PROFILE);

    expect(addButton().hasAttribute('disabled')).toBe(false);
    expect(jobPosts(api)).toEqual([]);
  });
});

describe('NewJobScreen - several plates', () => {
  async function configureBothPlates() {
    await upload();
    await configureActivePlate();
    await userEvent.click(await screen.findByRole('button', { name: /Plate 2/ }));
    await configureActivePlate();
  }

  it('creates one job per plate, in order', async () => {
    const api = open([plate(1), plate(2)]);
    await configureBothPlates();

    await userEvent.click(addButton());

    expect(await screen.findByText(/2 jobs added to queue/)).toBeTruthy();
    expect(jobPosts(api).map(c => (c.body as { plate_number: number }).plate_number)).toEqual([1, 2]);
  });

  it('does not create the plates that already went through again when the operator retries after a failure', async () => {
    let attempts = 0;
    const api = open([plate(1), plate(2)], {
      // 1st call (plate 1) ok, 2nd call (plate 2) fails, then everything succeeds
      'POST /api/v1/jobs': () => (++attempts === 2 ? new Reply(500, 'disk full') : { id: attempts, status: 'queued' }),
    });
    await configureBothPlates();

    await userEvent.click(addButton());
    expect(await screen.findByText('Failed to create job: 500 disk full (1 of 2 already added; those plates are now skipped)')).toBeTruthy();
    expect(screen.getByRole('button', { name: /Plate 1/ }).textContent).toContain('SKIP');   // plate 1 is already queued
    expect(addButton().hasAttribute('disabled')).toBe(false);
    await userEvent.click(addButton());

    expect(await screen.findByText(/1 job added to queue/)).toBeTruthy();
    const plates = jobPosts(api).map(c => (c.body as { plate_number: number }).plate_number);
    expect(plates).toEqual([1, 2, 2]);                                // plate 1 once; plate 2 failed, then went through
  });
});

describe('NewJobScreen - unknown machine eligibility (BIZ-263)', () => {
  const DETAIL = 'part.gcode has no recorded machine eligibility — confirm it fits Barnabus, or set the printer models it is for';

  it('asks before sending a file whose machine is unknown, and resends with the confirmation only after the user says so', async () => {
    let calls = 0;
    const api = open([plate(1)], {
      'POST /api/v1/jobs': () => (++calls === 1 ? new Reply(409, JSON.stringify({ detail: DETAIL })) : { id: 1, status: 'queued' }),
    });
    await upload();
    await configureActivePlate();

    await userEvent.click(addButton());

    const prompt = await screen.findByTestId('eligibility-prompt');
    expect(prompt.textContent).toContain(DETAIL);
    expect(screen.queryByText(/Failed to create job/)).toBeNull();                      // not an error: a question
    expect(jobPosts(api)[0]!.body).not.toHaveProperty('confirm_unknown_eligibility');

    await userEvent.click(screen.getByRole('button', { name: /Send anyway/ }));

    await screen.findByText(/1 job added to queue/);
    expect(jobPosts(api)).toHaveLength(2);
    expect(jobPosts(api)[1]!.body).toMatchObject({ confirm_unknown_eligibility: true });
  });

  it('cancel keeps nothing queued and an incompatible-machine refusal (422) stays an ordinary error', async () => {
    const api = open([plate(1)], {
      'POST /api/v1/jobs': new Reply(422, JSON.stringify({ detail: "Barnabus can't take part.gcode: it is for Acme X1" })),
    });
    await upload();
    await configureActivePlate();

    await userEvent.click(addButton());

    expect(await screen.findByText(/Failed to create job: 422/)).toBeTruthy();
    expect(screen.queryByTestId('eligibility-prompt')).toBeNull();
    expect(jobPosts(api)).toHaveLength(1);
  });
});
