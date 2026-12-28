// Fleet: the edit-printer dialog (connection, profiles, loaded filament slots, delete).
import { useState, useEffect } from 'react';
import { Icons } from '../../components/icons';
import { Toggle } from '../../components/settingsUi';
import type { Printer } from '../../data/types';
import {
  fetchPrinter,
  updatePrinter,
  deletePrinter,
  testConnection,
  printerSlicerPatch,
  type PrinterType,
  type ApiPrinter,
  type PrinterSlicerDraft,
} from '../../api/printers';
import { PrinterTopologyPanel } from '../../components/PrinterTopologyPanel';
import { PrinterSlicerSettings } from '../../components/PrinterSlicerSettings';
import { scalarText } from '../../lib/scalarText';
import { getSlicerVersions, installedVersions } from '../../api/slicerVersions';
import { asPrinterId } from '../../api/ids';
import { getPrinterProfiles } from '../../api/queue';

export function EditPrinterModal({ printer: p, printerTypes, onSaved, onDeleted, onClose }: {
  printer: Printer;
  printerTypes: PrinterType[];
  onSaved: () => void;
  onDeleted: () => void;
  onClose: () => void;
}) {
  const [draftName, setDraftName] = useState(p.name);
  const [draftConn, setDraftConn] = useState<Record<string, string>>({});
  const [slicing, setSlicing] = useState<PrinterSlicerDraft>({});
  const [apiPrinter, setApiPrinter] = useState<ApiPrinter | null>(null);
  const [defaultProcess, setDefaultProcess] = useState('');  // '' = none
  const [processProfiles, setProcessProfiles] = useState<string[]>([]);
  const [noSnapshotsWhileIdle, setNoSnapshotsWhileIdle] = useState(false);
  const [machineRate, setMachineRate] = useState('');   // '' = use the shop rate
  const [heatWatts, setHeatWatts] = useState('');       // BIZ-412: '' = the default estimate
  const [powerCircuit, setPowerCircuit] = useState(''); // '' = the default circuit
  const [pinnedVersion, setPinnedVersion] = useState(''); // BIZ-416: '' = slice with the provider's default release
  const [versions, setVersions] = useState<string[]>([]);
  const [defaultVersion, setDefaultVersion] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loaded, setLoaded] = useState(false);   // Save stays off until the printer's real values are in the form
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; error?: string | null } | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const printerType = printerTypes.find(t => t.plugin_id === p.pluginId);

  useEffect(() => {
    fetchPrinter(asPrinterId(Number(p.id)))
      .then(api => {
        const conn: Record<string, string> = {};
        for (const [k, v] of Object.entries(api.connection_config)) {
          conn[k] = scalarText(v) ?? '';
        }
        setDraftConn(conn);
        setApiPrinter(api);
        setSlicing({
          nozzle_variant: api.nozzle_variant ?? null,
          preferred_slicer_plugin_id: api.preferred_slicer_plugin_id ?? null,
          machine_profile_override: api.machine_profile_override ?? null,
        });
        setDefaultProcess(api.default_process_profile ?? '');
        setNoSnapshotsWhileIdle(api.no_snapshots_while_idle ?? false);
        setMachineRate(api.machine_rate_per_hour != null ? String(api.machine_rate_per_hour) : '');
        setHeatWatts(api.heat_watts != null ? String(api.heat_watts) : '');
        setPowerCircuit(api.power_circuit ?? '');
        setPinnedVersion(api.pinned_slicer_version ?? '');
        setLoaded(true);
      })
      .catch(console.error)
      .finally(() => setLoading(false));
  }, [p.id]);

  useEffect(() => {
    let alive = true;
    getPrinterProfiles(asPrinterId(Number(p.id)))
      .then(r => { if (alive) setProcessProfiles(r.print_profiles ?? []); })
      .catch(() => { /* catalog unavailable: the stored default still shows */ });
    return () => { alive = false; };
  }, [p.id]);

  useEffect(() => {
    getSlicerVersions()
      .then(v => {
        setVersions(installedVersions(v));
        setDefaultVersion(v.providers.find(x => x.default)?.default ?? null);
      })
      .catch(() => { /* the sidecar is optional here: the field still shows the current pin */ });
  }, []);

  const runTestConnection = async () => {
    if (!printerType) return;
    setTesting(true);
    setTestResult(null);
    try {
      const result = await testConnection({ printer_type: p.pluginId ?? p.model, connection_config: draftConn });
      setTestResult(result);
    } catch (e) {
      setTestResult({ ok: false, error: e instanceof Error ? e.message : 'Test failed' });
    } finally {
      setTesting(false);
    }
  };

  const save = async () => {
    if (!apiPrinter) return;
    setSaving(true);
    setError(null);
    try {
      await updatePrinter(asPrinterId(Number(p.id)), {
        name: draftName,
        connection_config: draftConn,
        ...printerSlicerPatch(slicing, apiPrinter),
        default_process_profile: defaultProcess || null,
        no_snapshots_while_idle: noSnapshotsWhileIdle,
        machine_rate_per_hour: machineRate.trim() === '' ? null : Number(machineRate),
        heat_watts: heatWatts.trim() === '' ? null : Math.round(Number(heatWatts)),
        power_circuit: powerCircuit.trim() || null,
        pinned_slicer_version: pinnedVersion || null,
      });
      onSaved();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed');
      setSaving(false);
    }
  };

  const handleDelete = async () => {
    if (!confirmDelete) { setConfirmDelete(true); return; }
    try {
      await deletePrinter(asPrinterId(Number(p.id)));
      onDeleted();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Delete failed');
      setConfirmDelete(false);
    }
  };

  return (
    <div onClick={onClose} style={{
      position: 'fixed', inset: 0,
      background: 'var(--scrim)', backdropFilter: 'blur(4px)',
      zIndex: 100, display: 'grid', placeItems: 'center', padding: 24,
    }}>
      <div onClick={e => e.stopPropagation()} className="card" style={{
        width: 'min(640px, 100%)', maxHeight: '90vh', overflowY: 'auto',
        padding: 0, borderColor: 'var(--border-3)',
        boxShadow: '0 20px 60px -20px rgba(0,0,0,0.7), 0 0 0 1px var(--accent-glow)',
      }}>
        <div className="row between" style={{
          padding: '16px 20px', borderBottom: '1px solid var(--border-1)',
          alignItems: 'center', background: 'var(--bg-2)',
        }}>
          <div className="row gap-3">
            <div style={{
              width: 36, height: 36, borderRadius: 8,
              background: `linear-gradient(135deg, ${p.accent}33, transparent)`,
              border: '1px solid var(--border-1)', display: 'grid', placeItems: 'center',
            }}>
              <span className="mono tiny" style={{ color: p.accent }}>{p.badge}</span>
            </div>
            <div className="col">
              <div className="tag-key">Edit printer</div>
              <div style={{ fontSize: 16, fontWeight: 600, letterSpacing: '-0.01em' }}>{p.name}</div>
            </div>
          </div>
          <button className="btn ghost icon sm" onClick={onClose}>{Icons.x}</button>
        </div>

        <div className="col gap-5" style={{ padding: 20 }}>
          <PrinterTopologyPanel printerId={asPrinterId(Number(p.id))} initial={apiPrinter?.topology} />
          <div className="col gap-2">
            <div className="tag-key">Identity</div>
            <label className="label">Name</label>
            <input className="input" value={draftName} onChange={e => setDraftName(e.target.value)} />
            <div className="row gap-4" style={{ marginTop: 4 }}>
              {[
                { label: 'Type', value: printerType?.display_name ?? p.model },
                { label: 'Printer ID', value: p.id },
              ].map(kv => (
                <div key={kv.label} className="col">
                  <span className="tag-key" style={{ fontSize: 9.5 }}>{kv.label}</span>
                  <span className="small mono" style={{ marginTop: 2 }}>{kv.value}</span>
                </div>
              ))}
            </div>
          </div>

          <div className="col gap-3">
            <div className="tag-key">Connection</div>
            {loading ? (
              <div className="tiny muted">Loading connection settings…</div>
            ) : printerType ? (
              <>
                {printerType.connection_fields.map(field => (
                  <div key={field.name} className="col gap-1">
                    <label className="label">{field.label}{field.required ? ' *' : ''}</label>
                    <input
                      className="input mono"
                      type={field.field_type === 'password' ? 'password' : 'text'}
                      value={draftConn[field.name] ?? ''}
                      onChange={e => {
                        setDraftConn(prev => ({ ...prev, [field.name]: e.target.value }));
                        setTestResult(null);
                      }}
                      placeholder={field.placeholder || String(field.default ?? '')}
                    />
                    {field.help_text && <div className="tiny muted">{field.help_text}</div>}
                  </div>
                ))}
                <div className="row gap-3" style={{ alignItems: 'center', paddingTop: 4 }}>
                  <button
                    className="btn sm"
                    disabled={testing || saving}
                    onClick={() => void runTestConnection()}
                    style={{ width: 'fit-content' }}
                  >
                    {testing ? 'Testing…' : <>{Icons.link} Test connection</>}
                  </button>
                  {testResult && (
                    <span className="small" style={{ color: testResult.ok ? 'var(--ok)' : 'var(--err)' }}>
                      {testResult.ok ? 'Connected' : (testResult.error ?? 'Could not connect')}
                    </span>
                  )}
                </div>
              </>
            ) : (
              <div className="tiny muted">Unknown printer type — connection fields unavailable.</div>
            )}
          </div>

          {loaded && apiPrinter && (
            <PrinterSlicerSettings printer={apiPrinter} value={slicing} onChange={setSlicing} />
          )}

          <div className="col gap-2">
            <label className="tag-key" htmlFor="default-process">Default process profile</label>
            <select id="default-process" className="select" disabled={!loaded} value={defaultProcess}
                    onChange={e => setDefaultProcess(e.target.value)}>
              <option value="">— none —</option>
              {defaultProcess && !processProfiles.includes(defaultProcess) && <option value={defaultProcess}>{defaultProcess}</option>}
              {processProfiles.map(n => <option key={n} value={n}>{n}</option>)}
            </select>
            <div className="tiny muted">Used by any job or print group set to “Printer default”.</div>
          </div>

          <div className="col gap-2">
            <div className="tag-key">Machine cost</div>
            <label className="label" htmlFor="machine-rate">Machine rate ($ per hour of print time)</label>
            <input id="machine-rate" className="input" type="number" min="0" step="0.01" style={{ maxWidth: 160 }}
                   placeholder="Shop rate" value={machineRate} onChange={e => setMachineRate(e.target.value)} />
            <div className="tiny muted">
              Leave blank to use the shop rate (Settings → Costs). Prices the completed jobs this printer ran in each project&apos;s expenses.
            </div>
          </div>

          <div className="col gap-2">
            <div className="tag-key">Power</div>
            <div className="row gap-3" style={{ flexWrap: 'wrap' }}>
              <div className="col gap-1">
                <label className="label" htmlFor="heat-watts">Heat-up draw (watts)</label>
                <input id="heat-watts" className="input" type="number" min="1" step="1" style={{ maxWidth: 160 }}
                       placeholder="350" value={heatWatts} onChange={e => setHeatWatts(e.target.value)} />
              </div>
              <div className="col gap-1">
                <label className="label" htmlFor="power-circuit">Power circuit</label>
                <input id="power-circuit" className="input" maxLength={40} style={{ maxWidth: 200 }}
                       placeholder="Shared" value={powerCircuit} onChange={e => setPowerCircuit(e.target.value)} />
              </div>
            </div>
            <div className="tiny muted">
              The power budget (Settings → Print defaults) limits how many printers heat up at once on each circuit.
            </div>
          </div>

          <div className="col gap-2">
            <div className="tag-key">Slicer version</div>
            <select id="slicer-version" className="select" aria-label="Slicer version" style={{ maxWidth: 260 }}
                    value={pinnedVersion} onChange={e => setPinnedVersion(e.target.value)}>
              <option value="">Default{defaultVersion ? ` (${defaultVersion})` : ''}</option>
              {versions.map(v => <option key={v} value={v}>{v}</option>)}
              {pinnedVersion && !versions.includes(pinnedVersion) && (
                <option value={pinnedVersion}>{pinnedVersion} (not installed)</option>
              )}
            </select>
            <div className="tiny muted">
              Pin to keep slicing with one release when the default is upgraded; its saved slices stay current.
            </div>
          </div>

          <div className="col gap-2">
            <div className="tag-key">Availability</div>
            <span className="tiny muted">When this printer takes queue work is set by an availability schedule (Settings → Schedules).</span>
          </div>

          <div className="col gap-2">
            <div className="tag-key">Camera</div>
            <div className="row gap-3">
              <Toggle checked={noSnapshotsWhileIdle} onChange={setNoSnapshotsWhileIdle} label="No snapshots while idle" />
              <div className="col">
                <span className="small fw-500">No snapshots while idle</span>
                <span className="tiny muted">Pause camera polling when this printer is not printing. Saves resources on printers that are often idle.</span>
              </div>
            </div>
          </div>

          {error && <div className="tiny text-err">{error}</div>}
        </div>

        <div className="row between" style={{
          padding: '14px 20px', borderTop: '1px solid var(--border-1)',
          background: 'var(--bg-2)', alignItems: 'center',
        }}>
          {confirmDelete ? (
            <div className="row gap-2">
              <span className="small text-err">Remove printer?</span>
              <button className="btn ghost sm text-err" onClick={() => void handleDelete()}>
                {Icons.trash} Confirm
              </button>
              <button className="btn ghost sm" onClick={() => setConfirmDelete(false)}>Cancel</button>
            </div>
          ) : (
            <button className="btn ghost sm text-err" onClick={() => void handleDelete()}>
              {Icons.trash} Remove printer
            </button>
          )}
          <div className="row gap-2">
            <button className="btn" onClick={onClose}>Cancel</button>
            <button className="btn primary" onClick={() => void save()} disabled={saving || !loaded}>
              {Icons.check} {saving ? 'Saving…' : 'Save changes'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

// ── Filament picker ──────────────────────────────────────────────────────────
