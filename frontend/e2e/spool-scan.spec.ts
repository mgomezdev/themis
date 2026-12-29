import { test, expect } from '@playwright/test';
import { mockApi } from './mock-api';
import { mkPlugin, mkSpool, mkStatus } from '../src/test/inventoryFixtures';

// BIZ-447: a real picture of a label, decoded in a real browser, picks the spool; the link text goes to the provider as it is.
const QR_TEXT = 'http://spoolman.test/spool/show/12';

test('a photo of a spool label binds that spool to the slot', async ({ page }) => {
  const plugin = mkPlugin({ id: 'fixture_inventory', name: 'Fixture inventory' });
  const mocks = await mockApi(page, {
    plugins: { plugins: [plugin], selections: { 'inventory.filament': plugin.id } },
    respond: (method, path, body) => path !== '/inventory/resolve-label' ? undefined
      : { spool_ref: (body as { text: string }).text === QR_TEXT ? '12' : null, material_ref: null },
  });
  await page.route('**/api/v1/inventory/spools', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({
    provider: plugin.id, stale: false, as_of: '2026-01-01T00:00:00Z',
    items: [mkSpool('11', { material: { name: 'Red' } }), mkSpool('12', { material: { name: 'Sky blue' } })] }) }));
  await page.route('**/api/v1/inventory/sync-status', route => route.fulfill({ contentType: 'application/json',
    body: JSON.stringify(mkStatus({ provider: plugin.id, capabilities: plugin.provides[0]!.features })) }));

  await page.goto('/fleet');
  await page.locator('.card').filter({ hasText: 'U1' }).first().click({ position: { x: 100, y: 20 } });
  await page.getByRole('button', { name: 'Change' }).click();
  await page.getByRole('button', { name: 'Scan a spool label' }).first().click();
  await page.getByLabel('Photo of the QR code').setInputFiles('e2e/fixtures/spool-12-qr.png');
  await expect(page.getByRole('dialog', { name: 'Scan a label' })).toBeHidden();
  await expect(page.getByText(/#12 Sky blue/)).toBeVisible();

  await page.getByRole('button', { name: 'Save filaments' }).click();
  await expect.poll(() => mocks.captured.find(c => c.method === 'PATCH')?.body?.loaded_filaments?.[0]?.inventory)
    .toEqual({ provider: plugin.id, spool_ref: '12' });
});

// BIZ-448: a phone with an NFC reader. The first tap of a new tag links it to a spool, and that spool is bound to the slot.
test('a new NFC tag is linked to a spool and binds it to the slot', async ({ page }) => {
  await page.setViewportSize({ width: 412, height: 860 });
  const plugin = mkPlugin({ id: 'fixture_inventory', name: 'Fixture inventory', capabilities: ['LABEL_SCAN', 'TAG_LINKS'] });
  await page.addInitScript(() => {
    (window as any).NDEFReader = class extends EventTarget {
      async scan() { (window as any).tap = (serialNumber: string) => this.dispatchEvent(Object.assign(new Event('reading'), { serialNumber })); }
    };
  });
  const mocks = await mockApi(page, {
    plugins: { plugins: [plugin], selections: { 'inventory.filament': plugin.id } },
    respond: (_method, path) => path === '/inventory/tags/resolve' ? { uid: '04A1B2C3', spool_ref: null }
      : path === '/inventory/spools/12/tags' ? { uid: '04A1B2C3', spool_ref: '12' } : undefined,
  });
  await page.route('**/api/v1/inventory/spools', route => route.fulfill({ contentType: 'application/json', body: JSON.stringify({
    provider: plugin.id, stale: false, as_of: '2026-01-01T00:00:00Z',
    items: [mkSpool('11', { material: { name: 'Red', color_hex: '#D22222' } }), mkSpool('12', { material: { name: 'Sky blue', color_hex: '#87CEEB' }, location: 'Shelf B' })] }) }));
  await page.route('**/api/v1/inventory/sync-status', route => route.fulfill({ contentType: 'application/json',
    body: JSON.stringify(mkStatus({ provider: plugin.id, capabilities: plugin.provides[0]!.features })) }));

  await page.goto('/fleet');
  await page.locator('.card').filter({ hasText: 'U1' }).first().click({ position: { x: 100, y: 20 } });
  await page.getByRole('button', { name: 'Change' }).click();
  await page.getByRole('button', { name: "Scan a spool's NFC tag" }).first().click();
  await expect(page.getByText(/Hold the back of the phone/)).toBeVisible();
  await page.evaluate(() => (window as any).tap('04:a1:b2:c3'));
  await page.getByRole('button', { name: /#12 Sky blue/ }).click();
  if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT });
  await page.getByRole('button', { name: 'Link tag to #12 and use it' }).click();
  await expect(page.getByRole('dialog', { name: 'Scan an NFC tag' })).toBeHidden();

  await page.getByRole('button', { name: 'Save filaments' }).click();
  await expect.poll(() => mocks.captured.find(c => c.method === 'PATCH')?.body?.loaded_filaments?.[0]?.inventory)
    .toEqual({ provider: plugin.id, spool_ref: '12' });
});
