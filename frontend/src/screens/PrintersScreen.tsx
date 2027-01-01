import { WaivedPartsCard } from '../components/WaivedPartsCard';
import { useState, useEffect, Fragment } from 'react';
import { Icons } from '../components/icons';
import { PrinterThumb, StatusPill, SectionHeader } from '../components/ui';
import {
  fetchPrinters,
  fetchPrinter,
  fetchPrinterTypes,
  createPrinter,
  updatePrinter,
  deletePrinter,
  testConnection,
  printerSlicerPatch,
  setSlotOnPrinter,
  slotWriteProblem,
  failedWrites,
  type SlotWrite,
  type ApiPrinter,
  type PrinterSlicerDraft,
  type PrinterType,
  type ConnectionField,
  type LoadedFilament,
  type DiscoveredPrinter,
} from '../api/printers';
import { PrinterTopologyPanel } from '../components/PrinterTopologyPanel';
import { PrinterSlicerSettings } from '../components/PrinterSlicerSettings';
import { ModelSlicerProfiles } from '../components/ModelSlicerProfiles';
import type { ModelSlicerProfile } from '../api/slicerProfiles';
import { getPrinterProfiles } from '../api/queue';
import { CAP, useInventory, useSpools } from '../api/inventory';
import { SlotSpoolPicker } from '../components/SlotSpoolPicker';
import { SliceOverridesEditor } from '../components/SliceOverridesEditor';
import { useSlotReport } from '../components/useSlotConflicts';
import { DiscoverPrinters } from '../components/DiscoverPrinters';
import { stripBlank } from '../components/quickAdd';
import { NEW_SLOT_COLOR } from '../data/helpers';
import { scalarText } from '../lib/scalarText';
import type { PrinterId } from '../api/ids';
import { swatchBackground } from '../lib/filamentColor';

// ---------------------------------------------------------------------------
// Constants + small components
// ---------------------------------------------------------------------------

function SlotSwatch({ color, name, type }: { color: string; name: string; type: string }) {
  return (
    <div
      title={`${name} (${type})`}
      style={{
        width: 16,
        height: 16,
        borderRadius: '50%',
        background: swatchBackground(color) ?? color,
        border: '1px solid var(--border-2)',
        flexShrink: 0,
        display: 'inline-block',
      }}
    />
  );
}

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type ConnStatus = 'idle' | 'testing' | 'success' | 'error';

/** Models a user may add: the registry's enabled subset whose plugin is enabled (the API lists the rest, the wizard does not). */
const addable = (types: PrinterType[]) => types.filter(t => t.plugin_enabled && t.model_enabled);

function manufacturersOf(types: PrinterType[]): { id: string; name: string }[] {
  const seen = new Map<string, string>();
  for (const t of addable(types)) if (!seen.has(t.manufacturer_id)) seen.set(t.manufacturer_id, t.manufacturer_name);
  return [...seen].map(([id, name]) => ({ id, name }));
}

const modelsOf = (types: PrinterType[], manufacturerId: string) =>
  addable(types).filter(t => t.manufacturer_id === manufacturerId);

/** The same model offered by several plugins (native vs modified firmware) is told apart by its plugin. */
function modelLabel(t: PrinterType, all: PrinterType[]): string {
  const offeredByMany = addable(all).filter(o => o.manufacturer_id === t.manufacturer_id && o.model_id === t.model_id).length > 1;
  return offeredByMany ? `${t.display_name} (${t.plugin_id})` : t.display_name;
}

const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, '');

/** The declared model an announcement's model text names: an exact match, else the longest declared name the text contains
 *  ("X1 / X1 Carbon" -> "X1 Carbon"). No match returns undefined — never a guess. */
function matchModel(candidates: PrinterType[], model: string | null): PrinterType | undefined {
  if (!model) return undefined;
  const m = norm(model);
  const exact = candidates.find(t => norm(t.display_name) === m);
  if (exact) return exact;
  return candidates
    .filter(t => norm(t.display_name) !== '' && m.includes(norm(t.display_name)))
    .sort((a, b) => norm(b.display_name).length - norm(a.display_name).length)[0];
}

const sameModel = (t: PrinterType, p: { plugin_id: string | null; manufacturer_id: string | null; model_id: string | null }) =>
  t.plugin_id === p.plugin_id && t.manufacturer_id === p.manufacturer_id && t.model_id === p.model_id;

interface WizardData {
  printerType: PrinterType | null;
  nickname: string;
  connectionConfig: Record<string, string>;
  /** A custom (user-defined) model only: the bed the user states, as typed. Blank = the model's placeholder. */
  bedX?: string;
  bedY?: string;
}

/** The connection values to send: what the user typed plus the form's defaults for anything left untouched, so a default the form
 *  SHOWS (e.g. a declared model's toolhead count) is the value that is stored. */
function withDefaults(type: PrinterType, typed: Record<string, string>): Record<string, string> {
  const out = { ...typed };
  for (const f of type.connection_fields) {
    if (out[f.name] === undefined && f.default != null) out[f.name] = String(f.default);
  }
  return out;
}

const positive = (v: string | undefined, fallback: number): number => {
  const n = Number(v ?? '');
  return Number.isFinite(n) && n > 0 ? n : fallback;
};

// ---------------------------------------------------------------------------
// EditForm — inline edit for an existing printer
// ---------------------------------------------------------------------------

export function EditForm({
  printer,
  types,
  onSave,
  onCancel,
}: {
  printer: ApiPrinter;
  types: PrinterType[];
  onSave: () => void;
  onCancel: () => void;
}) {
  const ptype = types.find(t => t.plugin_id === printer.plugin_id);       // every model of a plugin shares its connection form
  const [name, setName] = useState(printer.name);
  const [config, setConfig] = useState<Record<string, string>>(
    Object.fromEntries(
      Object.entries(printer.connection_config).map(([k, v]) => [k, String(v)])
    )
  );
  const [slots, setSlots] = useState<LoadedFilament[]>(printer.loaded_filaments ?? []);
  const [slicing, setSlicing] = useState<PrinterSlicerDraft>({
    nozzle_variant: printer.nozzle_variant ?? null,
    preferred_slicer_plugin_id: printer.preferred_slicer_plugin_id ?? null,
    machine_profile_override: printer.machine_profile_override ?? null,
  });
  const [buildPlate, setBuildPlate] = useState<string>(printer.build_plate_type ?? '');
  const [sliceOverrides, setSliceOverrides] = useState<Record<string, string>>(printer.slice_overrides ?? {});
  const [filamentProfiles, setFilamentProfiles] = useState<string[]>([]);
  const [processProfiles, setProcessProfiles] = useState<string[]>([]);
  const [defaultProcess, setDefaultProcess] = useState<string>(printer.default_process_profile ?? '');
  const [singleColourOnly, setSingleColourOnly] = useState<boolean>(printer.single_colour_only);
  const [bedZ, setBedZ] = useState<string>(printer.bed_z_mm != null ? String(printer.bed_z_mm) : '');
  const [thresholds, setThresholds] = useState({ waiver_flag_at: printer.waiver_flag_at ?? 0, waiver_stop_at: printer.waiver_stop_at ?? 0 });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [failed, setFailed] = useState<SlotWrite[]>([]);                  // slots the printer did not take at the last save

  const inventory = useInventory();
  const spools = useSpools(!!inventory.plugin);
  const [saved, setSaved] = useState<LoadedFilament[] | null>(null);       // saved, but kept open to show a slot the printer did not take
  const slotReport = useSlotReport(printer.id, saved ?? printer.loaded_filaments, slots);

  useEffect(() => {
    setFilamentProfiles([]);
    setProcessProfiles([]);
    let alive = true;
    getPrinterProfiles(printer.id)
      .then(p => { if (alive) { setFilamentProfiles(p.filament_profiles); setProcessProfiles(p.print_profiles ?? []); } })
      .catch(() => { if (alive) { setFilamentProfiles([]); setProcessProfiles([]); } });
    return () => { alive = false; };
  }, [printer.id, printer.machine_profile]);

  function addSlot() {
    setSlots(s => [...s, { slot: s.length, filament_id: null, name: '', manufacturer: null, type: 'PLA', subtype: 'standard', color: NEW_SLOT_COLOR }]);
  }
  function removeSlot(i: number) {
    setSlots(s => s.filter((_, idx) => idx !== i).map((x, idx) => ({ ...x, slot: idx })));
  }
  function updateSlot(i: number, patch: Partial<LoadedFilament>) {
    setSlots(s => s.map((x, idx) => idx === i ? { ...x, ...patch } : x));
  }
  async function sendSlot(slot: LoadedFilament, i: number) {
    const fresh = await setSlotOnPrinter(printer.id, i);
    setSlots(s => s.map(x => (x === slot ? fresh : x)));          // a row edited or moved meanwhile keeps what the user did
    setFailed(f => f.filter(w => w.slot !== i));
  }
  async function handleSave() {
    setSaving(true);
    setError(null);
    setFailed([]);
    try {
      const updated = await updatePrinter(printer.id, {
        name,
        connection_config: config,
        ...printerSlicerPatch(slicing, printer),
        loaded_filaments: slots,
        build_plate_type: buildPlate || null,
        slice_overrides: sliceOverrides,
        default_process_profile: defaultProcess || null,
        single_colour_only: singleColourOnly,
        bed_z_mm: Number(bedZ) > 0 ? Number(bedZ) : null,     // blank (or not a positive number) = the machine profile's height
        ...thresholds,
      });
      const notSet = failedWrites(updated);
      if (!notSet.length) { onSave(); return; }
      setSlots(updated.loaded_filaments);
      setSaved(updated.loaded_filaments);
      setFailed(notSet);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed');
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="card" style={{ padding: 16, marginTop: 8 }}>
      <div className="col gap-3">
        <div>
          <label className="label">Nickname</label>
          <input className="input" value={name} onChange={e => setName(e.target.value)} />
        </div>

        {ptype?.connection_fields.map((f: ConnectionField) => (
          <div key={f.name}>
            <label className="label">{f.label}</label>
            <input
              className="input"
              type={f.field_type === 'password' ? 'password' : 'text'}
              placeholder={f.placeholder}
              value={config[f.name] ?? ''}
              onChange={e => setConfig({ ...config, [f.name]: e.target.value })}
            />
          </div>
        ))}

        <PrinterTopologyPanel printerId={printer.id} initial={printer.topology} onRefreshed={() => { void fetchPrinter(printer.id).then(p => setSlots(p.loaded_filaments)); }} />
        <PrinterSlicerSettings printer={printer} value={slicing} onChange={setSlicing} />

        <div>
          <label className="label" htmlFor={`default-process-${printer.id}`}>Default process profile</label>
          <select
            id={`default-process-${printer.id}`}
            className="input"
            value={defaultProcess}
            onChange={e => setDefaultProcess(e.target.value)}
          >
            <option value="">— none —</option>
            {/* a stored default the catalog no longer lists stays visible rather than silently dropping */}
            {defaultProcess && !processProfiles.includes(defaultProcess) && <option value={defaultProcess}>{defaultProcess}</option>}
            {processProfiles.map(p => <option key={p} value={p}>{p}</option>)}
          </select>
          <div className="tiny muted" style={{ marginTop: 4 }}>Used by any job set to “Printer default”.</div>
        </div>

        <div>
          <label className="label" htmlFor={`bed-z-${printer.id}`}>Build height (mm)</label>
          <input id={`bed-z-${printer.id}`} className="input" type="number" min={1} style={{ maxWidth: 140 }}
                 placeholder="from profile" value={bedZ} onChange={e => setBedZ(e.target.value)} />
          <div className="tiny muted" style={{ marginTop: 4 }}>
            Bed {printer.bed_x_mm} × {printer.bed_y_mm} mm. Blank = the machine profile's height; the project Review checks parts against it.
          </div>
        </div>

        <label className="row gap-2">
          <input type="checkbox" checked={singleColourOnly} onChange={e => setSingleColourOnly(e.target.checked)} />
          <span>Single colour only <span className="tiny muted">— disables filament swapping; each print uses one loaded filament</span></span>
        </label>

        <WaivedPartsCard printerId={printer.id} flagAt={thresholds.waiver_flag_at} stopAt={thresholds.waiver_stop_at}
                         onThresholds={setThresholds} />

        <div>
          <label className="label">Build plate</label>
          <select
            className="input"
            value={buildPlate}
            onChange={e => setBuildPlate(e.target.value)}
          >
            <option value="">— not set —</option>
            <option value="Cool Plate">Cool Plate</option>
            <option value="Engineering Plate">Engineering Plate</option>
            <option value="High Temp Plate">High Temp Plate</option>
            <option value="Textured PEI Plate">Textured PEI Plate</option>
            <option value="Textured Cool Plate">Textured Cool Plate</option>
            <option value="Supertack Plate">Supertack Plate</option>
          </select>
        </div>

        <SliceOverridesEditor
          title="Printer setting overrides"
          hint="Applied to every job this printer slices (e.g. always add a brim). A job's own overrides and the 3MF's own settings win over these."
          value={sliceOverrides}
          onChange={setSliceOverrides}
          testId="printer-overrides"
        />

        <div>
          <div className="label" style={{ marginBottom: 8 }}>Loaded filaments</div>
          <div className="col gap-3">
            {slots.map((s, i) => (
              <div key={i} className="card" style={{ padding: 10, background: 'var(--bg-0)' }}>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', marginBottom: 8 }}>
                  <span className="tiny muted" style={{ width: 44, flexShrink: 0 }}>Slot {i + 1}</span>
                  <input
                    className="input"
                    style={{ flex: '1 1 140px' }}
                    placeholder="Filament name"
                    value={s.name}
                    onChange={e => updateSlot(i, { name: e.target.value })}
                  />
                  <button className="btn ghost icon sm" onClick={() => removeSlot(i)} title="Remove slot">
                    {Icons.x}
                  </button>
                </div>
                <SlotSpoolPicker
                  slot={s}
                  printerPreset={printer.machine_profile}
                  provider={inventory.id ?? ''}
                  spools={spools}
                  filamentProfiles={filamentProfiles}
                  onChange={patch => updateSlot(i, patch)}
                  conflict={slotReport.conflicts.includes(i)}
                  undescribed={slotReport.undescribed.includes(i)}
                  setOnPrinter={slotReport.writable ? () => sendSlot(s, i) : undefined}
                  canScan={inventory.has(CAP.LABEL_SCAN)}
                />
              </div>
            ))}
            <button className="btn ghost sm" onClick={addSlot} style={{ alignSelf: 'flex-start' }}>
              {Icons.plus} Add slot
            </button>
          </div>
        </div>

        {(error ?? slotWriteProblem(failed)) && <div role="alert" style={{ color: 'var(--err)', fontSize: 13 }}>{error ?? slotWriteProblem(failed)}</div>}
        <div className="row gap-2" style={{ justifyContent: 'flex-end' }}>
          <button className="btn ghost sm" onClick={saved ? onSave : onCancel}>{saved ? 'Close' : 'Cancel'}</button>
          <button className="btn primary sm" onClick={() => void handleSave()} disabled={saving}>
            {saving ? 'Saving…' : 'Save'}
          </button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// PrinterAddForm — 3-step wizard
// ---------------------------------------------------------------------------

export function PrinterAddForm({
  types,
  onCancel,
  onCreated,
  backLabel = 'Printers',
  discovered,
  onPrinterAdded,
}: {
  types: PrinterType[];
  onCancel: () => void;
  onCreated: () => void;
  backLabel?: string;
  discovered?: DiscoveredPrinter;
  onPrinterAdded?: () => void;      // a printer was added straight from the scan's quick-add rows
}) {
  const [step, setStep] = useState(1);
  const [modelUnconfirmed, setModelUnconfirmed] = useState(false);   // a discovered printer whose model we could not tell
  const [data, setData] = useState<WizardData>({
    printerType: addable(types)[0] ?? null,
    nickname: '',
    connectionConfig: {},
  });
  const [connStatus, setConnStatus] = useState<ConnStatus>('idle');
  const [connError, setConnError] = useState<string | null>(null);
  const [finishing, setFinishing] = useState(false);
  const [finishError, setFinishError] = useState<string | null>(null);
  const [modelProfiles, setModelProfiles] = useState<ModelSlicerProfile[] | null>(null);   // the chosen model's slicer profile mappings
  useEffect(() => { setModelProfiles(null); }, [data.printerType?.model_uuid]);

  async function handleTestConnection() {
    if (!data.printerType) return;
    setConnStatus('testing');
    setConnError(null);
    try {
      const result = await testConnection({
        printer_type: data.printerType.plugin_id,
        connection_config: withDefaults(data.printerType, data.connectionConfig),
      });
      if (result.ok) {
        setConnStatus('success');
      } else {
        setConnStatus('error');
        setConnError(result.error ?? 'Could not connect');
      }
    } catch (e) {
      setConnStatus('error');
      setConnError(e instanceof Error ? e.message : 'Connection test failed');
    }
  }

  /** A discovered printer pre-fills type, nickname and the connection fields; only secrets are left to type. When its model
   *  text names no declared model the wizard stays on the printer step (plugin's first model selected) so the user picks it. */
  function applyDiscovered(p: DiscoveredPrinter) {
    const ofPlugin = addable(types).filter(t => t.plugin_id === p.plugin_id);
    if (ofPlugin.length === 0) return;
    // the server's registry match wins (stable UUID); the name match covers an older server / a model it could not place
    const matched = ofPlugin.find(t => p.model_uuid && t.model_uuid === p.model_uuid) ?? matchModel(ofPlugin, p.model);
    setData({
      printerType: matched ?? ofPlugin[0]!,
      nickname: data.nickname || p.name || p.model || '',
      connectionConfig: Object.fromEntries(Object.entries(p.connection_config).map(([k, v]) => [k, String(v)])),
    });
    setConnStatus('idle');
    setConnError(null);
    setModelUnconfirmed(!matched);
    setStep(matched ? 2 : 1);
  }

  useEffect(() => {
    if (discovered) applyDiscovered(discovered);
    // Apply once when the settings panel opens the wizard. Model edits remain local after that.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [discovered]);

  async function handleFinish() {
    if (!data.printerType) return;
    setFinishing(true);
    setFinishError(null);
    try {
      await createPrinter({
        name: data.nickname || `${data.printerType.manufacturer_name} ${data.printerType.display_name}`,
        plugin_id: data.printerType.plugin_id,
        manufacturer_id: data.printerType.manufacturer_id,
        model_id: data.printerType.model_id,
        connection_config: stripBlank(withDefaults(data.printerType, data.connectionConfig)),
        ...(data.printerType.custom ? {
          bed_x_mm: positive(data.bedX, data.printerType.bed_mm[0]),
          bed_y_mm: positive(data.bedY, data.printerType.bed_mm[1]),
        } : {}),
      });
      onCreated();
    } catch (e) {
      setFinishError(e instanceof Error ? e.message : 'Failed to add printer');
      setFinishing(false);
    }
  }

  const steps = [
    { n: 1, label: 'Type' },
    { n: 2, label: 'Connect' },
    { n: 3, label: 'Slicer profile' },
    { n: 4, label: 'Review' },
  ] as const;

  return (
    <div className="col gap-4">
      <div className="row gap-2">
        <button className="btn ghost sm" onClick={onCancel}>
          {Icons.chevL} {backLabel}
        </button>
        <span className="muted small">/</span>
        <span className="small">Add printer</span>
      </div>

      <div style={{ maxWidth: 760 }}>
        {/* Step indicators */}
        <div className="row gap-3" style={{ marginBottom: 24 }}>
          {steps.map(s => (
            <div key={s.n} className="row gap-2">
              <div style={{
                width: 24, height: 24, borderRadius: 12,
                display: 'grid', placeItems: 'center',
                fontSize: 11, fontWeight: 600,
                background: step >= s.n ? 'var(--accent)' : 'var(--bg-2)',
                color: step >= s.n ? 'var(--bg-0)' : 'var(--text-3)',
                border: step === s.n ? '2px solid var(--accent-hi)' : '1px solid var(--border-1)',
              }}>
                {step > s.n ? '✓' : s.n}
              </div>
              <span className="small" style={{ color: step >= s.n ? 'var(--text-1)' : 'var(--text-3)' }}>
                {s.label}
              </span>
              {s.n < 4 && (
                <div style={{ width: 40, height: 1, background: 'var(--border-1)', marginLeft: 8 }} />
              )}
            </div>
          ))}
        </div>

        {/* Step 1: Printer type */}
        {step === 1 && (
          <div className="card" style={{ padding: 24 }}>
            {!discovered && <DiscoverPrinters types={types} onMoreSettings={applyDiscovered} onAdded={onPrinterAdded} />}
            <SectionHeader title="Select printer" sub="Choose the manufacturer and model of this printer." />
            {modelUnconfirmed && (
              <div className="small" role="status" style={{ marginBottom: 12, color: 'var(--warn)' }}>
                We could not tell which model this printer is — choose the model below.
              </div>
            )}
            {addable(types).length === 0 ? (
              <div className="small muted" style={{ marginBottom: 20 }}>
                No printer plugin is enabled. Enable one under Settings → Plugins.
              </div>
            ) : (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: 10, marginBottom: 20 }}>
                <div>
                  <label className="label" htmlFor="printer-manufacturer">Manufacturer</label>
                  <select id="printer-manufacturer" className="input"
                    value={data.printerType?.manufacturer_id ?? ''}
                    onChange={e => {
                      const first = modelsOf(types, e.target.value)[0] ?? null;
                      setModelUnconfirmed(false);
                      setData({ ...data, printerType: first, connectionConfig: {} });
                    }}>
                    {manufacturersOf(types).map(m => <option key={m.id} value={m.id}>{m.name}</option>)}
                  </select>
                </div>
                <div>
                  <label className="label" htmlFor="printer-model">Model</label>
                  <select id="printer-model" className="input"
                    value={data.printerType ? `${data.printerType.plugin_id}/${data.printerType.model_id}` : ''}
                    onChange={e => {
                      const next = modelsOf(types, data.printerType?.manufacturer_id ?? '')
                        .find(t => `${t.plugin_id}/${t.model_id}` === e.target.value) ?? null;
                      setModelUnconfirmed(false);
                      // the same plugin shares one connection form, so values (e.g. a discovered IP) survive a model change
                      const samePlugin = next?.plugin_id === data.printerType?.plugin_id;
                      setData({ ...data, printerType: next, connectionConfig: samePlugin ? data.connectionConfig : {} });
                    }}>
                    {modelsOf(types, data.printerType?.manufacturer_id ?? '').map(t => (
                      <option key={`${t.plugin_id}/${t.model_id}`} value={`${t.plugin_id}/${t.model_id}`}>
                        {modelLabel(t, types)}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
            )}
            <div>
              <label className="label">Nickname</label>
              <input className="input" value={data.nickname}
                placeholder="e.g. Atlas, Forge, Iris"
                onChange={e => setData({ ...data, nickname: e.target.value })} />
              <div className="tiny muted" style={{ marginTop: 6 }}>
                Shown in queue and on tiles.
              </div>
            </div>
            <div className="row gap-2" style={{ marginTop: 24, justifyContent: 'flex-end' }}>
              <button className="btn ghost" onClick={onCancel}>Cancel</button>
              <button className="btn primary" disabled={!data.printerType} onClick={() => setStep(2)}>
                Next {Icons.chevR}
              </button>
            </div>
          </div>
        )}

        {/* Step 2: Connection fields */}
        {step === 2 && data.printerType && (
          <div className="card" style={{ padding: 24 }}>
            <SectionHeader title={`Connect to ${data.printerType.display_name}`} />
            <div className="col gap-3">
              {data.printerType.connection_fields.map((f: ConnectionField) => (
                <div key={f.name}>
                  <label className="label">{f.label}{f.required ? '' : ' (optional)'}</label>
                  <input
                    className="input"
                    type={f.field_type === 'password' ? 'password' : 'text'}
                    placeholder={f.placeholder}
                    value={data.connectionConfig[f.name] ?? (f.default != null ? String(f.default) : '')}
                    onChange={e => setData({
                      ...data,
                      connectionConfig: { ...data.connectionConfig, [f.name]: e.target.value },
                    })}
                  />
                  {f.help_text && <div className="tiny muted" style={{ marginTop: 4 }}>{f.help_text}</div>}
                </div>
              ))}
              {data.printerType.custom && (
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: 10 }}>
                  <div>
                    <label className="label" htmlFor="custom-bed-x">Bed width X (mm)</label>
                    <input id="custom-bed-x" className="input" type="number" min={1}
                           value={data.bedX ?? String(data.printerType.bed_mm[0])}
                           onChange={e => setData({ ...data, bedX: e.target.value })} />
                  </div>
                  <div>
                    <label className="label" htmlFor="custom-bed-y">Bed depth Y (mm)</label>
                    <input id="custom-bed-y" className="input" type="number" min={1}
                           value={data.bedY ?? String(data.printerType.bed_mm[1])}
                           onChange={e => setData({ ...data, bedY: e.target.value })} />
                  </div>
                  <div className="tiny muted" style={{ gridColumn: '1 / -1' }}>
                    A custom printer has no vendor-declared size: what you enter here is stored with the printer.
                  </div>
                </div>
              )}
            </div>

            {connStatus === 'success' && (
              <div className="row gap-2" style={{ marginTop: 12, color: 'var(--ok)', fontSize: 13 }}>
                {Icons.check} Connection successful
              </div>
            )}
            {connStatus === 'error' && (
              <div className="row gap-2" style={{ marginTop: 12, color: 'var(--err)', fontSize: 13 }}>
                {Icons.alert} {connError ?? 'Could not connect'}
              </div>
            )}

            <div className="row gap-2" style={{ marginTop: 24, justifyContent: 'flex-end' }}>
              <button className="btn" onClick={() => setStep(1)}>{Icons.chevL} Back</button>
              <button className="btn"
                onClick={() => void handleTestConnection()}
                disabled={connStatus === 'testing'}>
                {connStatus === 'testing' ? 'Testing…' : 'Test connection'}
              </button>
              <button className="btn primary" onClick={() => setStep(3)}>
                Next {Icons.chevR}
              </button>
            </div>
          </div>
        )}

        {/* Step 3: the model's slicer profile — set once per model, so only asked for when the model has none */}
        {step === 3 && data.printerType && (
          <div className="card" style={{ padding: 24 }}>
            <SectionHeader title="Slicer profile"
              sub={`Which slicer machine profile ${data.printerType.manufacturer_name} ${data.printerType.display_name} printers slice with. It is set once per model — every printer of this model uses it.`} />
            {data.printerType.model_uuid
              ? <ModelSlicerProfiles modelUuid={data.printerType.model_uuid}
                                     modelLabel={`${data.printerType.manufacturer_name} ${data.printerType.display_name}`}
                                     onChange={setModelProfiles} />
              : <div className="tiny muted">This model is not in the registry yet, so its slicer profile can be set later under Settings → Printer models.</div>}
            <div className="row gap-2" style={{ marginTop: 24, justifyContent: 'flex-end' }}>
              <button className="btn" onClick={() => setStep(2)}>{Icons.chevL} Back</button>
              <button className="btn primary" onClick={() => setStep(4)}>Next {Icons.chevR}</button>
            </div>
          </div>
        )}

        {/* Step 4: Review + finish */}
        {step === 4 && data.printerType && (
          <div className="card" style={{ padding: 24 }}>
            <SectionHeader title="Review" sub="Confirm the details before adding." />
            <div className="col gap-2" style={{ marginBottom: 20 }}>
              <div className="row gap-3">
                <span className="muted small" style={{ width: 120 }}>Type</span>
                <span className="small">{data.printerType.display_name}</span>
              </div>
              <div className="row gap-3">
                <span className="muted small" style={{ width: 120 }}>Nickname</span>
                <span className="small">{data.nickname || data.printerType.display_name}</span>
              </div>
              <div className="row gap-3">
                <span className="muted small" style={{ width: 120 }}>Slicer profile</span>
                <span className="small mono">{modelProfiles?.find(r => r.is_default)?.machine_profile ?? '— not set for this model —'}</span>
              </div>
              {Object.entries(data.connectionConfig).map(([k, v]) => {
                const field = data.printerType!.connection_fields.find(f => f.name === k);
                const isPassword = field?.field_type === 'password';
                return (
                  <div key={k} className="row gap-3">
                    <span className="muted small" style={{ width: 120 }}>{field?.label ?? k}</span>
                    <span className="small mono">{isPassword ? '••••••••' : v}</span>
                  </div>
                );
              })}
            </div>

            {finishError && (
              <div style={{ color: 'var(--err)', fontSize: 13, marginBottom: 12 }}>{finishError}</div>
            )}

            <div className="row gap-2" style={{ justifyContent: 'flex-end' }}>
              <button className="btn" onClick={() => setStep(3)}>{Icons.chevL} Back</button>
              <button className="btn primary" onClick={() => void handleFinish()} disabled={finishing}>
                {finishing ? 'Adding…' : <>{Icons.check} Finish</>}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// PrintersScreen — main export
// ---------------------------------------------------------------------------

export function PrintersScreen() {
  const [printers, setPrinters] = useState<ApiPrinter[]>([]);
  const [types, setTypes] = useState<PrinterType[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const [ps, ts] = await Promise.all([fetchPrinters(), fetchPrinterTypes()]);
      setPrinters(ps);
      setTypes(ts);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load printers');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void load(); }, []);

  async function handleDelete(id: PrinterId) {
    if (!confirm('Delete this printer?')) return;
    try {
      await deletePrinter(id);
      await load();
    } catch (e) {
      alert(e instanceof Error ? e.message : 'Delete failed');
    }
  }

  if (adding) {
    return (
      <PrinterAddForm
        types={types}
        onCancel={() => setAdding(false)}
        onCreated={() => { setAdding(false); void load(); }}
        onPrinterAdded={() => void load()}
      />
    );
  }

  const onlineCount = printers.filter(p => p.connected).length;
  const offlineCount = printers.filter(p => !p.connected).length;

  const displayName = (p: ApiPrinter) =>
    (() => {
      const t = types.find(m => sameModel(m, p));
      return t ? `${t.manufacturer_name} ${t.display_name}` : p.printer_type;
    })();

  const connectionSummary = (p: ApiPrinter) => {
    const cfg = p.connection_config;
    if ('ip_address' in cfg) return String(cfg.ip_address);
    if ('host' in cfg) return String(cfg.host);
    const first = Object.values(cfg)[0];
    return scalarText(first) ?? '—';
  };

  return (
    <div className="col gap-4">
      <SectionHeader
        title="Printers"
        sub={`${onlineCount} connected · ${offlineCount} offline`}
        actions={
          <button className="btn primary sm" onClick={() => setAdding(true)}>
            {Icons.plus} Add printer
          </button>
        }
      />

      {loading && (
        <div className="card" style={{ padding: 24, textAlign: 'center' }}>
          <span className="muted small">Loading…</span>
        </div>
      )}

      {error && (
        <div className="card" style={{ padding: 16, color: 'var(--err)' }}>
          {error}
          <button className="btn ghost sm" style={{ marginLeft: 12 }} onClick={() => void load()}>Retry</button>
        </div>
      )}

      {!loading && !error && printers.length === 0 && (
        <div className="card" style={{ padding: 24, textAlign: 'center' }}>
          <span className="muted small">No printers yet — add one to get started.</span>
        </div>
      )}

      {!loading && !error && printers.length > 0 && (
        <div className="card" style={{ padding: 0, overflowX: 'auto' }}>
          <table className="tbl" style={{ minWidth: 540 }}>
            <thead>
              <tr>
                <th>Printer</th>
                <th>Type</th>
                <th>Connection</th>
                <th>Filament</th>
                <th>Status</th>
                <th className="text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {printers.map(p => (
                <Fragment key={p.id}>
                  <tr style={{ opacity: p.enabled ? 1 : 0.5 }}>
                    <td>
                      <div className="row gap-2">
                        <PrinterThumb printerId={p.id} size={36} />
                        <div className="col">
                          <div className="fw-500">{p.name}</div>
                          <div className="mono tiny muted">#{p.id}</div>
                        </div>
                      </div>
                    </td>
                    <td><div className="small">{displayName(p)}</div></td>
                    <td className="mono small">{connectionSummary(p)}</td>
                    <td>
                      {p.loaded_filaments.length === 0 ? (
                        <span className="tiny muted">— no filament</span>
                      ) : (
                        <div className="row gap-1">
                          {p.loaded_filaments.map(s => (
                            <SlotSwatch key={s.slot} color={s.color} name={s.name} type={s.type} />
                          ))}
                        </div>
                      )}
                    </td>
                    <td>
                      <StatusPill status={p.connected ? 'idle' : 'offline'} />
                    </td>
                    <td className="text-right">
                      <div className="row gap-2" style={{ justifyContent: 'flex-end' }}>
                        <button
                          className="btn ghost sm"
                          onClick={() => setEditingId(editingId === p.id ? null : p.id)}>
                          Edit
                        </button>
                        <button
                          className="btn icon ghost sm"
                          onClick={() => void handleDelete(p.id)}>
                          {Icons.trash}
                        </button>
                      </div>
                    </td>
                  </tr>
                  {editingId === p.id && (
                    <tr>
                      <td colSpan={6} style={{ padding: '0 16px 16px' }}>
                        <EditForm
                          printer={p}
                          types={types}
                          onSave={() => { setEditingId(null); void load(); }}
                          onCancel={() => setEditingId(null)}
                        />
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
