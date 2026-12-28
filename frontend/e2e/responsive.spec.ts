import { test, expect, type Page } from '@playwright/test';
import { mockApi } from './mock-api';

// BIZ-156: Fleet, Queue and Job detail must work on a phone and a wall tablet — no sideways scrolling,
// ≥44px touch targets, shop-floor controls within two taps, and a bottom bar instead of the sidebar.

const printer = (o: Record<string, unknown>) => ({
  connected: true, enabled: true, queue_on: true, awaiting_plate_clear: false, no_snapshots_while_idle: false,
  loaded_filaments: [{ slot: 0, name: 'PLA White', type: 'PLA', color: '#ffffff' }], state: 'IDLE', progress: 0,
  remaining_time: 0, layer_num: null, total_layers: null, temperatures: { nozzle: 25, bed: 25 },
  capabilities: { pause: true, stop: true, camera: true }, current_print: null, fan_model: 0, fan_aux: 0, fan_box: 0, ...o,
});
const FLEET = [
  printer({ id: 1, name: 'Forge Alpha Long Printer Name', printer_type: 'bambu', state: 'RUNNING', progress: 42,
    remaining_time: 95, layer_num: 120, total_layers: 300, current_print: '7', awaiting_plate_clear: true }),
  printer({ id: 2, name: 'Centauri', printer_type: 'elegoo_centauri', idle: true, awaiting_plate_clear: true }),
  printer({ id: 3, name: 'Offline one', printer_type: 'bambu', connected: false }),
];
const job = (id: number, status: string, o: Record<string, unknown> = {}) => ({
  id, uploaded_file_id: 1, plate_number: 1, order_id: null, assigned_printer_id: null, queue_position: id, status,
  overrides: null, block_reason: null, actual_filament_grams: null, actual_seconds: null, actual_filament_breakdown: null,
  deduction_skipped: null, estimate_status: 'done', estimate_seconds: 5400, estimate_filament_grams: 21,
  estimate_filament_breakdown: null, estimate_preset_label: null, created_at: '2026-09-01T00:00:00',
  updated_at: '2026-09-01T00:00:00', materials: ['PLA'], low_stock_warning: null, filament_cost: null,
  eligible_printers: [{ id: 1, name: 'Forge Alpha Long Printer Name' }, { id: 2, name: 'Centauri' }], model_targets: [],
  file_name: 'a-really-long-model-file-name-for-testing-overflow.3mf', printer_name: null, ...o,
});
const QUEUE = [job(7, 'printing', { assigned_printer_id: 1 }), job(9, 'queued'),
  job(10, 'blocked', { block_reason: 'Filament mismatch on every eligible printer' })];
const DETAILS = {
  ...QUEUE[0], file: { id: 1, original_filename: 'a-really-long-model-file-name-for-testing-overflow.3mf' },
  plate: { estimated_time: 5400, filament_g: 21, thumbnail_path: null },
  model_targets: [],
  printer_configs: [{ printer_id: 1, printer_name: 'Forge Alpha Long Printer Name', printer_type: 'bambu',
    print_profile: '0.20mm Standard @BBL X1C', filament_profile: 'Generic PLA @System', filament_id: null,
    filament_type: 'PLA', filament_color: 'any', tool_index: null, from_model_target: false, slice_failed: false, slice_error: null, low_stock_warning: null }],
  assigned_printer: { id: 1, name: 'Forge Alpha Long Printer Name', printer_type: 'bambu' },
  filament_grams_live: 21, estimated_seconds_live: 5400,
};

const setup = (page: Page) => mockApi(page, { fleet: FLEET, printers: FLEET, queue: () => QUEUE, jobDetails: DETAILS });

/** Nothing may need a sideways scroll: neither the page nor the scrolling content pane. */
async function expectNoHorizontalScroll(page: Page) {
  const m = await page.evaluate(() => {
    const content = document.querySelector('.content') as HTMLElement;
    return {
      doc: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      content: content.scrollWidth - content.clientWidth,
    };
  });
  expect(m).toEqual({ doc: 0, content: 0 });
}

/** Visible buttons/links/selects smaller than 44×44 CSS px (checkbox/radio inputs sit inside labels). */
async function smallTargets(page: Page) {
  return page.evaluate(() => {
    const out: string[] = [];
    for (const el of document.querySelectorAll('.content button, .content a, .content select, .bottom-nav button, .topbar button')) {
      const b = el.getBoundingClientRect();
      if (b.width === 0 || b.height === 0 || getComputedStyle(el).visibility === 'hidden') continue;
      if (b.width < 43.5 || b.height < 43.5) {
        out.push(`${el.tagName.toLowerCase()} ${Math.round(b.width)}x${Math.round(b.height)} "${(el.textContent || el.getAttribute('title') || '').trim().slice(0, 30)}"`);
      }
    }
    return out;
  });
}

const SIZES = [
  { name: 'phone 375px', viewport: { width: 375, height: 812 } },
  { name: 'tablet 768px', viewport: { width: 768, height: 1024 } },
  { name: 'tablet landscape 1024px', viewport: { width: 1024, height: 768 } },
];

for (const { name, viewport } of SIZES) {
  test.describe(`${name}`, () => {
    test.use({ viewport, hasTouch: true });

    for (const [label, path, ready] of [
      ['Fleet', '/fleet', '3 printers'],
      ['Queue', '/queue', 'Plate 1'],
      ['Job detail', '/jobs/7', 'Remove from queue'],
    ] as const) {
      test(`${label}: no sideways scroll and ≥44px touch targets`, async ({ page }) => {
        await setup(page);
        await page.goto(path);
        await expect(page.locator('.content').getByText(new RegExp(ready)).first()).toBeVisible();
        await expectNoHorizontalScroll(page);
        expect(await smallTargets(page)).toEqual([]);
      });
    }

    test('Fleet with a printer expanded still fits and keeps ≥44px targets', async ({ page }) => {
      await setup(page);
      await page.goto('/fleet');
      await page.getByText('Forge Alpha Long Printer Name').first().click();
      await expect(page.getByRole('button', { name: /Pause/ })).toBeVisible();
      await expectNoHorizontalScroll(page);
      expect(await smallTargets(page)).toEqual([]);
    });

    test('Queue with a job opened still fits', async ({ page }) => {
      await setup(page);
      await page.goto('/queue');
      await page.getByText('Plate 1').first().click();
      await expect(page.getByRole('button', { name: /Remove from queue/ })).toBeVisible();
      await expectNoHorizontalScroll(page);
    });

    test('Project Builder exposes mixed-file controls without horizontal scrolling', async ({ page }) => {
      const archive = 'a-long-project-archive-name-with-a-second-plate.gcode.3mf';
      await mockApi(page, { files: [{ id: 2, original_filename: archive, kind: 'gcode_3mf',
        plate_count: 2, relative_path: archive, folder: '/', missing: false }] });
      await page.route('**/api/v1/projects/7', route => route.fulfill({ json: {
        id: 7, name: 'Mixed files', order_type: 'internal', items: [{ id: 1, file_id: 1,
          file_name: 'another-long-file-name-for-a-project-part.stl', kind: 'stl', pack_rule: 'split', quantity: 1, group_id: 10 }],
      } }));
      await page.route('**/api/v1/projects/7/groups', route => route.fulfill({ json: [
        { id: 10, name: 'Default Group', is_default: true, strategy: 'fixed', targets: [] },
        { id: 11, name: 'On-demand group', is_default: false, strategy: 'pool', targets: [] },
      ] }));
      await page.goto('/projects/7/edit');
      await expect(page.getByRole('tab', { name: /^Items.*1/ })).toBeVisible();
      const packing = await page.getByRole('combobox', { name: 'Packing rule' }).boundingBox();
      expect(packing?.width).toBeGreaterThanOrEqual(44);
      expect(packing?.height).toBeGreaterThanOrEqual(44);
      if (viewport.width <= 640) await page.getByRole('button', { name: 'Add parts' }).click();
      await page.getByRole('button', { name: archive, exact: true }).click();
      const library = page.locator('#builder-file-library');
      await library.getByRole('combobox', { name: 'Plate or object' }).selectOption('p:2');
      await library.getByRole('combobox', { name: 'Print group' }).selectOption('11');
      await library.getByRole('button', { name: 'Add to project' }).click();
      const row = page.getByTestId('item-sections');
      await expect(row.getByRole('combobox', { name: 'Plate or object' })).toHaveValue('p:2');
      await expect(row.getByRole('combobox', { name: `Move ${archive} to group` })).toHaveValue('11');
      await expectNoHorizontalScroll(page);
      expect(await page.locator('.builder-content').evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0);
    });
  });
}

test.describe('phone on its side', () => {
  test.use({ viewport: { width: 844, height: 390 } });

  test('the Project Builder keeps its tabs and room to work', async ({ page }) => {
    await setup(page);
    await page.goto('/projects/new');
    expect((await page.getByRole('tab', { name: /^Items/ }).boundingBox())?.height).toBeGreaterThanOrEqual(36);
    expect((await page.getByRole('tablist').boundingBox())?.height).toBeGreaterThanOrEqual(36);         // it scrolls, so it can be squeezed to nothing
    expect((await page.locator('.builder-content').boundingBox())?.height).toBeGreaterThanOrEqual(240);
  });
});

test.describe('phone part list', () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test('says what a part is made from under its name, not run into it', async ({ page }) => {
    await setup(page);
    await page.route('**/api/v1/parts', route => route.fulfill({ json: [{ id: 1, name: 'Bracket', kind: 'printed', part_number: null, supplier: null, url: null,
      unit_cost: null, notes: null, default_file_id: null, files: [], components: [], used_in: [], created_at: '', updated_at: '' }] }));
    await page.goto('/parts');
    const name = await page.getByRole('link', { name: 'Bracket' }).boundingBox();
    const made = await page.locator('.file-list-narrow').boundingBox();
    expect(made!.y).toBeGreaterThanOrEqual(name!.y + name!.height - 1);
    await expectNoHorizontalScroll(page);
  });

  const project = {
    id: 7, name: 'Lamp', customer: '', order_type: 'internal', stage: 'planning', created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
    jobs: [], links: [], items: [{ id: 1, file_id: 1, file_name: 'a-long-name-for-the-lamp-foot.stl', kind: 'stl', quantity: 2, quantity_completed: 0, quantity_failed: 0, quantity_in_progress: 0 }],
    parts: [{ id: 80, project_id: 7, name: 'M3 x 12 socket head screw', quantity: 4, allocated: false, unit_cost: null, sort_order: 0, created_at: '' }],
  };
  const library = (id: number, name: string) => ({ id, name, kind: 'printed', part_number: null, supplier: null, url: null, unit_cost: null, notes: null,
    default_file_id: null, files: [], components: [], used_in: [], created_at: '', updated_at: '' });

  test('gives names in a project room to be read', async ({ page }) => {
    await setup(page);
    await page.route('**/api/v1/projects/7', route => route.fulfill({ json: project }));
    await page.route('**/api/v1/projects/7/groups', route => route.fulfill({ json: [] }));
    await page.route('**/api/v1/projects/7/jobs*', route => route.fulfill({ json: [] }));
    await page.goto('/projects/7');
    expect((await page.getByTitle('a-long-name-for-the-lamp-foot.stl').boundingBox())!.width).toBeGreaterThan(200);
    await page.goto('/projects/7/edit');
    await page.getByRole('tab', { name: /Details/ }).click();
    expect((await page.getByLabel('Part name').boundingBox())!.width).toBeGreaterThan(200);
    await expectNoHorizontalScroll(page);
  });

  test('shows the file question and the answer from their top, however far down the part was', async ({ page }) => {
    await setup(page);
    await page.route('**/api/v1/projects/7', route => route.fulfill({ json: project }));
    await page.route('**/api/v1/projects/7/groups', route => route.fulfill({ json: [] }));
    await page.route('**/api/v1/parts', route => route.fulfill({ json: Array.from({ length: 30 }, (_, i) => library(i + 1, `Part ${i + 1}`)) }));
    const files = Array.from({ length: 12 }, (_, i) => ({ file_id: i + 1, filename: `v${i + 1}.stl`, folder: '/', kind: 'stl', is_default: false, usable: true,
      items: [{ kind: 'stl', source_ref: null, label: null }] }));
    await page.route('**/api/v1/parts/30/contents', route => route.fulfill({ json: { part_id: 30, name: 'Part 30', kind: 'printed',
      lines: [{ part_id: 30, name: 'Part 30', kind: 'printed', quantity: 1, unit_cost: null, file_id: null, files }] } }));
    await page.goto('/projects/7/edit');
    await page.getByRole('button', { name: 'Add parts' }).click();
    await page.getByRole('button', { name: 'Parts', exact: true }).click();
    await page.getByTitle('Add Part 30').click();
    await expect(page.getByText(/Choose which file to print/)).toBeInViewport({ ratio: 1 });
    await page.getByRole('radio', { name: /v12/ }).check();
    await page.getByRole('button', { name: 'Add to project' }).click();
    await expect(page.getByText(/^Added Part 30/)).toBeInViewport({ ratio: 1 });
  });
});

test.describe('lost files on a narrow phone', () => {
  test.use({ viewport: { width: 320, height: 640 } });

  test('the review and the repair window fit, buttons in reach', async ({ page }) => {
    const file = (id: number, name: string, over: object = {}) => ({ id, original_filename: name, kind: 'stl', plate_count: 1, relative_path: name,
      folder: '/Customers/Vela/Bracket_with_a_very_long_folder_name', missing: false, size_bytes: 1, uploaded_at: '2026-01-01T00:00:00Z', tags: [], part_names: [],
      thumbnail_url: null, plate_thumbnails: [], sliced_version_count: 0, sliced_version: null, eligibility: null, ...over });
    const lost = file(1, 'left_side_bracket_final_version_3_really.stl', { missing: true });
    const others = Array.from({ length: 12 }, (_, i) => file(i + 2, `another_long_file_name_that_wraps_${i}.stl`));
    await mockApi(page, { files: [lost, ...others], duplicateFiles: [{ content_hash: 'h', size_bytes: 1, files: others.slice(0, 2) }],
      lostFiles: [{ file: lost, used_by: { jobs: 1, projects: 2, parts: 1, sliced_versions: 3, linked_files: 0 },
        suggestions: [{ file_id: 2, filename: others[0]!.original_filename, folder: lost.folder, size_bytes: 1, reason: 'same_content' }] }] });
    const fits = () => page.evaluate(() => [...document.querySelectorAll('.content, .repair-dialog, .content .card')].every(e => e.scrollWidth <= e.clientWidth));
    await page.goto('/files');
    await page.getByRole('button', { name: 'Review lost files' }).click();
    await expect(page.getByRole('group', { name: /^2 copies/ })).toBeVisible();
    expect(await fits()).toBe(true);
    await page.getByRole('button', { name: /^Repair \/Customers/ }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('list', { name: 'Suggested files' }).getByRole('button').click();
    expect(await fits()).toBe(true);
    await dialog.getByRole('button', { name: 'Repair', exact: true }).click({ trial: true });
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
  });
});

test.describe('phone file list', () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test('Select all is in view at the top of the page and at its end', async ({ page }) => {
    await mockApi(page, { files: Array.from({ length: 12 }, (_, i) => ({ id: i + 1, original_filename: `part-${i + 1}.stl`, kind: 'stl',
      plate_count: 1, relative_path: `part-${i + 1}.stl`, folder: '/', missing: false, size_bytes: 1, uploaded_at: '2026-01-01T00:00:00Z',
      tags: [], part_names: [], thumbnail_url: null, plate_thumbnails: [], sliced_version_count: 0, sliced_version: null, eligibility: null })) });
    await page.goto('/files');
    await expect(page.getByLabel(/^Select all/)).toBeInViewport({ ratio: 1 });
    await page.locator('.content').evaluate(e => e.scrollTo(0, e.scrollHeight));
    await expect(page.getByLabel(/^Select all/)).toBeInViewport({ ratio: 1 });
  });
});

test.describe('small phone', () => {
  test.use({ viewport: { width: 320, height: 568 } });

  test('the folders scroll away with the page instead of covering the file buttons', async ({ page }) => {
    await setup(page);
    await page.goto('/files');
    const list = page.getByRole('button', { name: 'List view' });
    await list.evaluate(e => e.scrollIntoView({ block: 'start' }));
    expect(await list.evaluate(e => { const r = e.getBoundingClientRect(); return e.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)); })).toBe(true);
    await list.click({ timeout: 3000 });
    await expect(list).toHaveAttribute('aria-pressed', 'true');
  });
});

test.describe('phone shop-floor controls', () => {
  test.use({ viewport: { width: 375, height: 812 }, hasTouch: true });

  test('"Ready for new work" is one tap from Fleet', async ({ page }) => {
    const mocks = await setup(page);
    await page.goto('/fleet');
    await page.getByRole('button', { name: /Ready for new work/ }).first().tap();
    await expect.poll(() => mocks.captured.some(c => c.method === 'POST' && c.url === '/printers/2/plate-cleared')).toBe(true);
  });

  test('pause and stop are two taps from Fleet (open the printer, then the button)', async ({ page }) => {
    const mocks = await setup(page);
    await page.goto('/fleet');
    await page.getByText('Forge Alpha Long Printer Name').first().tap();            // 1
    await expect(page.getByRole('button', { name: /Stop/ })).toBeVisible();
    await page.getByRole('button', { name: /Pause/ }).tap();                          // 2
    await expect.poll(() => mocks.captured.some(c => c.method === 'POST' && c.url === '/printers/1/pause')).toBe(true);
  });

  test('the camera feed is on the printer card without any tap', async ({ page }) => {
    await setup(page);
    await page.goto('/fleet');
    await expect(page.locator('.video').first()).toBeVisible();
  });

  test('the sidebar is replaced by a bottom bar whose More sheet reaches the other screens', async ({ page }) => {
    await setup(page);
    await page.goto('/fleet');
    await expect(page.locator('.sidebar')).toBeHidden();
    await expect(page.locator('.bottom-nav')).toBeVisible();

    await page.getByRole('button', { name: 'More' }).tap();
    await page.getByRole('menuitem', { name: 'History' }).tap();
    await expect(page).toHaveURL(/\/history$/);
    await expect(page.getByRole('menu')).toBeHidden();            // the sheet closes on navigation
  });

  test('the Rows layout (a seven-column table) is not offered on a phone', async ({ page }) => {
    await setup(page);
    await page.goto('/fleet');
    await expect(page.locator('.content').getByText('3 printers')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Rows' })).toHaveCount(0);
  });
});

test.describe('desktop is unchanged', () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test('sidebar and the Rows toggle are present, no bottom bar', async ({ page }) => {
    await setup(page);
    await page.goto('/fleet');
    await expect(page.locator('.sidebar')).toBeVisible();
    await expect(page.locator('.bottom-nav')).toBeHidden();
    await expect(page.getByRole('button', { name: 'Rows' })).toBeVisible();
  });
});

test.describe('short desktop window', () => {
  test.use({ viewport: { width: 1280, height: 560 } });

  test('the expanded Settings sub-items scroll into reach in the sidebar', async ({ page }) => {
    await setup(page);
    await page.goto('/settings/about');
    await expect(page.locator('.sidebar')).toBeVisible();
    const last = page.locator('.sidebar').getByRole('link', { name: 'About' });   // the last Settings sub-item
    await expect(last).toBeAttached();
    const below = () => last.evaluate(e => e.getBoundingClientRect().bottom > window.innerHeight);
    expect(await below()).toBe(true);                              // the window is short enough to overflow
    await page.locator('.sidebar .nav-section').first().hover();
    await page.mouse.wheel(0, 2000);                               // a user scroll, not a programmatic scrollIntoView
    await expect.poll(below).toBe(false);
    const toggle = await page.locator('.sidebar-toggle').boundingBox();
    expect(toggle!.y + toggle!.height).toBeLessThanOrEqual(page.viewportSize()!.height);  // the collapse toggle stays pinned in view
  });
});

test('the app is installable: manifest linked and served', async ({ page, request }) => {
  await setup(page);
  await page.goto('/fleet');
  const href = await page.locator('link[rel="manifest"]').getAttribute('href');
  expect(href).toBe('/manifest.webmanifest');
  const manifest = await (await request.get(href!)).json();
  expect(manifest).toMatchObject({ name: 'Themis', display: 'standalone' });
  expect((await request.get(manifest.icons[0].src)).status()).toBe(200);
});

test.describe('queue card remove button on a phone', () => {
  test.use({ viewport: { width: 375, height: 812 }, hasTouch: true });
  const long = 'screw-drawer-stackable-bins-label-ledge-plate-two-of-two-long.3mf';

  // A sliced job waits for a printer; a failed one also carries a status pill, the widest header there is.
  for (const status of ['sliced', 'failed']) {
    test(`stays inside the card of a ${status} job with a long file name, confirm and all`, async ({ page }) => {
      await mockApi(page, { fleet: FLEET, printers: FLEET, jobDetails: DETAILS, platesByFile: { 1: [] },
        files: [{ id: 1, original_filename: long }],
        queue: () => [job(17, status, { assigned_printer_id: 1 })] });
      await page.goto('/queue');

      const button = page.getByRole('button', { name: 'Remove Plate 1 from queue' });
      const card = page.locator('.card', { has: page.getByText('#17') });
      await expect(card.getByText(long)).toBeVisible();
      const inside = async (target: typeof button) => {
        const [b, c] = [(await target.boundingBox())!, (await card.boundingBox())!];
        expect(b.x).toBeGreaterThanOrEqual(c.x);
        expect(b.x + b.width).toBeLessThanOrEqual(c.x + c.width);
      };
      await inside(button);
      await button.tap();
      const confirm = page.getByRole('group', { name: 'Confirm removal' });
      await inside(confirm.getByRole('button', { name: 'Remove' }));
      await inside(confirm.getByRole('button', { name: 'Keep' }));
      await page.screenshot({ path: `test-results/queue-remove-phone-${status}.png` });
    });
  }
});
