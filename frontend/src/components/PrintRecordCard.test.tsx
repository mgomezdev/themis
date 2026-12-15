import { describe, it, expect } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { PrintRecordCard, type PrintRecord } from './PrintRecordCard';

const reported = { type: 'PLA', subtype: null, color: '#FF0000', filament_id: null, name: null };
const record = (over: Partial<PrintRecord> = {}): PrintRecord => ({
  record_version: 1, sent_at: '2026-12-01T10:15:00Z', attempt_id: 'a1',
  model_file: { id: null, name: 'bracket.3mf', folder: null, content_hash: null },
  presliced: false,
  slicing: {
    printer_profile: 'Bambu X1C 0.4', process_profile: '0.20mm Standard', filament_profiles: ['Generic PLA'],
    slicer: { provider: 'laminus', name: 'OrcaSlicer', version: '2.3.1' }, saved_slice_id: null,
  },
  printer: { id: null, name: 'Printer A' },
  filaments: [
    { model_filament: 1, slot: 0, reported, filament_profile: 'Generic PLA', inventory: { provider: 'spoolman', spool_ref: '5' },
      spool: { status: 'recorded', name: 'Matte Red', brand: 'Polymaker', material: 'PLA', color: null, lot: 'L42', weight_before_g: 812.4 } },
    { model_filament: 2, slot: 1, reported, filament_profile: null, inventory: { provider: 'spoolman', spool_ref: '6' },
      spool: { status: 'pending' } },
    { model_filament: 3, slot: 2, reported, filament_profile: null, inventory: null, spool: null },
  ],
  ...over,
});

describe('PrintRecordCard (BIZ-423)', () => {
  it('shows the file, printer, slicer, profiles and each slot’s spool with its lot and start weight', () => {
    render(<PrintRecordCard record={record()} />);
    const card = within(screen.getByTestId('print-record'));
    expect(card.getByText('bracket.3mf')).toBeTruthy();
    expect(card.getByText('Printer A')).toBeTruthy();
    expect(card.getByText('OrcaSlicer 2.3.1')).toBeTruthy();
    expect(card.getByText('Bambu X1C 0.4')).toBeTruthy();
    expect(card.getByText('0.20mm Standard')).toBeTruthy();
    const slots = card.getAllByTestId('print-record-filament');
    expect(slots).toHaveLength(3);
    expect(slots[0]!.textContent).toContain('Slot 1');
    expect(slots[0]!.textContent).toContain('Polymaker · Matte Red · lot L42 · 812 g at start');
    expect(slots[1]!.textContent).toContain('Reading spool…');
    expect(slots[2]!.textContent).toContain('No spool linked');
  });

  it('says a pre-sliced file had no slicing step, and dashes what is unknown', () => {
    render(<PrintRecordCard record={record({ presliced: true, slicing: null, printer: { id: null, name: null }, filaments: [] })} />);
    const card = within(screen.getByTestId('print-record'));
    expect(card.getByText('Pre-sliced file')).toBeTruthy();
    expect(card.queryByText('OrcaSlicer 2.3.1')).toBeNull();
    expect(card.getByText('—')).toBeTruthy();                // printer name unknown
    expect(card.queryByText('Filaments')).toBeNull();
  });
});
