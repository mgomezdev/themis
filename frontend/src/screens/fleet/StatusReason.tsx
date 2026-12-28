import type { Printer } from '../../data/types';
import { Icons } from '../../components/icons';
import { NO_REASON } from '../../lib/statusReason';

/** Why a printer is paused or in error, spelled out on its card. A pause always says something; an error only with a reason
 *  (the status pill already says "Error", and a cancelled print reads as one). */
export function StatusReason({ printer: p, className = '' }: { printer: Printer; className?: string }) {
  const text = p.status === 'paused' ? (p.statusReason ?? NO_REASON)
    : p.status === 'error' ? p.statusReason : null;
  if (!text) return null;
  const tone = p.status === 'error' ? 'err' : 'warn';
  return (
    <div role="status" className={`status-reason tone-${tone} tint-bg row gap-2 small ${className}`} data-testid="status-reason">
      <span className={`status-reason-icon text-${tone}`}>{Icons.alert}</span>
      <span><strong>{p.status === 'error' ? 'Error' : 'Paused'}:</strong> {text}</span>
    </div>
  );
}
