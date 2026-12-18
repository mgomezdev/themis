// @vitest-environment node
import { describe, it, expect, vi, afterEach } from 'vitest';
import { timeZoneOptions } from './timeZones';

afterEach(() => vi.restoreAllMocks());

describe('timeZoneOptions (BIZ-403)', () => {
  it('lists UTC first, then the browser zones sorted, without duplicates', () => {
    vi.spyOn(Intl as unknown as { supportedValuesOf: () => string[] }, 'supportedValuesOf').mockReturnValue(['Europe/Berlin', 'America/Chicago', 'UTC']);
    expect(timeZoneOptions('UTC')).toEqual(['UTC', 'America/Chicago', 'Europe/Berlin']);
  });

  it('keeps a stored zone the browser does not list', () => {
    vi.spyOn(Intl as unknown as { supportedValuesOf: () => string[] }, 'supportedValuesOf').mockReturnValue(['Europe/Berlin']);
    expect(timeZoneOptions('Etc/GMT+5')).toEqual(['UTC', 'Etc/GMT+5', 'Europe/Berlin']);
  });
});
