import { describe, expect, it } from 'vitest';
import { timeDelta } from './timeDelta';

describe('timeDelta', () => {
  it('shows a longer and a shorter print with its share of the estimate', () => {
    expect(timeDelta(33261, 36521)).toBe('+54m (+10%)');
    expect(timeDelta(3600, 3000)).toBe('−10m (−17%)');
  });
  it('calls a difference under half a minute on estimate', () => {
    expect(timeDelta(3600, 3620)).toBe('on estimate');
  });
  it('is null without both figures', () => {
    expect(timeDelta(null, 60)).toBeNull();
    expect(timeDelta(0, 60)).toBeNull();
    expect(timeDelta(60, null)).toBeNull();
  });
});
