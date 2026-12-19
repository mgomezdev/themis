import { useEffect, useState } from 'react';
import { ConfirmButton } from '../components/ui';
import { fetchTranslationRules, saveTranslationRules, type TranslationRule, type TranslationRules } from '../api/laminus';

/** BIZ-385: Settings -> Laminus -> Setting translations. Edits the ordered rules that rewrite the settings an uploaded 3MF
 *  carries (Bambu Studio and OrcaSlicer differ in a few keys and values) before they are applied to a printer's Orca preset. */

type Action = TranslationRule['action'];
const ACTIONS: { value: Action; label: string; hint: string }[] = [
  { value: 'map', label: 'Map values', hint: 'Replace listed values; others pass through' },
  { value: 'clamp', label: 'Clamp number', hint: 'Raise to min / lower to max' },
  { value: 'rename', label: 'Rename key', hint: 'Send the value under another key' },
  { value: 'drop', label: 'Drop', hint: 'Never send this setting to the slicer' },
];

/** `values` as the editable text `from=to, from2=to2`. */
function valuesText(values: TranslationRule['values']): string {
  return Object.entries(values ?? {}).map(([k, v]) => `${k}=${v}`).join(', ');
}

function parseValues(text: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const pair of text.split(',')) {
    const at = pair.indexOf('=');
    if (at <= 0) continue;
    const from = pair.slice(0, at).trim();
    if (from) out[from] = pair.slice(at + 1).trim();
  }
  return out;
}

/** One editable row: the rule's fields as typed (numbers and the value map stay text until saving), keyed by a stable id. */
interface Row { id: number; key: string; action: Action; to_key: string; values: string; min: string; max: string; note: string }

let nextId = 0;
const toRow = (r: TranslationRule): Row => ({
  id: ++nextId, key: r.key, action: r.action, to_key: r.to_key ?? '', values: valuesText(r.values),
  min: r.min == null ? '' : String(r.min), max: r.max == null ? '' : String(r.max), note: r.note ?? '',
});

/** A bound as typed: '' = none, a number, or NaN when it isn't one (refused on save). */
const bound = (s: string): number | null => (s.trim() === '' ? null : Number(s.trim()));

/** The rule a row saves as: only the fields its action uses (switching action leaves nothing stale behind). */
function toRule(r: Row): TranslationRule {
  const rule: TranslationRule = { key: r.key.trim(), action: r.action };
  if (r.action === 'rename') rule.to_key = r.to_key.trim();
  if (r.action === 'map') rule.values = parseValues(r.values);
  if (r.action === 'clamp') { rule.min = bound(r.min); rule.max = bound(r.max); }
  if (r.note.trim()) rule.note = r.note.trim();
  return rule;
}

/** Compare rule lists as slicing sees them plus notes, ignoring unset/null fields. */
const canon = (rules: TranslationRule[]) => JSON.stringify(rules.map(r => Object.fromEntries(
  Object.entries(r).filter(([, v]) => v != null && v !== '').sort(([a], [b]) => a.localeCompare(b)))));

function RuleRow({ row, onChange, onRemove }: { row: Row; onChange: (r: Row) => void; onRemove: () => void }) {
  const set = (patch: Partial<Row>) => onChange({ ...row, ...patch });
  return (
    <tr>
      <td><input className="input" aria-label="Setting key" value={row.key} onChange={e => set({ key: e.target.value })} /></td>
      <td>
        <select className="input" aria-label={`Action for ${row.key || 'new rule'}`} value={row.action}
                onChange={e => set({ action: e.target.value as Action })}>
          {ACTIONS.map(a => <option key={a.value} value={a.value} title={a.hint}>{a.label}</option>)}
        </select>
      </td>
      <td>
        {row.action === 'rename' && (
          <input className="input" aria-label="Rename to" placeholder="Orca key" value={row.to_key}
                 onChange={e => set({ to_key: e.target.value })} />
        )}
        {row.action === 'map' && (
          <input className="input" aria-label="Value map" placeholder="bambu=orca, …" value={row.values}
                 onChange={e => set({ values: e.target.value })} />
        )}
        {row.action === 'clamp' && (
          <div className="row gap-1">
            <input className="input" inputMode="decimal" aria-label="Minimum" placeholder="min" value={row.min} style={{ width: 80 }}
                   onChange={e => set({ min: e.target.value })} />
            <input className="input" inputMode="decimal" aria-label="Maximum" placeholder="max" value={row.max} style={{ width: 80 }}
                   onChange={e => set({ max: e.target.value })} />
          </div>
        )}
      </td>
      <td><input className="input" aria-label="Note" value={row.note} onChange={e => set({ note: e.target.value })} /></td>
      <td><button className="btn ghost sm" aria-label={`Remove rule ${row.key}`} onClick={onRemove}>Remove</button></td>
    </tr>
  );
}

export function LaminusTranslationsPage() {
  const [data, setData] = useState<TranslationRules | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  async function load() {
    const d = await fetchTranslationRules();
    setData(d); setRows(d.rules.map(toRow));
  }
  useEffect(() => { load().catch(e => setMsg({ ok: false, text: e instanceof Error ? e.message : 'Could not load the rules' })); }, []);

  async function save(next: TranslationRule[] | null, done: string) {
    const bad = next?.find(r => Number.isNaN(r.min) || Number.isNaN(r.max));
    if (bad) { setMsg({ ok: false, text: `Clamp bounds for ${bad.key || 'a rule'} must be numbers` }); return; }
    setBusy(true); setMsg(null);
    try {
      await saveTranslationRules(next);
      await load();
      setMsg({ ok: true, text: done });
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : 'Save failed' });
    } finally {
      setBusy(false);
    }
  }

  const rules = rows.map(toRule);
  const dirty = data !== null && canon(rules) !== canon(data.rules);
  return (
    <div className="card" style={{ padding: 28 }}>
      <h2 style={{ margin: 0, fontSize: 20, fontWeight: 600 }}>Setting translations</h2>
      <div className="muted small" style={{ marginTop: 4, marginBottom: 16 }}>
        Rewrites the settings an uploaded 3MF changed (for example in Bambu Studio) before they are applied to a printer's
        OrcaSlicer preset. The first rule for a key wins. Keys without a rule pass through unchanged; OrcaSlicer ignores keys it
        doesn't know, but silently replaces unknown values and fails the slice on out-of-range numbers. The New Job screen shows
        each rewrite. Changing the rules makes Themis re-slice instead of reusing cached slices.
      </div>
      {data && (
        <div className="tiny muted" style={{ marginBottom: 8 }}>
          {data.customized ? 'Using your saved rules (they replace the shipped defaults).' : 'Using the shipped defaults.'}
        </div>
      )}
      <table className="tbl w-full">
        <thead><tr><th>Setting key</th><th>Action</th><th>Details</th><th>Note</th><th /></tr></thead>
        <tbody>
          {rows.map(row => (
            <RuleRow key={row.id} row={row}
                     onChange={nr => setRows(rs => rs.map(x => (x.id === row.id ? nr : x)))}
                     onRemove={() => setRows(rs => rs.filter(x => x.id !== row.id))} />
          ))}
        </tbody>
      </table>
      {rows.length === 0 && <div className="tiny muted" style={{ margin: '8px 0' }}>No rules: every carried setting passes through.</div>}
      <div className="row gap-2" style={{ marginTop: 12 }}>
        <button className="btn ghost sm" onClick={() => setRows(rs => [...rs, toRow({ key: '', action: 'drop' })])}>Add rule</button>
        <span style={{ flex: 1 }} />
        {data?.customized && (
          <ConfirmButton disabled={busy} prompt="Replace your rules with the shipped defaults?" confirmLabel="Reset"
                         onConfirm={() => void save(null, 'Defaults restored')}>
            Reset to defaults
          </ConfirmButton>
        )}
        <button className="btn primary sm" disabled={busy || !dirty} onClick={() => void save(rules, 'Saved')}>Save</button>
      </div>
      {msg && <div className="small" role={msg.ok ? 'status' : 'alert'} style={{ marginTop: 8, color: msg.ok ? undefined : 'var(--err)' }}>{msg.text}</div>}
    </div>
  );
}
