import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { ApiJobDetails } from '../../api/queue';
import { ActualCard } from './UsageCards';

const card = (over: Record<string, unknown>) => {
  const job = {
    status: 'complete', actual_filament_grams: 329, actual_seconds: 33261, estimate_seconds: null,
    printed_seconds: 36521, actual_filament_breakdown: null, deduction_skipped: null, deduction_note: null, ...over,
  } as unknown as ApiJobDetails;
  return render(<ActualCard job={job} />);
};
const row = (label: string) => screen.getByText(label).parentElement?.textContent;

describe('ActualCard', () => {
  afterEach(cleanup);

  it('shows the estimate, the real time and the difference', () => {
    card({});
    expect(row('Estimated time')).toBe('Estimated time9h 14m');
    expect(row('Real time')).toBe('Real time10h 9m');
    expect(row('Difference')).toBe('Difference+54m (+10%)');
  });

  it('has no difference when the printer reported no time', () => {
    card({ printed_seconds: null });
    expect(row('Real time')).toBe('Real time—');
    expect(screen.queryByText('Difference')).toBeNull();
  });

  it('still shows a measured time when the filament is unknown', () => {
    card({ actual_filament_grams: null });
    expect(row('Real time')).toBe('Real time10h 9m');
  });
});
