import type { components } from '../api/schema.gen';
import { Kv } from './ui';

export type PrintRecord = components['schemas']['PrintRecordOut'];
type Filament = components['schemas']['PrintRecordFilamentOut'];

const dash = (v: string | number | null | undefined) => (v == null || v === '' ? '—' : String(v));

function slicerLabel(s: components['schemas']['PrintRecordSlicerOut']): string {
  const parts = [s.name ?? s.provider, s.version].filter(Boolean);
  return parts.length > 0 ? parts.join(' ') : '—';
}

function spoolLine(f: Filament): string {
  const s = f.spool;
  if (!s) return f.inventory ? 'Linked spool' : 'No spool linked';
  if (s.status === 'pending') return 'Reading spool…';
  if (s.status === 'unknown') return 'Spool details unavailable';
  const name = [s.brand, s.name ?? s.material, s.color].filter(Boolean).join(' · ');
  const lot = s.lot ? ` · lot ${s.lot}` : '';
  const weight = s.weight_before_g != null ? ` · ${s.weight_before_g.toFixed(0)} g at start` : '';
  return `${name || 'Spool'}${lot}${weight}`;
}

/**
 * What a print was made with (BIZ-423), frozen when the printer started it: the model file, the slicer
 * and its profiles, the printer, and each filament slot with its spool. "—" means not known.
 */
export function PrintRecordCard({ record }: { record: PrintRecord }) {
  return (
    <div className="card" style={{ padding: 20 }} data-testid="print-record">
      <div className="row between" style={{ marginBottom: 12 }}>
        <div className="tag-key">Print record</div>
        <span className="tiny muted">Sent {record.sent_at.replace('T', ' ').slice(0, 16)}</span>
      </div>
      <div className="col gap-2">
        <Kv k="Model file" v={dash(record.model_file.name)} />
        <Kv k="Printer" v={dash(record.printer.name)} />
        {record.presliced || !record.slicing ? (
          <Kv k="Slicing" v="Pre-sliced file" />
        ) : (
          <>
            <Kv k="Slicer" v={slicerLabel(record.slicing.slicer)} />
            <Kv k="Printer profile" v={dash(record.slicing.printer_profile)} />
            <Kv k="Process profile" v={dash(record.slicing.process_profile)} />
          </>
        )}
      </div>
      {record.filaments.length > 0 && (
        <div style={{ marginTop: 14 }}>
          <div className="tiny muted" style={{ marginBottom: 6 }}>Filaments</div>
          <div className="col gap-2">
            {record.filaments.map((f, i) => (
              <div key={`${f.model_filament ?? 'x'}-${f.slot}-${i}`} className="small" data-testid="print-record-filament">
                <span className="num">Slot {f.slot + 1}</span>
                {' · '}
                {[f.reported.type, f.reported.color].filter(Boolean).join(' ') || 'Unknown filament'}
                {f.filament_profile && <span className="muted"> · {f.filament_profile}</span>}
                <div className="tiny muted">{spoolLine(f)}</div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
