import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { jsonBodyOf } from '../test/requestBody';
import type { ReactNode } from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { SettingsScreen } from './SettingsScreen';

const wrapper = ({ children }: { children: ReactNode }) => <MemoryRouter>{children}</MemoryRouter>;

afterEach(() => { vi.unstubAllGlobals(); });

beforeEach(() => {
  vi.restoreAllMocks();
  vi.stubGlobal('fetch', vi.fn((url: string) => {
    if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
    if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
    if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
    return Promise.resolve(new Response('{}', { status: 200 }));
  }));
});

describe('SettingsScreen', () => {
  it('uses a compact phone selector that includes plugin settings pages', async () => {
    vi.stubGlobal('matchMedia', vi.fn((query: string) => ({
      matches: query === '(max-width: 600px)', media: query, onchange: null,
      addEventListener: vi.fn(), removeEventListener: vi.fn(), addListener: vi.fn(), removeListener: vi.fn(), dispatchEvent: vi.fn(),
    })));
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [{
        id: 'spool-sync', name: 'Spool Sync', version: '1', description: '', docs_url: null, source: 'bundled',
        provides: [], requires: [], optional: [], defines: [], enabled: true, active: true, error: null,
        ui: { mode: 'page', nav_label: 'Spool Sync', nav_placement: 'settings', nav_icon: null, tabs: [] },
      }], selections: {} }), { status: 200 }));
      return Promise.resolve(new Response('{}', { status: 200 }));
    }));

    const { container } = render(<SettingsScreen />, { wrapper });
    const picker = await screen.findByRole('combobox', { name: /settings section/i });
    expect(screen.getByRole('option', { name: 'Spool Sync' })).toHaveValue('/plugins/spool-sync');
    expect(container.querySelector('.settings-tabs')).toBeNull();
    expect(picker).toHaveValue('/settings/tags');
  });

  it('shows only the wired nav items (no General / Data & backup)', () => {
    render(<SettingsScreen />, { wrapper });
    expect(screen.getAllByText('Tags').length).toBeGreaterThan(0);
    expect(screen.getByText('Print defaults')).toBeTruthy();
    expect(screen.getByText('Filament inventory')).toBeTruthy();
    expect(screen.getByText('Plugins')).toBeTruthy();
    expect(screen.queryByText('Spoolman')).toBeNull();
    expect(screen.getByText('About')).toBeTruthy();
    expect(screen.queryByText('General')).toBeNull();
    expect(screen.queryByText('Data & backup')).toBeNull();
  });

  it('Print defaults shows the wired queue-check-interval control', async () => {
    const user = userEvent.setup();
    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /print defaults/i }));
    await waitFor(() => expect(screen.getByText('Queue check interval')).toBeTruthy());
  });

  it('Print defaults Display name field loads, saves on blur, and clears when blanked', async () => {
    const user = userEvent.setup();
    const putBodies: unknown[] = [];
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/settings/queue') && init?.method === 'PUT') {
        putBodies.push(JSON.parse(init.body as string));
        return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      }
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: 'Workshop Lead' }), { status: 200 }));
      return Promise.resolve(new Response('{}', { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /print defaults/i }));

    const input = await screen.findByPlaceholderText<HTMLInputElement>('e.g. Workshop Lead');
    await waitFor(() => expect(input.value).toBe('Workshop Lead'));

    await user.clear(input);
    input.blur();

    await waitFor(() => expect(putBodies).toContainEqual({ operator_name: '' }));
  });

  it('About page renders the injected app version and no Released/Channel tiles', async () => {
    const user = userEvent.setup();
    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /about/i }));
    await waitFor(() => expect(screen.getByText('0.1.0')).toBeTruthy());
    expect(screen.queryByText('Released')).toBeNull();
    expect(screen.queryByText('Channel')).toBeNull();
  });

  it('About page shows the short commit sha of the running server', async () => {
    const user = userEvent.setup();
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url === '/api/v1/health') {
        return Promise.resolve(new Response(JSON.stringify({ status: 'ok', version: '0.1.0', git_sha: 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678' }), { status: 200 }));
      }
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      return Promise.resolve(new Response('{}', { status: 200 }));
    }));
    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /about/i }));
    await waitFor(() => expect(screen.getByText('a1b2c3d')).toBeTruthy());
    expect(screen.getByText('Commit')).toBeTruthy();
  });

  it('has no aside sub-nav column', () => {
    const { container } = render(<SettingsScreen />, { wrapper });
    expect(container.querySelector('aside')).toBeNull();
  });

  it('has mobile settings tab bar with page buttons', () => {
    const { container } = render(<SettingsScreen />, { wrapper });
    const tabBar = container.querySelector('.settings-tabs');
    expect(tabBar).not.toBeNull();
    expect(tabBar!.querySelector('[class*="settings-tab"]')).not.toBeNull();
  });

  it('renders estimates_enabled toggle in queue settings', async () => {
    const user = userEvent.setup();
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({
        check_interval_minutes: 5,
        operator_name: null,
        snapshot_interval_seconds: 2,
        estimates_enabled: false,
      }), { status: 200 }));
      return Promise.resolve(new Response('{}', { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /print defaults/i }));

    await waitFor(() => {
      expect(screen.getByText(/enable estimate generation/i)).toBeInTheDocument();
    });
  });

  it('ApiKeysPage: revoke requires confirm, API call not made if cancelled', async () => {
    const user = userEvent.setup();
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false);
    let revokeCalled = false;

    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/api/v1/api-keys') && url.includes('revoke')) {
        revokeCalled = true;
        return Promise.resolve(new Response('{}', { status: 200 }));
      }
      if (url.includes('/api/v1/api-keys')) {
        return Promise.resolve(new Response(JSON.stringify([{
          id: 1,
          name: 'Test Key',
          key_prefix: 'test_',
          scopes: ['jobs:read'],
          created_at: '2026-01-01T00:00:00Z',
          last_used_at: null,
          enabled: true,
        }]), { status: 200 }));
      }
      return Promise.resolve(new Response('{}', { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /api keys/i }));

    await waitFor(() => expect(screen.getByText('Test Key')).toBeInTheDocument());

    const revokeButton = screen.getByRole('button', { name: /revoke/i });
    await user.click(revokeButton);

    expect(confirmSpy).toHaveBeenCalledWith('Revoke access for the key "Test Key"?');
    expect(revokeCalled).toBe(false);

    confirmSpy.mockRestore();
  });

  it('ApiKeysPage: Create key button disabled until scopes selected', async () => {
    const user = userEvent.setup();
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/api/v1/api-keys')) return Promise.resolve(new Response('[]', { status: 200 }));
      return Promise.resolve(new Response('{}', { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /api keys/i }));

    // Click the Create key button in the header
    const headerCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    await user.click(headerCreateButtons[0]!);

    // Fill in the name field
    const nameInput = screen.getByPlaceholderText<HTMLInputElement>(/e\.g\. Ordinus/i);
    await user.type(nameInput, 'Test Key');

    // Get the modal Create button (should still be disabled - no scopes)
    const allCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    const modalCreateButton = allCreateButtons[allCreateButtons.length - 1] as HTMLButtonElement;
    expect(modalCreateButton.disabled).toBe(true);

    // Select a scope to enable the button
    const firstCheckbox = screen.getAllByRole('checkbox')[0];
    await user.click(firstCheckbox!);

    // Button should now be enabled
    expect(modalCreateButton.disabled).toBe(false);
  });

  it('ApiKeysPage: "All scopes" preset enables Create button', async () => {
    const user = userEvent.setup();
    const allScopes = ['files:read', 'files:write', 'jobs:read', 'jobs:write', 'printers:read', 'printers:write', 'printers:control', 'queue:read', 'queue:write', 'fleet:read'];
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/api/v1/api-keys/scopes')) return Promise.resolve(new Response(JSON.stringify(allScopes), { status: 200 }));
      if (url.includes('/api/v1/api-keys')) return Promise.resolve(new Response('[]', { status: 200 }));
      return Promise.resolve(new Response('{}', { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /api keys/i }));
    const headerCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    await user.click(headerCreateButtons[0]!);
    await user.type(screen.getByPlaceholderText(/e\.g\. Ordinus/i), 'Test Key');

    const allScopesButton = screen.getByRole('button', { name: /all scopes/i });
    await user.click(allScopesButton);

    const allCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    const modalCreateButton = allCreateButtons[allCreateButtons.length - 1] as HTMLButtonElement;
    await waitFor(() => expect(modalCreateButton.disabled).toBe(false));
  });

  it('ApiKeysPage: "Read-only" preset enables Create button with subset of scopes', async () => {
    const user = userEvent.setup();
    const allScopes = ['files:read', 'files:write', 'jobs:read', 'jobs:write', 'printers:read', 'printers:write', 'printers:control', 'queue:read', 'queue:write', 'fleet:read'];
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/api/v1/api-keys/scopes')) return Promise.resolve(new Response(JSON.stringify(allScopes), { status: 200 }));
      if (url.includes('/api/v1/api-keys')) return Promise.resolve(new Response('[]', { status: 200 }));
      return Promise.resolve(new Response('{}', { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /api keys/i }));
    const headerCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    await user.click(headerCreateButtons[0]!);
    await user.type(screen.getByPlaceholderText(/e\.g\. Ordinus/i), 'Test Key');

    const readOnlyButton = screen.getByRole('button', { name: /read-only/i });
    await user.click(readOnlyButton);

    const allCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    const modalCreateButton = allCreateButtons[allCreateButtons.length - 1] as HTMLButtonElement;
    await waitFor(() => expect(modalCreateButton.disabled).toBe(false));
  });

  it('CreateKeyModal successful submission: calls createApiKey and fires onCreated', async () => {
    const user = userEvent.setup();
    const allScopes = ['files:read', 'jobs:read', 'printers:read', 'queue:read'];
    let createCalled = false;
    let createArgs: { name: string; scopes: string[] } | null = null;

    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/api/v1/api-keys/scopes')) return Promise.resolve(new Response(JSON.stringify(allScopes), { status: 200 }));
      if (url.includes('/api/v1/api-keys') && init?.method === 'POST') {
        createCalled = true;
        createArgs = jsonBodyOf<{ name: string; scopes: string[] }>(init);
        return Promise.resolve(new Response(JSON.stringify({
          id: 1,
          name: 'Test Key',
          key: 'thms_secret_key_12345',
          key_prefix: 'thms_',
          scopes: ['files:read', 'jobs:read'],
          created_at: '2026-01-01T00:00:00Z',
        }), { status: 201 }));
      }
      if (url.includes('/api/v1/api-keys')) return Promise.resolve(new Response('[]', { status: 200 }));
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /api keys/i }));
    const headerCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    await user.click(headerCreateButtons[0]!);

    const nameInput = screen.getByPlaceholderText<HTMLInputElement>(/e\.g\. Ordinus/i);
    await user.type(nameInput, 'Test Key');

    const checkboxes = screen.getAllByRole('checkbox');
    await user.click(checkboxes[0]!); // Select first scope
    await user.click(checkboxes[1]!); // Select second scope

    const allCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    const modalCreateButton = allCreateButtons[allCreateButtons.length - 1];
    await user.click(modalCreateButton!);

    await waitFor(() => expect(createCalled).toBe(true));
    expect(createArgs).toEqual({ name: 'Test Key', scopes: expect.any(Array) as string[] });
    await waitFor(() => expect(screen.getByText(/Key created/)).toBeInTheDocument());
  });

  it('RevealKeyDialog: renders key field and copy button works', async () => {
    const user = userEvent.setup();
    const allScopes = ['files:read', 'jobs:read'];
    const clipboardSpy = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined);

    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/api/v1/api-keys/scopes')) return Promise.resolve(new Response(JSON.stringify(allScopes), { status: 200 }));
      if (url.includes('/api/v1/api-keys') && init?.method === 'POST') {
        return Promise.resolve(new Response(JSON.stringify({
          id: 1,
          name: 'Test Key',
          key: 'thms_secret_key_12345',
          key_prefix: 'thms_',
          scopes: ['files:read', 'jobs:read'],
          created_at: '2026-01-01T00:00:00Z',
        }), { status: 201 }));
      }
      if (url.includes('/api/v1/api-keys')) return Promise.resolve(new Response('[]', { status: 200 }));
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /api keys/i }));
    const headerCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    await user.click(headerCreateButtons[0]!);

    await user.type(screen.getByPlaceholderText(/e\.g\. Ordinus/i), 'Test Key');
    const checkboxes = screen.getAllByRole('checkbox');
    await user.click(checkboxes[0]!);

    const allCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    const modalCreateButton = allCreateButtons[allCreateButtons.length - 1];
    await user.click(modalCreateButton!);

    await waitFor(() => expect(screen.getByText(/Key created/)).toBeInTheDocument());

    const keyField = screen.getByDisplayValue<HTMLInputElement>('thms_secret_key_12345');
    expect(keyField).toBeInTheDocument();
    expect(keyField.readOnly).toBe(true);

    const copyButton = screen.getByRole('button', { name: /copy/i });
    await user.click(copyButton);

    expect(clipboardSpy).toHaveBeenCalledWith('thms_secret_key_12345');

    clipboardSpy.mockRestore();
  });

  it('RevealKeyDialog: Done button closes dialog', async () => {
    const user = userEvent.setup();
    const allScopes = ['files:read', 'jobs:read'];

    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/api/v1/api-keys/scopes')) return Promise.resolve(new Response(JSON.stringify(allScopes), { status: 200 }));
      if (url.includes('/api/v1/api-keys') && init?.method === 'POST') {
        return Promise.resolve(new Response(JSON.stringify({
          id: 1,
          name: 'Test Key',
          key: 'thms_secret_key_12345',
          key_prefix: 'thms_',
          scopes: ['files:read', 'jobs:read'],
          created_at: '2026-01-01T00:00:00Z',
        }), { status: 201 }));
      }
      if (url.includes('/api/v1/api-keys')) return Promise.resolve(new Response('[]', { status: 200 }));
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /api keys/i }));
    const headerCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    await user.click(headerCreateButtons[0]!);

    await user.type(screen.getByPlaceholderText(/e\.g\. Ordinus/i), 'Test Key');
    const checkboxes = screen.getAllByRole('checkbox');
    await user.click(checkboxes[0]!);

    const allCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    const modalCreateButton = allCreateButtons[allCreateButtons.length - 1];
    await user.click(modalCreateButton!);

    await waitFor(() => expect(screen.getByText(/Key created/)).toBeInTheDocument());

    const doneButton = screen.getByRole('button', { name: /Done/i });
    await user.click(doneButton);

    await waitFor(() => expect(screen.queryByText(/Key created/)).not.toBeInTheDocument());
  });

  it('Revoke SUCCESS path: confirms, makes API call, and refetches list', async () => {
    const user = userEvent.setup();
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
    let revokeCalled = false;

    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/api/v1/api-keys') && url.includes('revoke') && init?.method === 'POST') {
        revokeCalled = true;
        return Promise.resolve(new Response('{}', { status: 200 }));
      }
      if (url.includes('/api/v1/api-keys')) {
        return Promise.resolve(new Response(JSON.stringify([{
          id: 1,
          name: 'Test Key',
          key_prefix: 'test_',
          scopes: ['jobs:read'],
          created_at: '2026-01-01T00:00:00Z',
          last_used_at: null,
          enabled: revokeCalled ? false : true,
        }]), { status: 200 }));
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /api keys/i }));

    await waitFor(() => expect(screen.getByText('Test Key')).toBeInTheDocument());

    const revokeButton = screen.getByRole('button', { name: /revoke/i });
    await user.click(revokeButton);

    expect(confirmSpy).toHaveBeenCalledWith('Revoke access for the key "Test Key"?');
    expect(revokeCalled).toBe(true);

    // After revoke, the key should show as Revoked and have Delete button instead of Revoke
    await waitFor(() => expect(screen.getByRole('button', { name: /delete/i })).toBeInTheDocument());
    expect(screen.queryByRole('button', { name: /revoke/i })).not.toBeInTheDocument();

    confirmSpy.mockRestore();
  });

  it('Create key error handling: failed API call shows error in modal', async () => {
    const user = userEvent.setup();
    const allScopes = ['files:read', 'jobs:read'];

    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/api/v1/api-keys/scopes')) return Promise.resolve(new Response(JSON.stringify(allScopes), { status: 200 }));
      if (url.includes('/api/v1/api-keys') && init?.method === 'POST') {
        return Promise.resolve(new Response(JSON.stringify({ detail: 'Duplicate key name' }), { status: 400 }));
      }
      if (url.includes('/api/v1/api-keys')) return Promise.resolve(new Response('[]', { status: 200 }));
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /api keys/i }));
    const headerCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    await user.click(headerCreateButtons[0]!);

    await user.type(screen.getByPlaceholderText(/e\.g\. Ordinus/i), 'Test Key');
    const checkboxes = screen.getAllByRole('checkbox');
    await user.click(checkboxes[0]!);

    const allCreateButtons = screen.getAllByRole('button', { name: /create key/i });
    const modalCreateButton = allCreateButtons[allCreateButtons.length - 1];
    await user.click(modalCreateButton!);

    await waitFor(() => expect(screen.getByText(/Duplicate key name/i)).toBeInTheDocument());
  });

  it('WebhookPage: saving without touching the secret field leaves the saved secret unchanged', async () => {
    const user = userEvent.setup();
    let putBody: Record<string, unknown> | null = null;

    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/settings/webhook')) {
        if (init?.method === 'PUT') {
          putBody = jsonBodyOf(init);
          return Promise.resolve(new Response(JSON.stringify({ url: putBody!.url, has_secret: true, events: putBody!.events, enabled: true }), { status: 200 }));
        }
        return Promise.resolve(new Response(JSON.stringify({ url: 'https://example.com/hook', has_secret: true, events: ['job.complete'], enabled: true }), { status: 200 }));
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /webhooks/i }));
    await waitFor(() => expect(screen.getByDisplayValue('https://example.com/hook')).toBeInTheDocument());

    await user.click(screen.getByRole('button', { name: /^save$/i }));

    await waitFor(() => expect(putBody).not.toBeNull());
    expect(putBody).not.toHaveProperty('secret');
  });

  it('WebhookPage: clearing the secret field and saving sends an empty string to clear it', async () => {
    const user = userEvent.setup();
    let putBody: Record<string, unknown> | null = null;

    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/settings/webhook')) {
        if (init?.method === 'PUT') {
          putBody = jsonBodyOf(init);
          return Promise.resolve(new Response(JSON.stringify({ url: putBody!.url, has_secret: false, events: putBody!.events, enabled: true }), { status: 200 }));
        }
        return Promise.resolve(new Response(JSON.stringify({ url: 'https://example.com/hook', has_secret: true, events: ['job.complete'], enabled: true }), { status: 200 }));
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /webhooks/i }));
    await waitFor(() => expect(screen.getByDisplayValue('https://example.com/hook')).toBeInTheDocument());

    const secretInput = screen.getByPlaceholderText('••••••••');
    await user.type(secretInput, 'x');
    await user.clear(secretInput);
    await user.click(screen.getByRole('button', { name: /^save$/i }));

    await waitFor(() => expect(putBody).not.toBeNull());
    expect(putBody!.secret).toBe('');
  });

  it('WebhookPage: saving without editing the (masked) URL omits url so the stored one is kept', async () => {
    const user = userEvent.setup();
    let putBody: Record<string, unknown> | null = null;

    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/settings/webhook')) {
        if (init?.method === 'PUT') {
          putBody = jsonBodyOf(init);
          return Promise.resolve(new Response(JSON.stringify({ url: null, has_secret: true, events: putBody!.events, enabled: true }), { status: 200 }));
        }
        return Promise.resolve(new Response(JSON.stringify({ url: 'https://example.com/hook?token=***', has_secret: true, events: ['job.complete'], enabled: true }), { status: 200 }));
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /webhooks/i }));
    await screen.findByDisplayValue('https://example.com/hook?token=***');

    await user.click(screen.getByRole('button', { name: /^save$/i }));

    await waitFor(() => expect(putBody).not.toBeNull());
    expect(putBody).not.toHaveProperty('url');
  });

  it('WebhookPage: clearing the URL field sends an empty string, not null', async () => {
    const user = userEvent.setup();
    let putBody: Record<string, unknown> | null = null;

    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.includes('/api/v1/tags')) return Promise.resolve(new Response('[]', { status: 200 }));
      if (url.includes('/settings/queue')) return Promise.resolve(new Response(JSON.stringify({ check_interval_minutes: 5, operator_name: null }), { status: 200 }));
      if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
      if (url.includes('/settings/webhook')) {
        if (init?.method === 'PUT') {
          putBody = jsonBodyOf(init);
          return Promise.resolve(new Response(JSON.stringify({ url: null, has_secret: true, events: putBody!.events, enabled: true }), { status: 200 }));
        }
        return Promise.resolve(new Response(JSON.stringify({ url: 'https://example.com/hook?token=***', has_secret: true, events: ['job.complete'], enabled: true }), { status: 200 }));
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    }));

    render(<SettingsScreen />, { wrapper });
    await user.click(screen.getByRole('button', { name: /webhooks/i }));
    const input = await screen.findByDisplayValue('https://example.com/hook?token=***');
    await user.clear(input);
    await user.click(screen.getByRole('button', { name: /^save$/i }));

    await waitFor(() => expect(putBody).not.toBeNull());
    expect(putBody!.url).toBe('');
  });
});
