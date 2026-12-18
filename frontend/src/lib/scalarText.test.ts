// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { scalarText } from './scalarText';

describe('scalarText', () => {
  it('stringifies scalars', () => {
    expect(scalarText('a')).toBe('a');
    expect(scalarText(0)).toBe('0');
    expect(scalarText(false)).toBe('false');
  });
  it('has no text for null, undefined, objects or arrays', () => {
    for (const v of [null, undefined, {}, { a: 1 }, [1]]) expect(scalarText(v)).toBeUndefined();
  });
});
