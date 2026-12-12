// Settings → Print defaults: staggered starts under a power budget (BIZ-412). Themis delays queue starts so only so many
// printers (or watts of heaters) are heating up at once, per power circuit; a printer's watts and circuit are on its edit form.
import { useEffect, useState } from 'react';
import { getQueueConfig, savePowerBudget, type PowerBudgetIn, type QueueConfig } from '../../api/queue';
import { FieldRow } from '../../components/settingsUi';

type Field = keyof PowerBudgetIn;

function NumberField({ label, field, cfg, min, unit, onSave }: {
  label: string; field: Field; cfg: QueueConfig; min: number; unit: string; onSave: (patch: PowerBudgetIn) => void;
}) {
  const value = cfg[field] ?? min;
  return (
    <div className="row gap-2">
      <input className="input" type="number" min={min} step={1} style={{ width: 90 }} aria-label={label}
             key={value} defaultValue={value}
             onBlur={e => {
               const next = Math.max(min, Math.round(Number(e.target.value)) || min);
               if (next !== value) onSave({ [field]: next });
             }} />
      <span className="muted small">{unit}</span>
    </div>
  );
}

export function PowerBudgetSettings() {
  const [cfg, setCfg] = useState<QueueConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { getQueueConfig().then(setCfg).catch(console.error); }, []);
  if (cfg === null) return null;

  async function save(patch: PowerBudgetIn) {
    if (cfg === null) return;
    const before = cfg;
    setError(null);
    setCfg({ ...cfg, ...patch });
    try { setCfg(await savePowerBudget(patch)); }
    catch (e) { setCfg(before); setError(`Couldn't save the power budget: ${e instanceof Error ? e.message : String(e)}`); }
  }

  return (
    <>
      <FieldRow label="Printers heating at once"
                hint="Queue starts wait for a free slot so this many printers at most heat up together on one circuit. 0 = no limit.">
        <NumberField label="Printers heating at once" field="max_heating_printers" cfg={cfg} min={0} unit="printers"
                     onSave={p => void save(p)} />
      </FieldRow>
      <FieldRow label="Heating power budget"
                hint="Or cap the heat-up draw per circuit, using each printer's watts estimate (350 W when unset). 0 = no limit.">
        <NumberField label="Heating power budget" field="max_heating_watts" cfg={cfg} min={0} unit="watts"
                     onSave={p => void save(p)} />
      </FieldRow>
      {((cfg.max_heating_printers ?? 0) > 0 || (cfg.max_heating_watts ?? 0) > 0) && (
        <FieldRow label="Heat-up ends after"
                  hint="A printer frees its slot when its bed reaches temperature or it starts printing, or after this long.">
          <NumberField label="Heat-up ends after" field="heating_timeout_minutes" cfg={cfg} min={1} unit="minutes"
                       onSave={p => void save(p)} />
        </FieldRow>
      )}
      {error && <div className="tiny" style={{ color: 'var(--err)' }}>{error}</div>}
    </>
  );
}
