import { useState, useMemo, useEffect, useRef } from 'react';
import { plateLabel } from '../lib/plateLabel';
import { Link, useNavigate } from 'react-router-dom';
import { matColor, fmtTime } from '../data/helpers';
import { StatusPill, Progress, MaterialChip, Empty, ListState, LoadError, ConfirmButton } from '../components/ui';
import { Icons } from '../components/icons';
import { useFilePlates } from '../api/queue';
import {
  useOrders, getOrder, updateOrder, deleteOrder,
  type ApiOrder, type ApiOrderDetail, type OrderJobSummary,
} from '../api/orders';

type Filter = 'open' | 'all' | 'customer' | 'internal';

function PartsTable({ order }: { order: ApiOrder }) {
  if (order.parts.length === 0) {
    return <div className="tiny muted" style={{ padding: '12px 18px' }}>No parts listed.</div>;
  }
  return (
    <table className="tbl">
      <thead>
        <tr>
          <th style={{ paddingLeft: 18 }}>Part</th>
          <th style={{ width: 140 }}>Material</th>
          <th style={{ width: 90 }}>Qty</th>
          <th style={{ width: 120, textAlign: 'right', paddingRight: 18 }}>Est. each</th>
        </tr>
      </thead>
      <tbody>
        {order.parts.map(p => (
          <tr key={p.id}>
            <td style={{ paddingLeft: 18, fontWeight: 500 }}>{p.name || <span className="muted">unnamed</span>}</td>
            <td><MaterialChip material={p.material} color={p.filament_color ?? matColor(p.material)} /></td>
            <td className="num small">{p.qty}</td>
            <td className="num small" style={{ textAlign: 'right', paddingRight: 18 }}>{fmtTime(p.est_minutes)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function JobsFilling({ jobs }: { jobs: OrderJobSummary[] }) {
  const navigate = useNavigate();
  const fileIds = useMemo(() => [...new Set(jobs.map(j => j.uploaded_file_id))], [jobs]);
  const { getPlate } = useFilePlates(fileIds);
  if (jobs.length === 0) {
    return <div className="tiny muted" style={{ padding: '12px 18px' }}>No jobs linked yet.</div>;
  }
  return (
    <div className="col gap-2" style={{ padding: '12px 18px' }}>
      {jobs.map(j => {
        const plate = getPlate(j.uploaded_file_id, j.plate_number);
        return (
          <button
            key={j.id}
            onClick={e => { e.stopPropagation(); navigate(`/jobs/${j.id}`); }}
            className="row between"
            style={{
              padding: '10px 12px', background: 'var(--bg-1)', borderRadius: 8,
              border: '1px solid var(--border-1)', cursor: 'pointer',
              color: 'inherit', fontFamily: 'inherit', textAlign: 'left', width: '100%',
              transition: 'background 120ms',
            }}
            onMouseEnter={e => (e.currentTarget.style.background = 'var(--bg-2)')}
            onMouseLeave={e => (e.currentTarget.style.background = 'var(--bg-1)')}
          >
            <div className="row gap-3" style={{ alignItems: 'center', minWidth: 0 }}>
              <span className="mono tiny muted">#{j.id}</span>
              <div style={{ fontWeight: 500, fontSize: 13 }}>{plateLabel(j)}</div>
              <StatusPill status={j.status as never} />
            </div>
            <div className="row gap-3" style={{ alignItems: 'center', flexShrink: 0 }}>
              <span className="num tiny muted">{plate?.estimated_time ? fmtTime(Math.round(plate.estimated_time / 60)) : '—'}</span>
              <span className="tiny muted" style={{ opacity: 0.5 }}>→</span>
            </div>
          </button>
        );
      })}
    </div>
  );
}

function OrderAccordion({ order, expanded, onToggle, onChanged }: {
  order: ApiOrder;
  expanded: boolean;
  onToggle: () => void;
  onChanged: () => void;
}) {
  const navigate = useNavigate();
  const [detail, setDetail] = useState<ApiOrderDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const pct = Math.round(order.progress * 100);
  const mounted = useRef(true);
  useEffect(() => () => { mounted.current = false; }, []);

  useEffect(() => {
    if (!expanded) { setDetail(null); return; }
    let alive = true;
    getOrder(order.id).then(d => { if (alive) setDetail(d); }).catch(console.error);
    return () => { alive = false; };
  }, [expanded, order.id, order.updated_at]);

  async function toggleHold(e: React.MouseEvent) {
    e.stopPropagation();
    setBusy(true);
    try { await updateOrder(order.id, { on_hold: !order.on_hold }); onChanged(); }
    finally { if (mounted.current) setBusy(false); }
  }

  async function remove() {
    setBusy(true);
    try { await deleteOrder(order.id); onChanged(); }
    finally { if (mounted.current) setBusy(false); }
  }

  return (
    <div className="card" style={{ padding: 0, overflow: 'hidden', borderColor: expanded ? 'var(--border-3)' : 'var(--border-1)' }}>
      <button onClick={onToggle} aria-label={`order-${order.id}`}
              style={{ width: '100%', background: 'transparent', border: 'none', color: 'inherit', textAlign: 'left', padding: '14px 18px', cursor: 'pointer', display: 'block' }}>
        <div aria-hidden="true" className="row gap-4">
          <div style={{ width: 20, color: 'var(--text-3)', transform: expanded ? 'rotate(90deg)' : 'none', transition: 'transform 160ms ease', display: 'inline-flex' }}>{Icons.chevR}</div>
          <div className="col" style={{ width: 130, flexShrink: 0 }}>
            <span className="mono tiny muted">#{order.id}</span>
            <span className={`tiny tint-bg ${order.order_type === 'internal' ? 'tone-idle' : 'tone-info tone-text'}`} style={{
              padding: '1px 6px', borderRadius: 4, marginTop: 3, alignSelf: 'flex-start',
              ...(order.order_type === 'internal' ? { color: 'var(--text-1)' } : {}), fontWeight: 500,
            }}>{order.order_type === 'internal' ? 'INTERNAL' : 'CUSTOMER'}</span>
          </div>
          <div className="col" style={{ flex: '1 1 0', minWidth: 0 }}>
            <div style={{ fontWeight: 500, fontSize: 14, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{order.title}</div>
            <div className="tiny muted" style={{ marginTop: 2, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{order.customer}</div>
          </div>
          <div className="col" style={{ width: 90, flexShrink: 0 }}>
            <span className="tag-key">DUE</span>
            <span className="num small" style={{ marginTop: 2 }}>{order.due_date ? order.due_date.slice(5) : '—'}</span>
          </div>
          <div className="col" style={{ width: 100, flexShrink: 0 }}>
            <span className="tag-key">PAID</span>
            <span className="num small" style={{
              marginTop: 2,
              color: order.payment_status === 'paid' ? 'var(--ok)' : order.payment_status === 'partial' ? 'var(--warn)' : 'var(--text-3)',
            }}>
              {order.amount_paid != null ? `$${order.amount_paid.toFixed(2)}` : '—'}
            </span>
          </div>
          <div className="col" style={{ width: 140, flexShrink: 0 }}>
            <div className="row between">
              <span className="tag-key">JOBS</span>
              <span className="num tiny" style={{ color: pct === 100 ? 'var(--ok)' : 'var(--text-1)' }}>{pct}%</span>
            </div>
            <div style={{ marginTop: 6 }}><Progress value={pct} /></div>
          </div>
          <div style={{ width: 110, flexShrink: 0, display: 'flex', justifyContent: 'flex-end' }}>
            <StatusPill status={order.status} />
          </div>
        </div>
      </button>

      {expanded && (
        <div style={{ borderTop: '1px solid var(--border-1)', background: 'var(--bg-0)' }}>
          <div className="row gap-4" style={{ padding: '12px 18px 0' }}>
            <div className="tiny muted">Paid: <strong style={{ color: 'var(--text-1)' }}>{order.amount_paid != null ? `$${order.amount_paid.toFixed(2)}` : '—'}</strong> ({order.payment_status})</div>
            <div className="tiny muted">Filament cost: <strong style={{ color: 'var(--text-1)' }}>{order.filament_cost_total != null ? `$${order.filament_cost_total.toFixed(2)}` : '—'}</strong></div>
          </div>
          <div className="row between" style={{ padding: '12px 18px', alignItems: 'center' }}>
            <div className="tiny muted">{order.notes || `${order.job_count} job${order.job_count === 1 ? '' : 's'} linked`}</div>
            <div className="row gap-2">
              <button className="btn sm" disabled={busy} onClick={e => void toggleHold(e)}>{order.on_hold ? 'Release hold' : 'Hold'}</button>
              <button className="btn sm" onClick={(e) => { e.stopPropagation(); navigate(`/orders/${order.id}/edit`); }}>{Icons.copy} Edit</button>
              <ConfirmButton className="btn ghost sm text-err" disabled={busy}
                             prompt={`Delete order for ${order.customer}? Linked jobs stay in the queue.`}
                             onConfirm={() => void remove()}>{Icons.trash} Delete</ConfirmButton>
            </div>
          </div>
          <div style={{ padding: '0 0 8px' }}>
            <div style={{ padding: '0 18px 6px' }}><span className="tag-key">Parts · {order.parts.length}</span></div>
            <PartsTable order={order} />
          </div>
          <div style={{ borderTop: '1px solid var(--border-1)' }}>
            <div style={{ padding: '12px 18px 4px' }}><span className="tag-key">Jobs filling this order</span></div>
            <JobsFilling jobs={detail?.jobs ?? []} />
          </div>
        </div>
      )}
    </div>
  );
}

export function OrdersScreen() {
  const { orders, refetch, status: loadStatus, error: loadError } = useOrders();
  const [expanded, setExpanded] = useState<number | null>(null);
  const [filter, setFilter] = useState<Filter>('open');

  const filtered = useMemo(() => orders.filter(o => {
    if (filter === 'open') return o.status !== 'complete';
    if (filter === 'customer') return o.order_type === 'customer';
    if (filter === 'internal') return o.order_type === 'internal';
    return true;
  }), [orders, filter]);

  return (
    <div className="col gap-4" style={{ maxWidth: 1200 }}>
      <div className="tiny muted" data-testid="orders-banner">
        Orders now group internal jobs only. Customer sales and payments are recorded on{' '}
        <Link to="/projects">projects</Link>; earlier customer orders were converted to projects.
      </div>
      <div className="row gap-2">
        {([['open', 'Open'], ['all', 'All'], ['customer', 'Customer'], ['internal', 'Internal']] as const).map(([k, l]) => (
          <button key={k} onClick={() => setFilter(k)} aria-pressed={filter === k} className="btn sm chip">{l}</button>
        ))}
        <div className="grow" />
        <span className="tiny muted">{filtered.length} {filtered.length === 1 ? 'order' : 'orders'}</span>
      </div>
      {loadStatus === 'error' && <LoadError what="orders" error={loadError} onRetry={refetch} />}

      {filtered.length === 0 ? (
        <ListState status={loadStatus} what="orders"
                   empty={<Empty title="No orders" sub="Create one from the New order button." icon={Icons.orders} />} />
      ) : (
        <div className="col" style={{ gap: 10 }}>
          {filtered.map(o => (
            <OrderAccordion
              key={o.id}
              order={o}
              expanded={expanded === o.id}
              onToggle={() => setExpanded(expanded === o.id ? null : o.id)}
              onChanged={refetch}
            />
          ))}
        </div>
      )}
    </div>
  );
}
