import { useCallback, useSyncExternalStore } from 'react';
import { api, apiFetch, errorInfo, makeRequest, uploadForm, type ErrorInfo } from './client';
import type { Refine, RequestSchemas, Schemas } from './schemaTypes';

export type PluginRenderer = 'default' | 'schema' | 'component';
// Several string-valued fields (`renderer`, `mode`, `status`, ...) are plain `string` in the OpenAPI schema; the backend only emits the values below.
/** `component` tabs: the registry key of the compiled-in component, and the capability feature the plugin must declare. */
export type PluginTab = Refine<Schemas['PluginUiTabOut'], { renderer: PluginRenderer; component?: string | null; requires?: string | null }>;
/** `redirects`: old absolute app URLs -> the tab of this plugin that replaced them. `connection_status`: the settings page shows a
 *  persistent connection-state pill (probed via the plugin's test endpoint on load). */
export type PluginUi = Refine<Schemas['PluginUiOut'], {
  mode: 'section' | 'page';
  nav_placement: 'settings' | 'main';
  tabs: PluginTab[];
  redirects?: { from: string; tab: string }[] | null;
  connection_status?: boolean | null;
}>;

/** A plugin may name why a connection test came out as it did. */
export type ConnectionState = 'unconfigured' | 'unavailable' | 'healthy';
/** The keys of a connection-test response the settings page's state pill reads. */
export type PluginTestResult = Refine<Schemas['PluginTestOut'], { message?: string | null; version?: string; state?: ConnectionState }>;
export type PluginConnectionResult = Pick<PluginTestResult, 'ok' | 'state'>;

/** `selected`: this plugin is the stored choice for the capability. `mode`: `routed` / `fan_out` capabilities have no single selected
 *  provider: every enabled one serves them. */
export type PluginProvides = Refine<Schemas['PluginProvideOut'], {
  mode?: 'exclusive' | 'routed' | 'choose_one' | 'fan_out';
  status: 'serving' | 'waiting' | 'error' | 'disabled' | 'none_selected' | 'no_provider' | 'dormant' | 'not_selected';
}>;
export type CapabilityRef = Schemas['PluginRefOut'];

export type PluginDiagnostic = Schemas['PluginDiagnosticOut'];

/** `can_test_connection` is false when the plugin has no connection of its own (a printer plugin: each printer has its own): no Test button.
 *  `loaded` is false for an installed package that is not running. `install`: what the installer knows about a non-bundled plugin; null
 *  for bundled ones. `diagnostics`: problems found with the plugin's declarative UI when it loaded. `enabled` is the plugin's own
 *  switch; `active` means serving at least one capability right now. `source`: bundled | upload | github. */
export type PluginSummary = Refine<Schemas['PluginSummaryOut'], {
  install: PluginInstall | null;
  provides: PluginProvides[];
  ui: PluginUi;
}>;

/** `secrets`: whether a value is stored per secret field (the value itself never leaves the server). `settings_schema_version`: version of
 *  the declarative settings contract the backend validated against; the page renders only version 1. */
export type PluginDetail = Refine<Schemas['PluginDetailOut'], {
  install: PluginInstall | null;
  provides: PluginProvides[];
  ui: PluginUi;
  settings: Record<string, unknown>;
  settings_schema: JsonSchema;
  state: Record<string, unknown>;
}>;

export interface JsonSchemaProperty {
  type?: string | string[];
  anyOf?: JsonSchemaProperty[];
  allOf?: JsonSchemaProperty[];
  $ref?: string;
  enum?: string[];
  title?: string;
  description?: string;
  default?: unknown;
  minimum?: number;
  maximum?: number;
  maxLength?: number;
  /** `array` settings: a fixed set of choices renders as checkboxes, anything else as a comma-separated list. */
  items?: JsonSchemaProperty;
}
export interface JsonSchema { properties?: Record<string, JsonSchemaProperty>; required?: string[]; $defs?: Record<string, JsonSchemaProperty> }

export type PluginInstall = Refine<Schemas['PluginInstallInfoOut'], { status: 'pending_restart' | 'active' | 'error' | 'pending_removal' }>;

export type PendingChange = Refine<Schemas['PluginPendingOut'], { change: 'install' | 'update' | 'uninstall' }>;

// `selections` is `Record<string, string>` in the schema but a capability with no provider selected is `null` here.
export type PluginList = Refine<Schemas['PluginsOut'], { plugins: PluginSummary[]; selections: Record<string, string | null>; pending?: PendingChange[] }>;

/** `secrets` is write-only: omit a key to keep the stored value, "" to clear it. */
export type PluginUpdate = RequestSchemas['PluginUpdate'];

/** The error every plugin call throws: the body's `detail`, else the plain-text body, else the status; carries `status`. */
function pluginError(e: ErrorInfo): Error {
  let body: unknown = e.text;
  try { body = JSON.parse(e.text); } catch { /* plain text */ }
  const detail = body && typeof body === 'object' ? (body as { detail?: unknown }).detail : null;
  return Object.assign(
    new Error(typeof detail === 'string' ? detail : typeof body === 'string' && body ? `${e.status} ${body}` : `${e.status}`),
    { status: e.status });
}

/** Typed calls to Themis's own plugin routes. */
export const typedPluginRequest = makeRequest(pluginError);

/** Untyped: plugin-mounted routes whose path a plugin names at runtime (schema tabs, plugin settings pages) have no entry in
 *  the OpenAPI schema, so they stay on `apiFetch`. */
async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await apiFetch(url, init);
  if (!resp.ok) {
    const text = await resp.text().catch(() => '');
    throw pluginError({ status: resp.status, statusText: resp.statusText, text, json: undefined });
  }
  return resp.json();
}

export const fetchPlugins = (): Promise<PluginList> => typedPluginRequest(api.GET('/api/v1/plugins'));
export const fetchPlugin = (id: string): Promise<PluginDetail> => typedPluginRequest(api.GET('/api/v1/plugins/{plugin_id}', { params: { path: { plugin_id: id } } }));

export async function updatePlugin(id: string, patch: PluginUpdate): Promise<PluginDetail> {
  const detail = await typedPluginRequest<PluginDetail>(api.PUT('/api/v1/plugins/{plugin_id}', { params: { path: { plugin_id: id } }, body: patch }));
  invalidatePlugins();
  return detail;
}

export async function testPlugin(id: string, draft: Pick<PluginUpdate, 'settings' | 'secrets'>): Promise<PluginTestResult> {
  return typedPluginRequest(api.POST('/api/v1/plugins/{plugin_id}/test', { params: { path: { plugin_id: id } }, body: draft }));
}

export async function setCapabilityProvider(capability: string, pluginId: string | null): Promise<{ capability: string; plugin_id: string | null; explicit: boolean }> {
  const r = await typedPluginRequest<{ capability: string; plugin_id: string | null; explicit: boolean }>(
    api.PUT('/api/v1/capabilities/{cap}/provider', { params: { path: { cap: capability } }, body: { plugin_id: pluginId } }));
  invalidatePlugins();
  return r;
}

/** The feature flags a plugin declares for `capability` (or, with no capability, for all of them). */
export function featuresOf(plugin: Pick<PluginSummary, 'provides'>, capability?: string): string[] {
  const entries = capability ? plugin.provides.filter(p => p.capability === capability) : plugin.provides;
  return [...new Set(entries.flatMap(p => p.features))];
}

// ---- installation (admin session only) ----

export type InstallPreview = Refine<Schemas['InstallPreviewDetailOut'], { source: 'upload' | 'github' }>;
type InstallPreviewResult = Refine<Schemas['InstallPreviewOut'], { preview: InstallPreview }>;
export interface GithubSource { repo_url: string; ref?: string; subdir?: string }

export async function previewUpload(file: File): Promise<InstallPreview> {
  const body = new FormData();
  body.append('file', file);
  return (await uploadForm<InstallPreviewResult>('/api/v1/plugins/install?preview=true', body, pluginError)).preview;
}
export async function previewGithub(src: GithubSource): Promise<InstallPreview> {
  return (await typedPluginRequest<InstallPreviewResult>(api.POST('/api/v1/plugins/install-from-github', { body: { ...src, preview: true } }))).preview;
}
export async function commitInstall(token: string): Promise<void> {
  await typedPluginRequest(api.POST('/api/v1/plugins/install/{token}/commit', { params: { path: { token } } }));
  invalidatePlugins();
}
export async function discardInstall(token: string): Promise<void> {
  await api.DELETE('/api/v1/plugins/install/{token}', { params: { path: { token } } });
}
export const checkPluginUpdates = (id: string): Promise<Schemas['UpdateCheckOut']> =>
  typedPluginRequest(api.GET('/api/v1/plugins/{plugin_id}/updates', { params: { path: { plugin_id: id } } }));
export async function previewUpgrade(id: string): Promise<InstallPreview> {
  return (await typedPluginRequest<InstallPreviewResult>(api.POST('/api/v1/plugins/{plugin_id}/upgrade', { params: { path: { plugin_id: id } }, body: { preview: true } }))).preview;
}
export async function rollbackPlugin(id: string): Promise<void> {
  await typedPluginRequest(api.POST('/api/v1/plugins/{plugin_id}/rollback', { params: { path: { plugin_id: id } } }));
  invalidatePlugins();
}
export async function uninstallPlugin(id: string, removeData: boolean): Promise<void> {
  await typedPluginRequest(api.DELETE('/api/v1/plugins/{plugin_id}', { params: { path: { plugin_id: id }, query: { remove_data: removeData } } }));
  invalidatePlugins();
}
export const fetchRestartStatus = (): Promise<Schemas['RestartStatusOut']> =>
  typedPluginRequest(api.GET('/api/v1/system/restart'));
/** How the restart screen waits for Themis to come back (a mutable object so tests can shorten it). */
export const RECONNECT = { pollMs: 1500 };

/** Poll `/api/v1/health` until Themis has gone down and come back up; resolves true then, false if `signal` aborts first. */
export async function waitForRestart(signal: AbortSignal): Promise<boolean> {
  let wentDown = false;
  for (let i = 0; i < 400 && !signal.aborted; i++) {            // ~10 minutes at the default interval
    await new Promise(r => setTimeout(r, RECONNECT.pollMs));
    if (signal.aborted) break;
    try {
      const r = await apiFetch('/api/v1/health');
      if (r.ok && wentDown) return true;
    } catch { wentDown = true; continue; }
    if (!wentDown && i >= 3) return true;                       // never saw it drop (a fast restart): assume it is back
  }
  return false;
}

/** Restart Themis (applies every pending change). Resolves `{printing}` instead of restarting when printers are busy and `force` is false. */
export async function restartThemis(force: boolean): Promise<{ restarting: boolean; printing?: string[] }> {
  const { response } = await api.POST('/api/v1/system/restart', { body: { force } });
  if (response.status === 409) {
    const body = (errorInfo(response).json ?? {}) as { detail?: { printers?: string[] } } | null;
    return { restarting: false, printing: body?.detail?.printers ?? [] };
  }
  if (!response.ok) throw new Error(`${response.status}`);
  return { restarting: true };
}

// ---- a tiny shared store: every hook sees the same list, and a change (provider switch, enable toggle) refreshes all ----

interface Store { data: PluginList | null; loaded: boolean }
let store: Store = { data: null, loaded: false };
let inflight: Promise<void> | null = null;
let stale = false;          // an invalidation arrived while a fetch was in flight: that fetch may predate the change
const listeners = new Set<() => void>();

function emit(next: Store) { store = next; listeners.forEach(l => l()); }

function load(): Promise<void> {
  if (!inflight) {
    stale = false;
    inflight = fetchPlugins()
      .then(data => emit({ data, loaded: true }))
      .catch(() => emit({ data: store.data, loaded: true }))      // unreachable / no permission: behave as "no plugins"
      .finally(() => { inflight = null; if (stale) void load(); });
  }
  return inflight;
}

/** Drop the cached plugin list and refetch (after a plugin or slot change). A fetch already in flight may have read the
 *  server before this change landed, so it is followed by a fresh one rather than reused as the answer. */
export function invalidatePlugins(): void {
  if (inflight) stale = true;
  void load();
}

/** Forget everything (tests). */
export function resetPluginStore(): void { store = { data: null, loaded: false }; inflight = null; stale = false; }

function subscribe(l: () => void) {
  listeners.add(l);
  if (!store.loaded && !inflight) void load();
  return () => { listeners.delete(l); };
}

// Stable empties: consumers put these in effect dependency lists, so a fresh [] / {} per render would loop.
const NO_PLUGINS: PluginSummary[] = [];
const NO_SELECTIONS: Record<string, string | null> = {};
const NO_PENDING: PendingChange[] = [];

export function usePlugins(): { plugins: PluginSummary[]; selections: Record<string, string | null>; pending: PendingChange[]; loaded: boolean; refresh: () => void } {
  const s = useSyncExternalStore(subscribe, () => store);
  const refresh = useCallback(() => invalidatePlugins(), []);
  return { plugins: s.data?.plugins ?? NO_PLUGINS, selections: s.data?.selections ?? NO_SELECTIONS, pending: s.data?.pending ?? NO_PENDING, loaded: s.loaded, refresh };
}

/** Plugins that contribute a navigation entry: installed AND running (not staged for removal or failed to load), enabled, and asking for
 *  their own page. A transient provider error does not hide the entry: the plugin's page is where the admin fixes it. */
export const navigablePlugins = (plugins: PluginSummary[]): PluginSummary[] =>
  plugins.filter(p => p.loaded !== false && p.enabled && p.ui.mode === 'page');

/** The plugin currently serving `capability` (selected, enabled, requirements met), or null. */
export function useCapabilityProvider(capability: string): PluginSummary | null {
  const { plugins } = usePlugins();
  return plugins.find(p => p.provides.some(x => x.capability === capability && x.status === 'serving')) ?? null;
}

/** Whether the provider serving `capability` offers `feature`. False with no provider, or while loading. */
export function useFeature(capability: string, feature: string): boolean {
  const provider = useCapabilityProvider(capability);
  return !!provider && featuresOf(provider, capability).includes(feature);
}

// ---- schema-renderer tabs (`renderer: 'schema'`): a UI the plugin describes, rendered by Themis ----

interface FieldBase {
  key: string; label: string; required?: boolean; help?: string;
  /** Show this field only while the named sibling holds `equals`. */
  visible_if?: { key: string; equals: string | number | boolean };
}
export type SchemaField =
  | (FieldBase & { type: 'text' | 'textarea'; max_length?: number })
  | (FieldBase & { type: 'number'; min?: number; max?: number })
  | (FieldBase & { type: 'checkbox' })
  | (FieldBase & { type: 'select'; options: { value: string; label: string }[] });

export type SchemaBlock =
  | { type: 'form'; title?: string; description?: string; load: string; save: string; fields: SchemaField[] }
  | { type: 'table'; title?: string; description?: string; data: string; columns: { key: string; label: string }[];
      create?: { path: string; label?: string; fields: SchemaField[] };
      row_actions?: { label: string; method: 'POST' | 'DELETE' | 'PATCH'; path: string; confirm?: string; body?: Record<string, unknown> }[];
      empty?: string };

export interface TabSchema { schema_version?: number; title?: string; blocks: SchemaBlock[] }

export const fetchTabSchema = (pluginId: string, tabId: string): Promise<TabSchema> =>
  typedPluginRequest(api.GET('/api/v1/plugins/{plugin_id}/ui/{tab_id}', { params: { path: { plugin_id: pluginId, tab_id: tabId } } }));

/** A path relative to the plugin's own API (under the plugin's id), as the schema names it. */
export function pluginPath(pluginId: string, path: string, vars?: Record<string, unknown>): string {
  const filled = path.replace(/\{(\w+)\}/g, (_m, k) => {
    const v = String(vars?.[k] ?? '');
    if (v === '' || v === '.' || v === '..') throw new Error(`Cannot build the request: the row has no usable value for {${k}}`);
    return encodeURIComponent(v);
  });
  return `/api/v1/plugins/${encodeURIComponent(pluginId)}/${filled.replace(/^\/+/, '')}`;
}

export const pluginRequest = request;
