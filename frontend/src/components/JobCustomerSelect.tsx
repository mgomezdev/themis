import { useEffect, useState } from 'react';
import { listCustomers, customerName, type Customer } from '../api/customers';
import { asCustomerId, type CustomerId } from '../api/ids';

/**
 * The customer a job is for when it has no project (BIZ-423). Optional. Renders nothing when the
 * key can't list customers, or when there are none yet.
 */
export function JobCustomerSelect({ value, onChange }: { value: CustomerId | null; onChange: (v: CustomerId | null) => void }) {
  const [customers, setCustomers] = useState<Customer[] | null>(null);

  useEffect(() => {
    let alive = true;
    listCustomers()
      .then(c => { if (alive) setCustomers(Array.isArray(c) ? c : []); })   // a proxy or old server answering oddly must not take New Job down
      .catch(() => { if (alive) setCustomers([]); });
    return () => { alive = false; };
  }, []);

  if (!customers || customers.length === 0) return null;
  return (
    <label className="col gap-1">
      <span className="label">Customer (no project)</span>
      <select className="input" aria-label="Customer" value={value ?? ''}
              onChange={e => onChange(e.target.value ? asCustomerId(Number(e.target.value)) : null)}>
        <option value="">No customer</option>
        {customers.map(c => <option key={c.id} value={c.id}>{customerName(c)}</option>)}
      </select>
    </label>
  );
}
