import { describe, it, expect } from 'vitest';
import { HOUR_PX, span, ticks } from './forecastLayout';

const O = Date.parse('2026-12-01T07:00:00Z');

describe('forecastLayout (BIZ-397)', () => {
  it('places an interval in hours from the origin', () => {
    expect(span(O, 48, '2026-12-01T08:00:00Z', '2026-12-01T09:30:00Z')).toEqual([HOUR_PX, 1.5 * HOUR_PX]);
  });
  it('clips to the window and drops what is outside it', () => {
    expect(span(O, 2, '2026-12-01T06:00:00Z', '2026-12-01T10:00:00Z')).toEqual([0, 2 * HOUR_PX]);
    expect(span(O, 2, '2026-12-01T10:00:00Z', '2026-12-01T11:00:00Z')).toBeNull();
  });
  it('ticks each whole hour after the origin', () => {
    const t = ticks(Date.parse('2026-12-01T07:30:00Z'), 3);
    expect(t.map(([x]) => x)).toEqual([0.5 * HOUR_PX, 1.5 * HOUR_PX, 2.5 * HOUR_PX]);
  });
});
