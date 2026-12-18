// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { platesToLocal } from './model';
import { asFileId } from '../../api/ids';

describe('platesToLocal', () => {
  it('maps a plate with its estimate and thumbnail', () => {
    expect(platesToLocal([{ plate_number: 2, estimated_time: 600, filament_g: 5, thumbnail_path: 'a/b.png' }], asFileId(7))[0])
      .toMatchObject({ id: 'plate-2', index: 2, estTime: 10, thumbnailPath: 'a/b.png', fileId: 7 });
  });

  it('a plate without an estimate or thumbnail (both optional in the API) is 0 minutes and null, not NaN/undefined', () => {
    const [p] = platesToLocal([{ plate_number: 1 }], asFileId(7));
    expect(p!.estTime).toBe(0);
    expect(p!.thumbnailPath).toBeNull();
  });
});
