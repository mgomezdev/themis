// Settings → Print defaults: when Themis puts a printer on hold by itself (BIZ-414). A held printer keeps its queue switched on
// but claims no queue work; Fleet shows why, with a Resume button.
import { useEffect, useState } from 'react';
import { getQueueConfig, saveHoldSettings, type HoldSettingsIn, type QueueConfig } from '../../api/queue';
import { FieldRow, Toggle } from '../../components/settingsUi';

type Severity = NonNullable<QueueConfig['hold_alarm_severity']>;
const SEVERITIES: Severity[] = ['info', 'warning', 'error', 'fatal'];

export function PrinterHoldSettings() {
  const [cfg, setCfg] = useState<QueueConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { getQueueConfig().then(setCfg).catch(console.error); }, []);
  if (cfg === null) return null;

  async function save(patch: HoldSettingsIn) {
    if (cfg === null) return;
    const before = cfg;
    setError(null);
    setCfg({ ...cfg, ...patch, hold_alarm_severity: patch.hold_alarm_severity === 'off' ? null
      : (patch.hold_alarm_severity ?? cfg.hold_alarm_severity) });
    try { setCfg(await saveHoldSettings(patch)); }
    catch (e) { setCfg(before); setError(`Couldn't save the hold setting: ${e instanceof Error ? e.message : String(e)}`); }
  }

  return (
    <>
      <FieldRow label="Hold a printer used outside Themis"
                hint="A print started from the touchscreen, the vendor app or Mainsail: the printer takes no queue work until that print ends and its plate is cleared.">
        <Toggle checked={cfg.hold_on_external_use ?? true} label="Hold a printer used outside Themis"
                onChange={v => void save({ hold_on_external_use: v })} />
      </FieldRow>
      <FieldRow label="Hold a printer on an alarm" hint="An alarm at this severity or above holds the printer until you resume it on Fleet.">
        <select className="select" aria-label="Hold a printer on an alarm" style={{ maxWidth: 200 }}
                value={cfg.hold_alarm_severity ?? 'off'}
                onChange={e => void save({ hold_alarm_severity: e.target.value as Severity | 'off' })}>
          <option value="off">Never</option>
          {SEVERITIES.map(s => <option key={s} value={s}>{s} or worse</option>)}
        </select>
      </FieldRow>
      <FieldRow label="Hold a printer after a halted print" hint="Filament runout or a fault stopped a print: the printer takes no more queue work until you resume it.">
        <Toggle checked={cfg.hold_on_print_halt ?? false} label="Hold a printer after a halted print"
                onChange={v => void save({ hold_on_print_halt: v })} />
      </FieldRow>
      <FieldRow label="Hold a printer offline for" hint="Offline this long, the printer stays held after it reconnects until you resume it. 0 turns it off.">
        <div className="row gap-2">
          <input className="input" type="number" min={0} step={1} style={{ width: 90 }} aria-label="Hold a printer offline for"
                 defaultValue={cfg.hold_offline_minutes ?? 0}
                 onBlur={e => void save({ hold_offline_minutes: Math.max(0, Math.round(Number(e.target.value)) || 0) })} />
          <span className="muted small">minutes</span>
        </div>
      </FieldRow>
      {error && <div className="tiny" style={{ color: 'var(--err)' }}>{error}</div>}
    </>
  );
}
