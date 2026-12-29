// Job detail: one eligible printer's slicing configuration, with its slice / low-stock / filament-match status.
import type { ApiJobPrinterConfig } from '../../api/queue';
import { typeBadge } from '../../api/fleet';
import { PrinterThumb } from '../../components/ui';
import { askIsUndefined, describeAsk } from '../../lib/filamentAsk';
import { swatchBackground } from '../../lib/filamentColor';

function SliceStatus({ cfg }: { cfg: ApiJobPrinterConfig }) {
  if (cfg.slice_failed) {
    return (
      <div className="tone-err tint" style={{ marginTop: 8, padding: '8px 10px', borderRadius: 6 }}>
        <div style={{ color: 'var(--err)', fontSize: 12, fontWeight: 600, marginBottom: 2 }}>Slice failed</div>
        {cfg.slice_error && (
          <div className="mono tiny" style={{ color: 'var(--err)', opacity: 0.8, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{cfg.slice_error}</div>
        )}
      </div>
    );
  }
  return null;
}

function LowStockStatus({ cfg }: { cfg: ApiJobPrinterConfig }) {
  if (!cfg.low_stock_warning) return null;
  return (
    <div className="tone-warn tint" style={{ marginTop: 8, padding: '8px 10px', borderRadius: 6 }}>
      <div style={{ color: 'var(--warn)', fontSize: 12, fontWeight: 600, marginBottom: 2 }}>Low filament</div>
      <div className="tiny" style={{ color: 'var(--warn)', opacity: 0.85 }}>{cfg.low_stock_warning.message}</div>
    </div>
  );
}

/** Why this printer cannot take the job right now (the job stays queued; loading the right filament makes it claimable). */
function FilamentMatchStatus({ cfg }: { cfg: ApiJobPrinterConfig }) {
  const m = cfg.filament_match;
  if (!m || m.eligible) return null;
  return (
    <div className="tone-warn tint" data-testid="filament-match-reasons" style={{ marginTop: 8, padding: '8px 10px', borderRadius: 6 }}>
      <div style={{ color: 'var(--warn)', fontSize: 12, fontWeight: 600, marginBottom: 2 }}>Filament doesn't match</div>
      {m.reasons.map((r, i) => <div key={i} className="tiny" style={{ color: 'var(--warn)', opacity: 0.85 }}>{r}</div>)}
    </div>
  );
}

export function PrinterConfigCard({ cfg, isAssigned }: { cfg: ApiJobPrinterConfig; isAssigned: boolean }) {
  const badge = typeBadge(cfg.printer_type);
  return (
    <div style={{
      padding: 14, borderRadius: 10,
      background: isAssigned ? 'var(--bg-2)' : 'var(--bg-0)',
      border: `1px solid ${isAssigned ? 'var(--accent)' : 'var(--border-1)'}`,
    }}>
      <div className="row gap-2" style={{ alignItems: 'center', marginBottom: 12 }}>
        <PrinterThumb printerId={cfg.printer_id} />
        <span className={`elig ${isAssigned ? 'on' : 'off'}`}
              style={isAssigned ? { background: 'var(--accent-tint)' } : undefined}>
          {badge}
        </span>
        <div className="col grow min-0">
          <div className="small fw-500">{cfg.printer_name}</div>
          <div className="tiny muted">{cfg.printer_type}</div>
        </div>
        {isAssigned && (
          <span style={{ fontSize: 11, fontWeight: 600, color: 'var(--accent)', letterSpacing: '0.05em' }}>ASSIGNED</span>
        )}
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
        <div>
          <div className="tag-key" style={{ marginBottom: 4 }}>Print profile</div>
          <div className="small" style={{ color: 'var(--text-1)' }}>{cfg.print_profile || '—'}</div>
        </div>
        <div>
          <div className="tag-key" style={{ marginBottom: 4 }}>Filament</div>
          <div className="row gap-2">
            {cfg.filament_color && (
              <div style={{
                width: 14, height: 14, borderRadius: 3, flexShrink: 0,
                background: swatchBackground(cfg.filament_color) ?? undefined,
                border: '1px solid rgba(255,255,255,0.15)',
              }} />
            )}
            <div className="col min-0">
              <div className="small" style={{ color: 'var(--text-1)' }}>
                {askIsUndefined(cfg) ? 'Any loaded filament' : describeAsk(cfg)}
              </div>
              {cfg.filament_profile && (
                <div className="tiny muted" style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {cfg.filament_profile}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      <SliceStatus cfg={cfg} />
      <FilamentMatchStatus cfg={cfg} />
      <LowStockStatus cfg={cfg} />
    </div>
  );
}
