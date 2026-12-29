import { test, expect, type Page } from '@playwright/test';
import { mockApi } from './mock-api';

// The STL viewer draws with real WebGL here (unit tests stub the scene): library details and the project page.

/** A small open bin as a binary STL, Z-up, from boxes (floor + four walls). */
function binStl(): Buffer {
  const boxes: number[][] = [   // x0 y0 z0 x1 y1 z1
    [0, 0, 0, 80, 40, 3], [0, 0, 3, 3, 40, 28], [77, 0, 3, 80, 40, 28], [3, 0, 3, 77, 3, 28], [3, 37, 3, 77, 40, 28],
  ];
  const faces = [[0, 2, 3, 1], [4, 5, 7, 6], [0, 1, 5, 4], [2, 6, 7, 3], [0, 4, 6, 2], [1, 3, 7, 5]];
  const tris: number[][][] = [];
  for (const [x0, y0, z0, x1, y1, z1] of boxes) {
    const corner = (i: number) => [i & 1 ? x1! : x0!, i & 2 ? y1! : y0!, i & 4 ? z1! : z0!];
    for (const [a, b, c, d] of faces) tris.push([corner(a!), corner(b!), corner(c!)], [corner(a!), corner(c!), corner(d!)]);
  }
  const out = Buffer.alloc(84 + tris.length * 50);
  out.writeUInt32LE(tris.length, 80);
  tris.forEach((tri, i) => tri.flat().forEach((v, j) => out.writeFloatLE(v, 84 + i * 50 + 12 + j * 4)));
  return out;
}

const FILE = {
  id: 1, original_filename: 'screw-bin.stl', relative_path: 'screw-bin.stl', folder: '', size_bytes: 3084, plate_count: 1,
  uploaded_at: '2026-12-01T00:00:00', missing: false, kind: 'stl', sliced_version_count: 0, sliced_version: null,
  eligibility: null, tags: [], part_names: [], thumbnail_url: null, plate_thumbnails: [],
};
const PROJECT = {
  id: 1, name: 'Screw drawer', customer: '', customer_id: null, customer_name: null, order_type: 'internal', stage: 'planning',
  on_hold: false, payment_status: 'unpaid', amount_paid: null, price: null, price_visible: false, quote_accepted_at: null,
  due_date: null, notes: null, source_layout_id: null, source_app: null, source_user: null, filament_cost_total: null,
  costs: null, links: [], parts: [], items_total: 0, jobs_total: 0, jobs_complete: 0,
  items: [{ id: 1, file_id: 1, file_name: 'screw-bin.stl', kind: 'stl', part_name: null, library_part_id: null, quantity: 4,
    quantity_completed: 0, quantity_in_progress: 0, quantity_printing: 0, quantity_queued: 0, quantity_failed: 0, quantity_held: 0,
    filament_manufacturer: null, filament_type: 'PLA', filament_subtype: null, filament_color: null }],
};

async function setup(page: Page, file: Omit<typeof FILE, 'thumbnail_url'> & { thumbnail_url: string | null } = FILE) {
  await mockApi(page, { files: [file] });
  await page.route('**/api/v1/files/1/download', r => r.fulfill({ body: binStl(), contentType: 'model/stl' }));
  await page.route('**/api/v1/projects/1', r => r.fulfill({ json: PROJECT }));
  await page.route('**/api/v1/projects/1/jobs', r => r.fulfill({ json: [] }));
}

/** The model is on the canvas and dragging turns it. */
async function expectRotatable(page: Page) {
  await expect(page.getByText(/drag to rotate/i)).toBeVisible();
  const canvas = page.locator('.stl-viewer canvas');
  await canvas.scrollIntoViewIfNeeded();
  const before = await canvas.screenshot();
  // the model is lit: a good share of the canvas is far brighter than the near-black background
  expect(await page.evaluate(async png => {
    const image = await createImageBitmap(await (await fetch(`data:image/png;base64,${png}`)).blob());
    const ctx = new OffscreenCanvas(image.width, image.height).getContext('2d')!;
    ctx.drawImage(image, 0, 0);
    const { data } = ctx.getImageData(0, 0, image.width, image.height);
    let lit = 0;
    for (let i = 0; i < data.length; i += 4) if (data[i]! + data[i + 1]! + data[i + 2]! > 200) lit++;
    return lit / (data.length / 4);
  }, before.toString('base64'))).toBeGreaterThan(0.05);
  const box = (await canvas.boundingBox())!;
  await page.mouse.move(box.x + box.width * 0.3, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.7, box.y + box.height * 0.6, { steps: 8 });
  await page.mouse.up();
  await expect.poll(async () => (await canvas.screenshot()).equals(before)).toBe(false);
}

test('library details draw an STL that can be turned', async ({ page }) => {
  await setup(page);
  await page.goto('/files?file=1');
  await expectRotatable(page);
});

test('the view on screen becomes the thumbnail in the library', async ({ page }) => {
  const file = { ...FILE, thumbnail_url: null as string | null };
  await setup(page, file);
  const sent: Buffer[] = [];
  await page.route('**/api/v1/files/1/thumbnail', r => {
    const body = r.request().postDataBuffer()!;
    const png = body.subarray(body.indexOf('\x89PNG', 0, 'latin1'), body.lastIndexOf('\r\n--'));
    sent.push(png);
    file.thumbnail_url = `/api/v1/files/1/thumbnails/view-${sent.length}.png`;
    return r.fulfill({ json: file });
  });
  await page.route('**/api/v1/files/1/thumbnails/*', r => r.fulfill({ body: sent.at(-1)!, contentType: 'image/png' }));
  await page.goto('/files?file=1');
  const save = page.getByRole('button', { name: 'Use view as thumbnail' });
  await save.click();
  await expect(page.getByText('Thumbnail saved')).toBeVisible();
  await expectRotatable(page);
  await save.click();
  await expect(page.getByRole('img', { name: 'screw-bin.stl' })).toHaveAttribute('src', /view-2\.png/);   // the list behind the details
  const pictures = await page.evaluate(pngs => Promise.all(pngs.map(async png => {
    const image = await createImageBitmap(await (await fetch(`data:image/png;base64,${png}`)).blob());
    const ctx = new OffscreenCanvas(image.width, image.height).getContext('2d')!;
    ctx.drawImage(image, 0, 0);
    const { data } = ctx.getImageData(0, 0, image.width, image.height);
    let model = 0;
    for (let i = 3; i < data.length; i += 4) if (data[i]! > 0) model++;
    return { size: [image.width, image.height], corner: data[3], share: model / (data.length / 4) };
  })), sent.map(p => p.toString('base64')));
  for (const p of pictures) {
    expect(p.size).toEqual([512, 512]);
    expect(p.corner).toBe(0);                 // no background
    expect(p.share).toBeGreaterThan(0.05);    // the model, not an empty frame
  }
  expect(sent[1]!.equals(sent[0]!)).toBe(false);          // the turned model, not the first view again
});

test.describe('phone', () => {
  test.use({ viewport: { width: 375, height: 812 }, hasTouch: true });

  test('a project part opens its STL preview in the page, without sideways scrolling', async ({ page }) => {
    await setup(page);
    await page.goto('/projects/1');
    await page.getByRole('button', { name: '3D preview of screw-bin.stl' }).click();
    await expectRotatable(page);
    expect(await page.evaluate(() => {
      const c = document.querySelector('.content') as HTMLElement;
      return c.scrollWidth - c.clientWidth;
    })).toBe(0);
  });
});

test('closing a preview removes the canvas and gives its WebGL context back', async ({ page }) => {
  await setup(page);
  await page.goto('/projects/1');
  const toggle = page.getByRole('button', { name: '3D preview of screw-bin.stl' });
  await toggle.click();
  await expect(page.getByText(/drag to rotate/i)).toBeVisible();
  const canvas = (await page.locator('.stl-viewer canvas').elementHandle())!;
  await toggle.click();
  await expect(page.locator('canvas')).toHaveCount(0);
  expect(await canvas.evaluate(c => (c as HTMLCanvasElement).getContext('webgl2')!.isContextLost())).toBe(true);
});

test('a long part name is cut short, not the preview button', async ({ page }) => {
  await page.setViewportSize({ width: 768, height: 1024 });
  await setup(page);
  const name = `${'a-very-long-gridfinity-screw-bin-name-'.repeat(4)}.stl`;
  await page.route('**/api/v1/projects/1', r => r.fulfill({ json: { ...PROJECT, items: [{ ...PROJECT.items[0], file_name: name }] } }));
  await page.goto('/projects/1');
  const cell = (await page.locator('[data-testid=part-row] .project-item-name').boundingBox())!;
  const button = (await page.getByRole('button', { name: `3D preview of ${name}` }).boundingBox())!;
  expect(button.x + button.width).toBeLessThanOrEqual(cell.x + cell.width + 1);
});
