import { COLOR_NAMES, NEW_SLOT_COLOR } from '../data/helpers';
import { parseColor, swatchBackground } from '../lib/filamentColor';

interface Props {
  value: string;
  onChange: (v: string) => void;
  label: string;
  testId: string;
  placeholder: string;
}

/** A filament color: typed as a common name or a hex (or a multi-color / gradient), or picked from the swatch. */
export function ColorField({ value, onChange, label, testId, placeholder }: Props) {
  const parsed = parseColor(value);
  const paint = swatchBackground(value);
  const hex = parsed?.kind === 'single' ? parsed.hexes[0]! : paint?.startsWith('#') ? paint.slice(1) : null;
  const pickable = !parsed || hex !== null;          // the native picker holds one color; a multi-color or gradient only shows
  const six = hex && (hex.length === 3 ? [...hex].map(c => c + c).join('') : hex.slice(0, 6));
  const box = { width: 28, height: 28, flexShrink: 0, borderRadius: 4, border: '1px solid var(--border-1)' };

  return (
    <span style={{ display: 'flex', alignItems: 'center', gap: 4, minWidth: 0 }}>
      {pickable ? (
        <input type="color" data-testid={`${testId}-swatch`} aria-label={`Pick ${label.toLowerCase()}`} value={six ? `#${six}` : NEW_SLOT_COLOR}
               onChange={e => onChange(e.target.value)} style={{ ...box, padding: 2, cursor: 'pointer' }} />
      ) : (
        <span data-testid={`${testId}-swatch`} style={{ ...box, background: paint ?? 'var(--bg-2)' }} />
      )}
      <input
        data-testid={testId} aria-label={label} className="input" list={`${testId}-names`} placeholder={placeholder}
        style={{ flex: 1, minWidth: 0, fontSize: 12 }}
        title="A color name (white, red) matches any shade of it; a hex matches that exact color. Multi-color: hex,hex. Gradient: hex>hex"
        value={value}
        onFocus={e => e.target.select()}          // typing replaces what is there, no drag-selecting needed
        onChange={e => onChange(e.target.value)}
      />
      <datalist id={`${testId}-names`}>{Object.keys(COLOR_NAMES).map(n => <option key={n} value={n} />)}</datalist>
    </span>
  );
}
