import { describe, expect, it } from 'vitest';
import { plateLabel } from './plateLabel';

describe('plateLabel', () => {
  it('prefers the name, then the place in the project, then the plate of the file', () => {
    const job = { plate_number: 1, project_plate_number: 2, project_plate_count: 3 };
    expect(plateLabel({ ...job, name: 'Top drawer' })).toBe('Top drawer');
    expect(plateLabel(job)).toBe('Plate 2 of 3');
    expect(plateLabel({ plate_number: 4, project_plate_number: null })).toBe('Plate 4');
  });
});
