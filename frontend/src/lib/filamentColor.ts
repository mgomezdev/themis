/** A filament color's text, read as one of four kinds — the client-side mirror of the server's `services/filament_color.py` (BIZ-311;
 *  spec docs/superpowers/specs/2026-10-19-filament-matching-design.md, section Color). Both are checked against
 *  contracts/filament-color-cases.json, so change the spec, the corpus and both implementations together.
 *
 *  single: one hex · multi: hexes joined by `,` (side by side along the strand; a set) · gradient: hexes joined by `>` (along the length; in
 *  order) · text, anything else (`Rainbow`; case and spacing ignored). Different kinds never match, except that a common color name asked
 *  for also matches a single hex of that family (`colorMatches`), because printers report exact hexes. */

export type ColorKind = 'single' | 'multi' | 'gradient' | 'text';
export interface FilamentColor { kind: ColorKind; hexes: string[]; label: string }   // hexes lower-case, no `#`, as written

const HEX = /^(?:[0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i;

const hexOf = (part: string): string | null => {
  const t = part.trim().replace(/^#+/, '');
  return HEX.test(t) ? t.toLowerCase() : null;
};

export function parseColor(value: string | null | undefined): FilamentColor | null {
  const text = (value ?? '').trim();
  if (!text) return null;
  const single = hexOf(text);
  if (single) return { kind: 'single', hexes: [single], label: text };
  const used = [',', '>'].filter(sep => text.includes(sep));
  if (used.length === 1) {
    const sep = used[0]!;
    const parts = text.split(sep).map(p => p.trim()).filter(Boolean);
    const hexes = parts.map(hexOf);
    if (parts.length && hexes.every(h => h !== null)) {
      const found = hexes.filter((h): h is string => h !== null);
      if (found.length === 1) return { kind: 'single', hexes: found, label: text };
      return { kind: sep === ',' ? 'multi' : 'gradient', hexes: found, label: text };
    }
  }
  return { kind: 'text', hexes: [], label: text };
}

/** Comparison key: equal keys = the same color (a single hex keeps the bare lower-case hex). */
export function colorKey(value: string | null | undefined): string | null {
  const c = parseColor(value);
  if (!c) return null;
  switch (c.kind) {
    case 'single': return c.hexes[0]!;
    case 'multi': return `multi:${[...new Set(c.hexes)].sort().join(',')}`;
    case 'gradient': return `gradient:${c.hexes.join('>')}`;
    case 'text': return `text:${c.label.split(/\s+/).join(' ').toLowerCase()}`;
  }
}

/** Human text: hexes upper-cased with `#`, in written order; text as written. */
export function describeColor(value: string | null | undefined): string | null {
  const c = parseColor(value);
  if (!c) return null;
  if (c.kind === 'text') return c.label;
  return c.hexes.map(h => `#${h.toUpperCase()}`).join(c.kind === 'gradient' ? '>' : ',');
}

// The names offered in the color field, with the swatch each one paints.
export const COLOR_NAMES: Record<string, string> = {
  black: '#000000', white: '#ffffff', gray: '#808080', red: '#d32f2f', orange: '#f57c00', yellow: '#fbc02d',
  green: '#388e3c', blue: '#1976d2', purple: '#7b1fa2', pink: '#ec407a', brown: '#795548',
};
const NAME_ALIASES: Record<string, string> = { grey: 'gray', silver: 'gray', violet: 'purple' };

/** The common color name `value` spells, aliases folded; null for anything else. */
function namedColor(value: string | null | undefined): string | null {
  const text = (value ?? '').trim().split(/\s+/).join(' ').toLowerCase();
  const name = NAME_ALIASES[text] ?? text;
  return Object.prototype.hasOwnProperty.call(COLOR_NAMES, name) ? name : null;
}

/** The common color name a hex (lower-case, no `#`; 3, 6 or 8 digits, alpha ignored) reads as. */
export function colorFamily(hex: string): string {
  const h = hex.length === 3 ? [...hex].map(c => c + c).join('') : hex.slice(0, 6);
  const [r, g, b] = [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16)) as [number, number, number];
  const top = Math.max(r, g, b), low = Math.min(r, g, b);
  const light = (top + low) / 510, chroma = (top - low) / 255;
  if (top <= 51) return 'black';
  if (chroma < 0.12) return light >= 0.85 ? 'white' : light <= 0.2 ? 'black' : 'gray';
  const hue = top === r ? (60 * ((g - b) / (top - low)) + 360) % 360
    : top === g ? 60 * ((b - r) / (top - low)) + 120
    : 60 * ((r - g) / (top - low)) + 240;
  if (hue < 15 || hue >= 345) return light > 0.7 ? 'pink' : 'red';
  if (hue < 45) return light <= 0.42 ? 'brown' : 'orange';
  if (hue < 70) return 'yellow';
  if (hue < 170) return 'green';
  if (hue < 250) return 'blue';
  if (hue < 290) return 'purple';
  if (hue < 315) return light > 0.6 ? 'pink' : 'purple';
  return light < 0.35 ? 'purple' : 'pink';
}

/** Does a slot color satisfy an ask color? Equal keys, or a color name asked against a slot of that name or family. */
export function colorMatches(ask: string | null | undefined, slot: string | null | undefined): boolean {
  if (colorKey(ask) === colorKey(slot)) return true;
  const name = namedColor(ask), found = parseColor(slot);
  if (!name || !found) return false;
  if (found.kind === 'single') return colorFamily(found.hexes[0]!) === name;
  return found.kind === 'text' && namedColor(found.label) === name;
}

/** A CSS `background` for a swatch: a solid hex, hard-stop stripes for a multi, a smooth blend for a gradient; null for text or blank
 *  (the swatch keeps its neutral fill and shows the label as its title). A common color name paints its own swatch. */
export function swatchBackground(value: string | null | undefined): string | null {
  const c = parseColor(value);
  if (!c) return null;
  if (c.kind === 'text') { const name = namedColor(c.label); return name ? COLOR_NAMES[name]! : null; }
  const hexes = c.hexes.map(h => `#${h}`);
  if (c.kind === 'single') return hexes[0]!;
  if (c.kind === 'gradient') return `linear-gradient(90deg, ${hexes.join(', ')})`;
  const step = 100 / hexes.length;
  const stops = hexes.map((h, i) => `${h} ${+(i * step).toFixed(2)}% ${+((i + 1) * step).toFixed(2)}%`);
  return `linear-gradient(90deg, ${stops.join(', ')})`;
}
