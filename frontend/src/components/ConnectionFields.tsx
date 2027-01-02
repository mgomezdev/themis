// The connection inputs of a saved printer's edit forms. Its credentials are never sent to the browser, only the names of the
// saved ones (`secrets_set`): an untouched one is left out of `value`, which keeps it on the server; "" clears it.
import { useId } from 'react';
import type { ConnectionField } from '../api/printers';

const without = (value: Record<string, string>, name: string) =>
  Object.fromEntries(Object.entries(value).filter(([k]) => k !== name));

export function ConnectionFields({ fields, value, secretsSet, onChange }: {
  fields: ConnectionField[];
  value: Record<string, string>;
  secretsSet: string[];
  onChange: (next: Record<string, string>) => void;
}) {
  const id = useId();
  return <>{fields.map(f => {
    const secret = f.field_type === 'password';
    const saved = secret && secretsSet.includes(f.name);
    const clearing = saved && value[f.name] === '';
    const fallback = f.placeholder || String(f.default ?? '');
    return (
      <div key={f.name} className="col gap-1">
        <label className="label" htmlFor={`${id}-${f.name}`}>{f.label}{f.required ? ' *' : ''}</label>
        <div className="row gap-2">
          <input
            id={`${id}-${f.name}`}
            className="input mono"
            type={secret ? 'password' : 'text'}
            autoComplete={secret ? 'new-password' : 'off'}
            value={value[f.name] ?? ''}
            placeholder={clearing ? 'Removed when you save' : saved ? 'Saved. Leave blank to keep it' : fallback}
            onChange={e => onChange(saved && e.target.value === '' ? without(value, f.name) : { ...value, [f.name]: e.target.value })}
          />
          {saved && !f.required && (
            <button type="button" className="btn ghost sm" aria-label={`${clearing ? 'Keep' : 'Remove'} saved ${f.label}`}
                    onClick={() => onChange(clearing ? without(value, f.name) : { ...value, [f.name]: '' })}>
              {clearing ? 'Keep' : 'Remove'}
            </button>
          )}
        </div>
        {f.help_text && <div className="tiny muted">{f.help_text}</div>}
      </div>
    );
  })}</>;
}
