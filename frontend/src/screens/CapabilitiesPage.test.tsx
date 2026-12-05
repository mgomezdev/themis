import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CapabilitiesPage } from './CapabilitiesPage';
import { resetPluginStore } from '../api/plugins';
import { Reply, stubFetch } from '../test/fetchStub';

const prov = (plugin_id: string, name: string, over: Record<string, unknown> = {}) =>
  ({ plugin_id, name, version: 1, enabled: true, status: 'not_selected', waiting_on: [], ...over });
const cap = (over: Record<string, unknown> & { id: string }) => ({
  mode: 'exclusive', dormant_default: null, version: 1, label: over.id, description: '', definer: null, features: [], required_methods: [], selected: null, explicit: false,
  status: 'none_selected', waiting_on: [], error: null, providers: [], requires_by: [], ...over,
});
const INV = cap({ id: 'inventory.filament', label: 'Filament inventory', selected: 'spoolman', status: 'serving',
  providers: [prov('spoolman', 'Spoolman'), prov('local_inventory', 'Local inventory')] });
const PLUGINS = { plugins: [], selections: {}, pending: [] };
const PUT = 'PUT /api/v1/capabilities/inventory.filament/provider';

describe('CapabilitiesPage', () => {
  beforeEach(() => resetPluginStore());
  afterEach(() => { vi.unstubAllGlobals(); resetPluginStore(); });

  it('lists every capability with a provider dropdown and status chips', async () => {
    stubFetch({ 'GET /api/v1/plugins': PLUGINS, 'GET /api/v1/capabilities': { capabilities: [
      INV,
      cap({ id: 'acme.reports', label: 'Reports', definer: 'acme', providers: [prov('acme', 'Acme')] }),
      cap({ id: 'old.thing', label: 'old.thing', status: 'dormant', selected: 'ghost' }) ] } });
    render(<CapabilitiesPage />);
    expect(await screen.findByRole('combobox', { name: 'Filament inventory provider' })).toHaveValue('spoolman');
    expect(screen.getByText('Serving')).toBeInTheDocument();
    expect(screen.getByText(/Defined by acme/)).toBeInTheDocument();
    expect(screen.getByText('Dormant')).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Reports provider' })).toHaveValue('');
  });

  it('shows what a provider is waiting on', async () => {
    stubFetch({ 'GET /api/v1/plugins': PLUGINS, 'GET /api/v1/capabilities': { capabilities: [
      cap({ id: 'acme.report', label: 'Report', selected: 'acme', status: 'waiting', waiting_on: ['acme.notes'], providers: [prov('acme', 'Acme', { status: 'waiting', waiting_on: ['acme.notes'] })] }) ] } });
    render(<CapabilitiesPage />);
    expect(await screen.findByText('Waiting on acme.notes')).toBeInTheDocument();
  });

  it('changing the dropdown PUTs the provider and refetches the list', async () => {
    const api = stubFetch({ 'GET /api/v1/plugins': PLUGINS, 'GET /api/v1/capabilities': { capabilities: [INV] },
      [PUT]: { capability: 'inventory.filament', plugin_id: 'local_inventory', explicit: true } });
    render(<CapabilitiesPage />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: 'Filament inventory provider' }), 'local_inventory');
    await waitFor(() => expect(api.to('PUT', '/api/v1/capabilities/inventory.filament/provider')[0]!.body).toEqual({ plugin_id: 'local_inventory' }));
    await waitFor(() => expect(api.to('GET', '/api/v1/capabilities').length).toBeGreaterThanOrEqual(2));
  });

  it('choosing None sends plugin_id null', async () => {
    const api = stubFetch({ 'GET /api/v1/plugins': PLUGINS, 'GET /api/v1/capabilities': { capabilities: [INV] },
      [PUT]: { capability: 'inventory.filament', plugin_id: null, explicit: true } });
    render(<CapabilitiesPage />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: 'Filament inventory provider' }), '');
    await waitFor(() => expect(api.to('PUT', '/api/v1/capabilities/inventory.filament/provider')[0]!.body).toEqual({ plugin_id: null }));
  });

  it('shows the server error text when the change is rejected', async () => {
    stubFetch({ 'GET /api/v1/plugins': PLUGINS, 'GET /api/v1/capabilities': { capabilities: [INV] },
      [PUT]: new Reply(422, { detail: 'selecting x would create a requirement cycle' }) });
    render(<CapabilitiesPage />);
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: 'Filament inventory provider' }), 'local_inventory');
    expect(await screen.findByRole('alert')).toHaveTextContent('requirement cycle');
  });

  it('disables the select and says so when no plugin provides the capability', async () => {
    stubFetch({ 'GET /api/v1/plugins': PLUGINS, 'GET /api/v1/capabilities': { capabilities: [cap({ id: 'acme.lonely', label: 'Lonely', status: 'no_provider' })] } });
    render(<CapabilitiesPage />);
    expect(await screen.findByRole('combobox', { name: 'Lonely provider' })).toBeDisabled();
    expect(screen.getByText('No plugin provides this')).toBeInTheDocument();
  });

  it('shows the load failure instead of an empty page', async () => {
    stubFetch({ 'GET /api/v1/plugins': PLUGINS, 'GET /api/v1/capabilities': new Reply(403, { detail: 'missing scope' }) });
    render(<CapabilitiesPage />);
    expect(await screen.findByRole('alert')).toHaveTextContent('missing scope');
  });

  it('filters converters by the printer artifact and saves a separate brand preference', async () => {
    const path = '/api/v1/settings/print-conversion';
    const api = stubFetch({
      'GET /api/v1/plugins': PLUGINS,
      'GET /api/v1/capabilities': { capabilities: [cap({ id: 'gcode.produce', mode: 'choose_one' })] },
      [`GET ${path}`]: {
        providers: [
          { id: 'raw', name: 'Raw converter', inputs: ['stl'], outputs: ['gcode'] },
          { id: 'archive', name: 'Archive converter', inputs: ['stl'], outputs: ['gcode_3mf'] },
        ],
        routes: [
          { input_kind: 'stl', output_kind: 'gcode', provider_plugin_id: null },
          { input_kind: 'stl', output_kind: 'gcode_3mf', provider_plugin_id: null },
        ],
        brands: [{ id: 'bambu', name: 'Bambu Lab', provider_plugin_id: null }],
      },
      [`PUT ${path}/routes/stl/gcode_3mf`]: { provider_plugin_id: 'archive' },
      [`PUT ${path}/brands/bambu`]: { provider_plugin_id: 'archive' },
    });
    render(<CapabilitiesPage />);

    const archive = await screen.findByRole('combobox', { name: '.stl → .gcode.3mf' });
    expect([...archive.querySelectorAll('option')].map(o => o.textContent)).toEqual(['Capability default', 'Archive converter']);
    await userEvent.selectOptions(archive, 'archive');
    await waitFor(() => expect(archive).toHaveValue('archive'));
    expect(api.to('PUT', `${path}/routes/stl/gcode_3mf`)[0]!.body).toEqual({ provider_plugin_id: 'archive' });
    expect(screen.getByRole('combobox', { name: '.stl → .gcode' })).toHaveValue('');

    await userEvent.click(screen.getByText('Brand preferences'));
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Preferred converter for Bambu Lab' }), 'archive');
    await waitFor(() => expect(api.to('PUT', `${path}/brands/bambu`)[0]!.body).toEqual({ provider_plugin_id: 'archive' }));
  });

  describe('resolution modes (BIZ-250)', () => {
    const slicers = (over: Record<string, unknown> = {}) => cap({
      id: 'acme.slicing', label: 'Slicing', mode: 'choose_one', selected: 'laminus', status: 'serving',
      providers: [prov('laminus', 'Laminus', { status: 'serving' }), prov('other', 'Other slicer', { status: 'serving' }),
                  prov('off', 'Off slicer', { enabled: false, status: 'disabled' })], ...over });

    it('a choose-one capability offers only providers that can serve as its default', async () => {
      stubFetch({ 'GET /api/v1/plugins': PLUGINS, 'GET /api/v1/capabilities': { capabilities: [slicers()] } });
      render(<CapabilitiesPage />);

      const select = await screen.findByRole('combobox', { name: 'Slicing default provider' });
      expect([...select.querySelectorAll('option')].map(o => o.textContent)).toEqual(['None', 'Laminus', 'Other slicer']);
      expect(screen.getByText(/never swapped for another/)).toBeInTheDocument();
    });

    it('a dormant default stays visible and flagged with why, and says work is blocked rather than falling back', async () => {
      stubFetch({ 'GET /api/v1/plugins': PLUGINS, 'GET /api/v1/capabilities': { capabilities: [slicers({
        selected: 'gone', status: 'no_provider', dormant_default: { plugin_id: 'gone', reason: 'plugin_removed' },
        providers: [prov('laminus', 'Laminus', { status: 'serving' })] })] } });       // a removed plugin is no longer listed as a provider
      render(<CapabilitiesPage />);

      const alert = await screen.findByRole('alert');
      expect(alert.textContent).toMatch(/“gone” is unavailable: its plugin is no longer installed/);
      expect(alert.textContent).toMatch(/blocked until you choose another/);
      const select = screen.getByRole('combobox', { name: 'Slicing default provider' });
      expect(select).toHaveValue('gone');
      expect([...select.querySelectorAll('option')].map(o => o.textContent)).toContain('gone (unavailable)');
    });

    it('fan-out and routed capabilities have no provider dropdown: every enabled provider is listed as serving or disabled', async () => {
      stubFetch({ 'GET /api/v1/plugins': PLUGINS, 'GET /api/v1/capabilities': { capabilities: [cap({
        id: 'acme.notify', label: 'Notifications', mode: 'fan_out', status: 'serving',
        providers: [prov('ntfy', 'ntfy', { status: 'serving' }), prov('mail', 'Email', { enabled: false, status: 'disabled' })] })] } });
      render(<CapabilitiesPage />);

      const list = await screen.findByRole('list', { name: 'Notifications providers' });
      expect(list.textContent).toMatch(/ntfy\s*— serving/);
      expect(list.textContent).toMatch(/Email\s*— disabled/);
      expect(screen.queryByRole('combobox', { name: /Notifications/ })).toBeNull();
    });
  });
});
