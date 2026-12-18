// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { detailOfBody, parseJson } from './jsonBody';

describe('detailOfBody', () => {
  it('returns a string detail', () => {
    expect(detailOfBody({ detail: 'nope' })).toBe('nope');
  });
  it.each([null, undefined, 'detail', 5, [], {}, { detail: 3 }, { detail: [{ msg: 'x' }] }])(
    'returns undefined for %j',
    (body) => expect(detailOfBody(body)).toBeUndefined(),
  );
});

describe('parseJson', () => {
  it('parses text and throws on malformed input', () => {
    expect(parseJson('{"a":1}')).toEqual({ a: 1 });
    expect(() => parseJson('{')).toThrow();
  });
});
