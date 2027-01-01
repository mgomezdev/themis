import { StatusChip } from './StatusChip';
import { sourceTone, useLibrarySources, type SourceTone } from '../api/library';

const DOT_COLORS: Record<SourceTone, string> = {
  success: 'var(--ok)',
  syncing: 'var(--warn)',
  fail: 'var(--err)',
  setup: 'var(--idle)',
  never: 'var(--idle)',
};

const STATUS_LABEL: Record<SourceTone, string> = {
  success: 'synced',
  syncing: 'syncing…',
  fail: 'sync failing',
  setup: 'needs setup',
  never: 'not synced',
};

/** Sidebar chips, one per enabled library source (a connected model library), with its catalog sync health. */
export function LibrarySourceChips() {
  return <>{useLibrarySources().map(source => {
    const tone = sourceTone(source);
    const lastSync = source.last_sync_at ? new Date(source.last_sync_at).toLocaleString() : 'never';
    return (
      <StatusChip key={source.plugin_id} data-testid="library-source-chip" data-tone={tone}
        dotColor={DOT_COLORS[tone]} glow={tone === 'success'} name={source.name} status={STATUS_LABEL[tone]}
        title={`Last successful sync: ${lastSync}`}
        details={
          <>
            <div>{source.file_count.toLocaleString()} {source.file_count === 1 ? 'file' : 'files'}</div>
            <div>Last successful sync: {lastSync}</div>
            {source.error && <div style={{ color: 'var(--err)', marginTop: 4 }}>{source.error}</div>}
          </>
        } />
    );
  })}</>;
}

/** The same health as dots for the strip that replaces the sidebar on phones and tablets. */
export function LibrarySourceBubbles() {
  return <>{useLibrarySources().map(source => {
    const tone = sourceTone(source);
    return (
      <span key={source.plugin_id} className="service-bubble" data-testid="library-source-bubble" data-tone={tone}>
        <span className="service-dot" style={{ background: DOT_COLORS[tone] }} />
        {source.name}{tone === 'success' ? '' : ` ${STATUS_LABEL[tone]}`}
      </span>
    );
  })}</>;
}
