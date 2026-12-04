import { useEffect, useState } from 'react';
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

const num = (s: string): number | null => (s.trim() === '' || Number.isNaN(Number(s)) ? null : Number(s));

function RuleRow({ rule, onChange, onRemove }: { rule: TranslationRule; onChange: (r: TranslationRule) => void; onRemove: () => void }) {
  const [valuesDraft, setValuesDraft] = useState(valuesText(rule.values));
  const set = (patch: Partial<TranslationRule>) => onChange({ ...rule, ...patch });
  return (
    <tr>
      <td><input className="input" aria-label="Setting key" value={rule.key} onChange={e => set({ key: e.target.value })} /></td>
      <td>
        <select className="input" aria-label={`Action for ${rule.key || 'new rule'}`} value={rule.action}
                onChange={e => set({ action: e.target.value as Action })}>
          {ACTIONS.map(a => <option key={a.value} value={a.value} title={a.hint}>{a.label}</option>)}
        </select>
      </td>
      <td>
        {rule.action === 'rename' && (
          <input className="input" aria-label="Rename to" placeholder="Orca key" value={rule.to_key ?? ''}
                 onChange={e => set({ to_key: e.target.value })} />
        )}
        {rule.action === 'map' && (
          <input className="input" aria-label="Value map" placeholder="bambu=orca, …" value={valuesDraft}
                 onChange={e => { setValuesDraft(e.target.value); set({ values: parseValues(e.target.value) }); }} />
        )}
        {rule.action === 'clamp' && (
          <div className="row gap-1">
            <input className="input" aria-label="Minimum" placeholder="min" value={rule.min ?? ''} style={{ width: 80 }}
                   onChange={e => set({ min: num(e.target.value) })} />
            <input className="input" aria-label="Maximum" placeholder="max" value={rule.max ?? ''} style={{ width: 80 }}
                   onChange={e => set({ max: num(e.target.value) })} />
          </div>
        )}
      </td>
      <td><input className="input" aria-label="Note" value={rule.note ?? ''} onChange={e => set({ note: e.target.value || null })} /></td>
      <td><button className="btn ghost sm" aria-label={`Remove rule ${rule.key}`} onClick={onRemove}>Remove</button></td>
    </tr>
  );
}

export function LaminusTranslationsPage() {
  const [data, setData] = useState<TranslationRules | null>(null);
  const [rules, setRules] = useState<TranslationRule[]>([]);
  const [rev, setRev] = useState(0);            // remounts rows after a load, so their local drafts start fresh
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  async function load() {
    const d = await fetchTranslationRules();
    setData(d); setRules(d.rules); setRev(r => r + 1);
  }
  useEffect(() => { load().catch(e => setMsg({ ok: false, text: e instanceof Error ? e.message : 'Could not load the rules' })); }, []);

  async function save(next: TranslationRule[] | null, done: string) {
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

  const dirty = data !== null && JSON.stringify(rules) !== JSON.stringify(data.rules);
  return (
    <div className="card" style={{ padding: 28 }}>
      <h2 style={{ margin: 0, fontSize: 20, fontWeight: 600 }}>Setting translations</h2>
      <div className="muted small" style={{ marginTop: 4, marginBottom: 16 }}>
        Rewrites the settings an uploaded 3MF changed (for example in Bambu Studio) before they are applied to a printer's
        OrcaSlicer preset. The first rule for a key wins. Keys without a rule pass through unchanged; OrcaSlicer ignores keys it
        doesn't know, but silently replaces unknown values and fails the slice on out-of-range numbers. The New Job screen shows
        each rewrite.
      </div>
      {data && (
        <div className="tiny muted" style={{ marginBottom: 8 }}>
          {data.customized ? 'Using your saved rules (they replace the shipped defaults).' : 'Using the shipped defaults.'}
        </div>
      )}
      <table className="tbl w-full">
        <thead><tr><th>Setting key</th><th>Action</th><th>Details</th><th>Note</th><th /></tr></thead>
        <tbody key={rev}>
          {rules.map((r, i) => (
            <RuleRow key={i} rule={r}
                     onChange={nr => setRules(rs => rs.map((x, j) => (j === i ? nr : x)))}
                     onRemove={() => setRules(rs => rs.filter((_, j) => j !== i))} />
          ))}
        </tbody>
      </table>
      {rules.length === 0 && <div className="tiny muted" style={{ margin: '8px 0' }}>No rules: every carried setting passes through.</div>}
      <div className="row gap-2" style={{ marginTop: 12 }}>
        <button className="btn ghost sm" onClick={() => setRules(rs => [...rs, { key: '', action: 'drop' }])}>Add rule</button>
        <span style={{ flex: 1 }} />
        {data?.customized && (
          <button className="btn ghost sm" disabled={busy}
                  onClick={() => { if (window.confirm('Replace your rules with the shipped defaults?')) void save(null, 'Defaults restored'); }}>
            Reset to defaults
          </button>
        )}
        <button className="btn primary sm" disabled={busy || !dirty} onClick={() => void save(rules, 'Saved')}>Save</button>
      </div>
      {msg && <div className="small" role={msg.ok ? 'status' : 'alert'} style={{ marginTop: 8, color: msg.ok ? undefined : 'var(--err)' }}>{msg.text}</div>}
    </div>
  );
}
