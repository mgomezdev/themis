/** A filament color's text, read as one of four kinds — the client-side mirror of the server's `services/filament_color.py` (BIZ-311;
 *  spec docs/superpowers/specs/2026-10-19-filament-matching-design.md, section Color). Both are checked against
 *  contracts/filament-color-cases.json, so change the spec, the corpus and both implementations together.
 *
 *  single: one hex · multi: hexes joined by `,` (side by side along the strand; a set) · gradient: hexes joined by `>` (along the length; in
 *  order) · text, anything else (`Rainbow`; case and spacing ignored). Different kinds never match. */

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

/** A CSS `background` for a swatch: a solid hex, hard-stop stripes for a multi, a smooth blend for a gradient; null for text or blank
 *  (the swatch keeps its neutral fill and shows the label as its title). */
export function swatchBackground(value: string | null | undefined): string | null {
  const c = parseColor(value);
  if (!c || c.kind === 'text') return null;
  const hexes = c.hexes.map(h => `#${h}`);
  if (c.kind === 'single') return hexes[0]!;
  if (c.kind === 'gradient') return `linear-gradient(90deg, ${hexes.join(', ')})`;
  const step = 100 / hexes.length;
  const stops = hexes.map((h, i) => `${h} ${+(i * step).toFixed(2)}% ${+((i + 1) * step).toFixed(2)}%`);
  return `linear-gradient(90deg, ${stops.join(', ')})`;
}
