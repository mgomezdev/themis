// The Builder's non-printed parts (hardware, e.g. magnets/screws): name, quantity, unit cost, allocated.
import type { Dispatch } from 'react';
import { Icons } from '../icons';
import type { LocalPart } from '../../lib/projectDraft';
import type { BuilderAction } from '../../lib/projectBuilderState';

export function ProjectPartsEditor({ parts, dispatch, onPrint }: {
  parts: LocalPart[]; dispatch: Dispatch<BuilderAction>;
  /** Turn a printed library part that came in without a file into items to print, now that it may have one. */
  onPrint?: (part: LocalPart) => void;
}) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-1)' }}>
          Non-printed parts ({parts.length})
        </span>
        <button
          className="btn ghost sm"
          onClick={() => dispatch({ type: 'addPart' })}
        >
          + Add part
        </button>
      </div>
      {parts.map(pt => (
        <div key={pt.localId} className="project-part">
          <input
            className="input project-part-name"
            aria-label="Part name"
            placeholder="e.g. 3mm magnet"
            value={pt.name}
            onChange={e => dispatch({ type: 'updatePart', localId: pt.localId, patch: { name: e.target.value } })}
          />
          <input
            type="number"
            className="input"
            min={1}
            aria-label="Quantity"
            value={pt.quantity}
            onChange={e => dispatch({ type: 'updatePart', localId: pt.localId, patch: { quantity: Math.max(1, parseInt(e.target.value) || 1) } })}
            style={{ width: 64, textAlign: 'center' }}
          />
          <input
            type="number"
            className="input"
            min={0}
            step="0.01"
            placeholder="$ each"
            aria-label="Unit cost"
            value={pt.unitCost}
            onChange={e => dispatch({ type: 'updatePart', localId: pt.localId, patch: { unitCost: e.target.value } })}
            style={{ width: 84 }}
          />
          <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer',
                          fontSize: 12, color: 'var(--text-3)', whiteSpace: 'nowrap' }}>
            <input
              type="checkbox"
              checked={pt.allocated}
              onChange={e => dispatch({ type: 'updatePart', localId: pt.localId, patch: { allocated: e.target.checked } })}
            />
            Allocated
          </label>
          <button
            className="btn ghost icon sm"
            onClick={() => dispatch({ type: 'remove', kind: 'part', localId: pt.localId })}
            title="Remove part"
          >
            {Icons.x}
          </button>
          {pt.needsFile && (
            <span className="row gap-2 wrap project-part-waiting">
              <span className="pill warn">Not printed yet</span>
              <span className="tiny muted">It had no file when it was added.</span>
              {onPrint && <button className="btn sm" aria-label={`Print ${pt.name}`} onClick={() => onPrint(pt)}>Print it</button>}
            </span>
          )}
        </div>
      ))}
    </div>
  );
}
