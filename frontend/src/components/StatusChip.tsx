import { useState, type ReactNode } from 'react';

/** A sidebar status chip: coloured dot, name and status; clicking it toggles `details` (when given) underneath. */
export function StatusChip({ dotColor, glow, name, status, title, details, ...data }: {
  dotColor: string; glow: boolean; name: string; status: string; title?: string; details?: ReactNode;
  'data-testid'?: string; 'data-tone'?: string;
}) {
  const [expanded, setExpanded] = useState(false);
  return (
    <div style={{ padding: '4px 8px', fontSize: 13 }} {...data}>
      <button
        onClick={() => setExpanded(e => !e)}
        title={title}
        style={{
          display: 'flex', alignItems: 'center', gap: 6,
          background: 'none', border: 'none', cursor: 'pointer',
          color: 'inherit', padding: 0, width: '100%',
        }}
      >
        <span style={{
          width: 8, height: 8, borderRadius: '50%',
          background: dotColor, flexShrink: 0,
          boxShadow: glow ? `0 0 4px ${dotColor}` : 'none',
        }} />
        <span>{name}</span>
        <span style={{ color: 'var(--text-3)', marginLeft: 'auto' }}>{status}</span>
      </button>
      {expanded && details && (
        <div style={{ marginTop: 6, paddingLeft: 14, fontSize: 12, color: 'var(--text-3)' }}>{details}</div>
      )}
    </div>
  );
}
