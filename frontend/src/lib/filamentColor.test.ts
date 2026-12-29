// @vitest-environment node
// contracts/filament-color-cases.json is also run by backend/tests/services/test_filament_color.py: both must reproduce every case.
import { describe, expect, it } from 'vitest';
import corpusRaw from '../../../contracts/filament-color-cases.json?raw';
import { colorKey, describeColor, parseColor, swatchBackground } from './filamentColor';
import { slotSatisfies, NO_ASK, askFromMaterial, describeAsk } from './filamentAsk';

interface Corpus {
  parse: { text: string; kind: string | null; key: string | null; describe: string | null }[];
  match: { covers: string; ask: string; slot: string | null; match: boolean }[];
}
const corpus = JSON.parse(corpusRaw) as Corpus;

describe('filament color corpus', () => {
  it.each(corpus.parse)('parses $text', c => {
    expect(parseColor(c.text)?.kind ?? null).toBe(c.kind);
    expect(colorKey(c.text)).toBe(c.key);
    expect(describeColor(c.text)).toBe(c.describe);
  });

  it.each(corpus.match)('$covers', c => {
    expect(slotSatisfies({ ...NO_ASK, filament_color: c.ask }, { type: 'PLA', color: c.slot ?? '' })).toBe(c.match);
  });
});

describe('swatchBackground', () => {
  it('is solid for one hex, hard stripes for a multi, a blend for a gradient, none for text', () => {
    expect(swatchBackground('FF0000')).toBe('#ff0000');
    expect(swatchBackground('#FF0000,#0000FF')).toBe('linear-gradient(90deg, #ff0000 0% 50%, #0000ff 50% 100%)');
    expect(swatchBackground('#F00,#0F0,#00F')).toBe('linear-gradient(90deg, #f00 0% 33.33%, #0f0 33.33% 66.67%, #00f 66.67% 100%)');
    expect(swatchBackground('#FF0000>#0000FF')).toBe('linear-gradient(90deg, #ff0000, #0000ff)');
    expect(swatchBackground('Rainbow')).toBeNull();
    expect(swatchBackground(null)).toBeNull();
  });
});

describe('asks with a non-single color', () => {
  it('takes a material color as written unless it is one hex', () => {
    const m = { vendor: null, material: 'PLA', subtype: 'silk' };
    expect(askFromMaterial({ ...m, color_hex: '#FF0000,#0000FF' }).filament_color).toBe('#FF0000,#0000FF');
    expect(askFromMaterial({ ...m, color_hex: 'Rainbow' }).filament_color).toBe('Rainbow');
    expect(askFromMaterial({ ...m, color_hex: 'ff0000' }).filament_color).toBe('#ff0000');
  });

  it('describes the color in its own kind', () => {
    expect(describeAsk({ ...NO_ASK, filament_type: 'PLA', filament_color: '#ff0000>#0000ff' })).toBe('PLA #FF0000>#0000FF');
    expect(describeAsk({ ...NO_ASK, filament_color: 'Rainbow' })).toBe('Rainbow');
  });
});

describe('swatchBackground for a color name', () => {
  it('paints the name, aliases included, and leaves other text unpainted', () => {
    expect(swatchBackground('white')).toBe('#ffffff');
    expect(swatchBackground('Grey')).toBe('#808080');
    expect(swatchBackground('Rainbow')).toBeNull();
  });
});
