import { useEffect, useId, useState } from 'react';
import { fetchPlugins, type PluginList } from '../api/plugins';
import { fetchMachineCatalog, sameVariant, variantLabel, type ApiPrinter, type PrinterSlicerDraft, type NozzleVariant } from '../api/printers';
import { getDraftPrinterProfiles, getPrinterProfiles } from '../api/queue';
import { fetchModelSlicerProfiles, fetchProfileSuggestions, variantOf, type ModelSlicerProfile, type ProfileVariantOption } from '../api/slicerProfiles';
import { ModelSlicerProfiles } from './ModelSlicerProfiles';

/** What one printer slices with: slicer, fitted nozzle (so machine profile), override, and the default process profile that fits them.
 *  A model with no profile yet gets its first one here; a nozzle the model has no profile for is added to it on save. */
export function PrinterSlicerSettings({ printer, value, onChange, defaultProcess, onDefaultProcess }: {
  printer: ApiPrinter;
  value: PrinterSlicerDraft;
  onChange: (next: PrinterSlicerDraft) => void;
  defaultProcess: string;                        // '' = none
  onDefaultProcess: (name: string) => void;
}) {
  const id = useId();
  const [rows, setRows] = useState<ModelSlicerProfile[] | null>(null);
  const [plugins, setPlugins] = useState<PluginList | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [showOverride, setShowOverride] = useState(false);
  const [catalog, setCatalog] = useState<{ provider: string; names: string[] } | null>(null);
  const [known, setKnown] = useState<{ provider: string; variants: ProfileVariantOption[] } | null>(null);
  const [processes, setProcesses] = useState<{ key: string; names: string[] } | null>(null);
  const preferred = value.preferred_slicer_plugin_id;
  const nozzle = value.nozzle_variant;
  const override = value.machine_profile_override ?? '';

  useEffect(() => {
    let alive = true;
    fetchPlugins().then(list => { if (alive) setPlugins(list); }).catch(() => { if (alive) setLoadError(true); });
    return () => { alive = false; };
  }, []);

  useEffect(() => {
    let alive = true;
    if (!printer.model_uuid) return;
    fetchModelSlicerProfiles(printer.model_uuid)
      .then(list => { if (alive) setRows(list); })
      .catch(() => { if (alive) setLoadError(true); });
    return () => { alive = false; };
  }, [printer.model_uuid]);

  const slicers = (plugins?.plugins ?? []).filter(p => p.enabled && p.provides.some(x => x.capability === 'gcode.produce'));
  const selection = plugins?.selections ?? {};
  const globalSlicer = 'gcode.produce' in selection ? selection['gcode.produce'] : (slicers.length === 1 ? slicers[0]!.id : null);
  const inherited = printer.model_slicer_plugin_id ?? printer.brand_slicer_plugin_id ?? globalSlicer;
  const mappedProviders = [...new Set((rows ?? []).map(row => row.provider_plugin_id))];
  const savedProvider = preferred === (printer.preferred_slicer_plugin_id ?? null) ? printer.slicer_plugin_id : undefined;
  // Older printer responses omit the resolved provider. A single mapped provider can still label their existing presets.
  const provider = preferred || inherited || savedProvider || (printer.slicer_plugin_id === undefined && mappedProviders.length === 1
    ? mappedProviders[0] : null);
  const mappings = (rows ?? []).filter(row => row.provider_plugin_id === provider)
    .sort((a, b) => a.nozzle_diameter_mm - b.nozzle_diameter_mm || Number(a.flow === 'high_flow') - Number(b.flow === 'high_flow'));
  const defaultRow = mappings.find(row => row.is_default);
  const selectedRow = nozzle ? mappings.find(row => sameVariant(variantOf(row), nozzle)) : defaultRow;
  // Stays "not mapped" until picked again, even when the slicer knows this size: only picking it adds its profile on save
  const unmapped = !!nozzle && !selectedRow && !value.newMapping;
  const key = (v: NozzleVariant) => `${v.diameter_mm}|${v.flow}`;
  const unavailable = preferred && !slicers.some(s => s.id === preferred);
  const inheritedUnavailable = inherited && !slicers.some(s => s.id === inherited);
  const inheritedLabel = slicers.find(s => s.id === inherited)?.name ?? inherited;
  const savedSelection = preferred === (printer.preferred_slicer_plugin_id ?? null)
    && ((!nozzle && !printer.nozzle_variant) || sameVariant(nozzle, printer.nozzle_variant));
  const profile = override.trim() || selectedRow?.machine_profile || (nozzle && value.newMapping?.machine_profile)
    || (savedSelection && !printer.machine_profile_override && rows === null ? printer.machine_profile : null);

  useEffect(() => {
    if (!showOverride || !provider) return;
    let alive = true;
    fetchMachineCatalog(provider).then(items => {
      if (alive) setCatalog({ provider, names: [...new Set((Array.isArray(items) ? items : []).map(item => item.name))] });
    }).catch(() => {});
    return () => { alive = false; };
  }, [showOverride, provider]);

  useEffect(() => {
    if (!printer.model_uuid || !provider) return;
    let alive = true;
    fetchProfileSuggestions(printer.model_uuid, provider)
      .then(s => { if (alive) setKnown({ provider, variants: s.variants }); })
      .catch(() => { /* the mapped nozzles are still offered */ });
    return () => { alive = false; };
  }, [printer.model_uuid, provider]);

  // The nozzles the slicer knows for this model that the model has no profile for yet
  const addable = mappings.length === 0 || !known || known.provider !== provider ? [] : known.variants.flatMap(v =>
    v.nozzle_diameter_mm == null || mappings.some(m => m.nozzle_diameter_mm === v.nozzle_diameter_mm && m.flow === v.flow) ? []
      : [{ provider_plugin_id: known.provider, nozzle_diameter_mm: v.nozzle_diameter_mm, flow: v.flow, machine_profile: v.name }])
    .sort((a, b) => a.nozzle_diameter_mm - b.nozzle_diameter_mm);
  const noProfileYet = !!printer.model_uuid && !!provider && !inheritedUnavailable && !unavailable && rows !== null && mappings.length === 0;

  // The process profiles that fit what is chosen here, saved or not. A half-typed override asks for nothing.
  const typing = !!override.trim() && override.trim() !== printer.machine_profile
    && !(catalog?.provider === provider && catalog?.names.includes(override.trim()));
  const otherSlicer = !!printer.slicer_plugin_id && !!provider && provider !== printer.slicer_plugin_id;   // may have a profile of the same name
  const draftProfile = profile && (profile !== printer.machine_profile || otherSlicer) ? profile : null;
  const processKey = typing || (!profile && !savedSelection) ? null : JSON.stringify([printer.id, draftProfile, draftProfile && provider]);
  useEffect(() => {
    if (processKey === null) return;
    let alive = true;
    (draftProfile ? getDraftPrinterProfiles(printer.id, draftProfile, provider ?? null) : getPrinterProfiles(printer.id))
      .then(r => { if (alive) setProcesses({ key: processKey, names: r.print_profiles ?? [] }); })
      .catch(() => { /* catalog unavailable: the stored default still shows */ });
    return () => { alive = false; };
  }, [processKey, draftProfile, provider, printer.id]);
  const processNames = processes && processes.key === processKey ? processes.names : [];
  const processMisfit = !!defaultProcess && processNames.length > 0 && !processNames.includes(defaultProcess);

  const tools = printer.topology?.tools ?? [];
  const recordedSize = tools.length === 1 && savedSelection && selectedRow && tools[0]!.nozzle_mm !== selectedRow.nozzle_diameter_mm
    ? tools[0]!.nozzle_mm : null;

  return (
    <div className="col gap-2">
      <div className="tag-key">Slicing defaults</div>
      {printer.print_artifact_kind && <div className="tiny muted">
        Files sent to this printer use {printer.print_artifact_kind === 'gcode_3mf' ? '.gcode.3mf' : '.gcode'}.
      </div>}
      {(slicers.length > 1 || preferred || inheritedUnavailable || (slicers.length === 1 && !inherited)) && (
        <div className="col gap-1">
          <label className="label" htmlFor={`${id}-slicer`}>Slice jobs for this printer with</label>
          <select id={`${id}-slicer`} className="select" value={preferred ?? ''} onChange={e => {
            const next = e.target.value || null;
            onChange({ ...value, preferred_slicer_plugin_id: next,
              ...(value.newMapping ? { nozzle_variant: null, newMapping: null } : {}),     // that nozzle belongs to the other slicer
              machine_profile_override: (next ?? inherited) === provider ? override : null });
          }}>
            <option value="">{printer.model_slicer_plugin_id ? 'Model default slicer'
              : printer.brand_slicer_plugin_id ? 'Brand default converter' : 'Default slicer'}{inheritedLabel ? ` (${inheritedLabel})` : ''}</option>
            {unavailable && <option value={preferred}>{preferred}{plugins ? ' (disabled or removed)' : ''}</option>}
            {slicers.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
        </div>
      )}
      {noProfileYet ? (
        <ModelSlicerProfiles key={provider} modelUuid={printer.model_uuid!} modelLabel={printer.model_label ?? 'this model'}
                             defaultSlicerId={provider} onChange={setRows} />
      ) : printer.model_uuid ? (
        <div className="col gap-1">
          <label className="label" htmlFor={`${id}-nozzle`}>Nozzle fitted</label>
          <select id={`${id}-nozzle`} className="select" value={!nozzle ? '' : unmapped ? 'unmapped' : key(nozzle)} onChange={e => {
            if (e.target.value === 'unmapped') return;
            const row = mappings.find(r => key(variantOf(r)) === e.target.value);
            const added = addable.find(r => key(variantOf(r)) === e.target.value) ?? null;
            const chosen = row ?? added;
            onChange({ ...value, nozzle_variant: chosen ? variantOf(chosen) : null, newMapping: added, fit_nozzle: false });
          }}>
            <option value="">{defaultRow ? `Model default (${variantLabel(variantOf(defaultRow))})` : 'Model default'}</option>
            {unmapped && <option value="unmapped">{variantLabel(nozzle)} (not mapped)</option>}
            {mappings.map(row => {
              const variant = variantOf(row);
              return <option key={row.id} value={key(variant)}>{variantLabel(variant)} · {row.machine_profile}</option>;
            })}
            {addable.map(row => <option key={key(variantOf(row))} value={key(variantOf(row))}>{variantLabel(variantOf(row))} · {row.machine_profile}</option>)}
          </select>
          <div className="tiny muted">Changes this printer only. After swapping the hotend, choose the new size here, and choose the old one when you swap back.</div>
          {override.trim() && <div className="tiny muted">The machine profile override below is used whichever nozzle you choose.</div>}
          {recordedSize !== null && <div className="tiny" role="status" style={{ color: 'var(--warn)' }}>
            {value.fit_nozzle ? `Save to record a ${selectedRow!.nozzle_diameter_mm}mm nozzle.` : <>
              This printer is recorded with a {recordedSize}mm nozzle, and that size is used for slicing. Choose the nozzle that is really fitted, or{' '}
              <button type="button" className="btn ghost sm" onClick={() => onChange({ ...value, fit_nozzle: true })}>
                Record {selectedRow!.nozzle_diameter_mm}mm
              </button>
            </>}
          </div>}
        </div>
      ) : <div className="tiny muted">This printer has no registered model, so it has no nozzle variants.</div>}
      {(unavailable || (!preferred && inheritedUnavailable)) && plugins
        ? <div className="tiny text-err">The selected slicer is unavailable. Choose another slicer or restore it in Settings → Plugins.</div>
        : profile ? <div className="tiny muted">Slices with <span className="mono">{profile}</span>.</div>
        : printer.model_uuid && rows !== null && !noProfileYet && <div className="tiny muted">
          {savedSelection && printer.machine_profile_reason ? printer.machine_profile_reason : 'No machine profile is mapped for this slicer and nozzle'}
          {' '}— choose a listed nozzle that has one, or set one under Settings → Printer models.
        </div>}
      {loadError && <div className="tiny text-err">Some slicer settings could not be loaded.</div>}
      <details onToggle={e => setShowOverride(e.currentTarget.open)}>
        <summary className="small">Machine profile override</summary>
        <label className="label" htmlFor={`${id}-override`}>Custom machine profile</label>
        <input id={`${id}-override`} className="input" value={override} placeholder="Use the model’s mapped profile"
               list={`${id}-profiles`} disabled={!provider && !override}
               onChange={e => {
                 const name = e.target.value;
                 onChange({ ...value, machine_profile_override: name,
                   preferred_slicer_plugin_id: name.trim() ? preferred ?? provider : preferred });
               }} />
        <datalist id={`${id}-profiles`}>
          {catalog?.provider === provider && catalog?.names.map(name => <option key={name} value={name} />)}
        </datalist>
        <div className="tiny muted">{provider || override
          ? 'A custom profile keeps this printer on the selected slicer. Leave the profile blank to use its model mapping.'
          : 'Choose a slicer before setting a custom machine profile.'}</div>
      </details>
      <div className="col gap-1">
        <label className="label" htmlFor={`${id}-process`}>Default process profile</label>
        <select id={`${id}-process`} className="select" value={defaultProcess} onChange={e => onDefaultProcess(e.target.value)}>
          <option value="">— none —</option>
          {/* a stored default the catalog no longer lists stays visible rather than silently dropping */}
          {defaultProcess && !processNames.includes(defaultProcess) && <option value={defaultProcess}>{defaultProcess}</option>}
          {processNames.map(n => <option key={n} value={n}>{n}</option>)}
        </select>
        {processMisfit
          ? <div className="tiny" role="status" style={{ color: 'var(--warn)' }}>
              This profile doesn’t fit <span className="mono">{profile}</span>. Choose another, or jobs set to “Printer default” will be blocked.
            </div>
          : <div className="tiny muted">{noProfileYet ? 'Set the slicer profile above first.' : 'Used by any job or print group set to “Printer default”.'}</div>}
      </div>
    </div>
  );
}
