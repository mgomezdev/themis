import { describe, it, expect, vi, beforeEach, type Mock } from 'vitest';
import { jsonBodyOf } from '../test/requestBody';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { CustomerDetailScreen } from './CustomerDetailScreen';

// Shape mirrors backend/app/api/routes/customers.py get_customer().
const win = (o: Partial<Record<string, number>>) => ({
  project_count: 0, revenue: 0, expenses: 0, profit: 0, billed: 0, outstanding: 0, ...o,
});
const project = (o: object) => ({
  stage: 'queued', on_hold: false, due_date: null, created_at: '2026-09-01T00:00:00Z',
  updated_at: '2026-09-01T00:00:00Z', jobs_total: 0, jobs_complete: 0, status: 'pending',
  items_total: 0, items_complete: 0, items_failed: 0, items_held: 0, items_percent: null,
  price: null, amount_paid: null, payment_status: 'unpaid', filament_cost_total: null, outstanding: 0, ...o,
});
const CUSTOMER = {
  id: 7, name: 'Acme Corp', email: 'ops@acme.test', enabled: true, created_at: '2026-01-01T00:00:00',
  phone: '555-1234', company: 'Acme Inc', notes: null, has_password: false,
  projects: [
    project({ id: 1, name: 'Brackets', status: 'active', jobs_total: 2, jobs_complete: 1,
              items_total: 4, items_complete: 1, items_failed: 1, items_held: 0, items_percent: 25,
              price: 50, amount_paid: 20, payment_status: 'partial', outstanding: 30 }),
    project({ id: 2, name: 'Old Order', status: 'completed', jobs_total: 1, jobs_complete: 1,
              price: 100, amount_paid: 100, payment_status: 'paid' }),
  ],
  financials: {
    windows: {
      '30d': win({ project_count: 1, revenue: 20, expenses: 3, profit: 17, billed: 50, outstanding: 30 }),
      '60d': win({ project_count: 1, revenue: 20, expenses: 3, profit: 17, billed: 50, outstanding: 30 }),
      '90d': win({ project_count: 2, revenue: 120, expenses: 15.5, profit: 104.5, billed: 150, outstanding: 30 }),
      all:   win({ project_count: 2, revenue: 120, expenses: 15.5, profit: 104.5, billed: 150, outstanding: 30 }),
    },
    unpriced_unpaid: 1,
  },
  jobs: [
    { id: 31, status: 'printing', file_name: 'bracket.3mf', plate_number: 1, project_id: 1, project_name: 'Brackets',
      printer_name: 'Printer A', created_at: '2026-09-02T00:00:00', completed_at: null, outcome: null },
    { id: 30, status: 'complete', file_name: 'loose.gcode', plate_number: 1, project_id: null, project_name: null,
      printer_name: 'Printer B', created_at: '2026-08-01T00:00:00', completed_at: '2026-08-01T05:00:00', outcome: 'success' },
  ],
};

const PAYMENTS = [
  { id: 3, project_id: 1, project_name: 'Brackets', amount: 20, received_on: '2026-09-20', method: 'card', note: 'deposit', created_at: '' },
  { id: 2, project_id: 2, project_name: 'Old Order', amount: 100, received_on: '2026-03-02', method: 'bank_transfer', note: null, created_at: '' },
];

function renderScreen() {
  return render(
    <MemoryRouter initialEntries={['/customers/7']}>
      <Routes>
        <Route path="/customers/:id" element={<CustomerDetailScreen />} />
        <Route path="/projects/:id" element={<div>project page</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

let fetchMock: Mock<(url: string, init?: RequestInit) => Promise<Response>>;
beforeEach(() => {
  vi.restoreAllMocks();
  fetchMock = vi.fn((url: string, init?: RequestInit) => {
    if (init?.method === 'DELETE') return Promise.resolve(new Response('{"deleted":7,"projects_unlinked":2}', { status: 200 }));
    if (init?.method === 'PATCH') return Promise.resolve(new Response(JSON.stringify({ ...CUSTOMER, ...JSON.parse(init.body as string) }), { status: 200 }));
    if (url.endsWith('/api/v1/customers/7')) return Promise.resolve(new Response(JSON.stringify(CUSTOMER), { status: 200 }));
    if (url.endsWith('/api/v1/customers/7/payments')) return Promise.resolve(new Response(JSON.stringify(PAYMENTS), { status: 200 }));
    return Promise.resolve(new Response('{}', { status: 404 }));
  });
  vi.stubGlobal('fetch', fetchMock);
});

describe('CustomerDetailScreen', () => {
  it('treats a malformed payments response as no payments instead of crashing the page', async () => {
    fetchMock.mockImplementation((url: string) =>
      Promise.resolve(url.endsWith('/api/v1/customers/7') ? new Response(JSON.stringify(CUSTOMER), { status: 200 })
        : new Response('{}', { status: 200 })));
    renderScreen();

    expect(await within(await screen.findByTestId('payment-history')).findByText('No payments recorded yet.')).toBeTruthy();
    expect(screen.getByText('Financial summary')).toBeTruthy();
  });

  it('breaks expenses into filament, machine, labour and parts for every period', async () => {
    const withBreakdown = {
      ...CUSTOMER,
      financials: { ...CUSTOMER.financials, windows: Object.fromEntries(Object.entries(CUSTOMER.financials.windows).map(([k, w]) => [
        k, { ...w, expense_breakdown: k === 'all' ? { filament: 15.5, machine: 40, labour: 22.5, parts: 5 } : { filament: 3, machine: 0, labour: 0, parts: 0 } },
      ])) },
    };
    fetchMock.mockImplementation((url: string) =>
      Promise.resolve(url.endsWith('/api/v1/customers/7') ? new Response(JSON.stringify(withBreakdown), { status: 200 })
        : new Response('[]', { status: 200 })));
    renderScreen();

    const table = within(await screen.findByTestId('financial-table'));
    const row = (key: string) => within(table.getByTestId(`expense-${key}`)).getAllByRole('cell').map(c => c.textContent);
    expect(row('filament')).toEqual(['Filament', '$3.00', '$3.00', '$3.00', '$15.50']);   // 30d, 60d, 90d, all time
    expect(row('machine')).toEqual(['Machine time', '$0.00', '$0.00', '$0.00', '$40.00']);
    expect(row('labour')).toEqual(['Labour', '$0.00', '$0.00', '$0.00', '$22.50']);
    expect(row('parts')).toEqual(['Parts', '$0.00', '$0.00', '$0.00', '$5.00']);
  });

  it('shows zeros for the breakdown against a server that does not report one', async () => {
    renderScreen();
    const table = within(await screen.findByTestId('financial-table'));
    expect(within(table.getByTestId('expense-machine')).getAllByRole('cell').map(c => c.textContent)).toEqual(
      ['Machine time', '$0.00', '$0.00', '$0.00', '$0.00']);
  });

  it('lists the payment history across projects, newest first, linking each to its project', async () => {
    renderScreen();

    const card = within(await screen.findByTestId('payment-history'));
    await card.findByText('Brackets');
    const rows = card.getAllByRole('row').slice(1).map(r => within(r));
    expect(rows).toHaveLength(2);
    expect(rows[0]!.getByText('Brackets')).toBeTruthy();       // the API order (newest first) is kept
    expect(rows[0]!.getByText('Card')).toBeTruthy();
    expect(rows[0]!.getByText('deposit')).toBeTruthy();
    expect(rows[0]!.getByText('$20.00')).toBeTruthy();
    expect(rows[1]!.getByText('Bank transfer')).toBeTruthy();
    expect(rows[1]!.getByText('$100.00')).toBeTruthy();
    expect(card.getByRole('link', { name: 'Old Order' }).getAttribute('href')).toBe('/projects/2');
  });

  it('shows the financial summary for every period', async () => {
    renderScreen();
    const table = await screen.findByTestId('financial-table');
    const headers = within(table).getAllByRole('columnheader').map(h => h.textContent);
    expect(headers).toEqual(['', '30 days', '60 days', '90 days', 'All time']);
    const revenueRow = within(table).getByText('Revenue').closest('tr')!;
    expect(within(revenueRow).getAllByRole('cell').slice(1).map(c => c.textContent))
      .toEqual(['$20.00', '$20.00', '$120.00', '$120.00']);
    expect(screen.getByText(/1 unpaid project has no price set/)).toBeTruthy();
  });

  it('splits projects into current and past', async () => {
    renderScreen();
    await screen.findAllByText('Brackets', { selector: 'td a' });
    // The payment history below also names projects, so look in the projects table only.
    const projects = () => within(screen.getAllByRole('table').find(t => t.textContent?.includes('Progress')) as HTMLElement);
    expect(projects().queryByText('Old Order')).toBeNull();
    const projectsCard = screen.getAllByRole('table').find(t => t.textContent?.includes('Progress'))!.closest('.card') as HTMLElement;
    await userEvent.click(within(projectsCard).getByRole('button', { name: /past/i }));
    expect(projects().getByText('Old Order')).toBeTruthy();
    expect(projects().queryByText('Brackets')).toBeNull();
    await userEvent.click(projects().getByText('Old Order'));
    expect(await screen.findByText('project page')).toBeTruthy();
  });

  it('shows item progress per project, failures included (BIZ-423)', async () => {
    renderScreen();
    await screen.findAllByText('Brackets', { selector: 'td a' });
    expect(screen.getByText('1 of 4 items done')).toBeTruthy();
    expect(screen.getByText('1 failed')).toBeTruthy();
  });

  it('lists the customer’s jobs, current then past, each linking to its job (BIZ-423)', async () => {
    render(
      <MemoryRouter initialEntries={['/customers/7']}>
        <Routes>
          <Route path="/customers/:id" element={<CustomerDetailScreen />} />
          <Route path="/jobs/:id" element={<div>job page</div>} />
        </Routes>
      </MemoryRouter>,
    );
    const jobs = within(await screen.findByTestId('customer-jobs'));
    expect(jobs.getByText('bracket.3mf')).toBeTruthy();
    expect(jobs.queryByText('loose.gcode')).toBeNull();          // finished jobs sit under Past
    await userEvent.click(jobs.getByRole('button', { name: /past/i }));
    expect(jobs.getByText('loose.gcode')).toBeTruthy();         // a job with no project still belongs to the customer
    await userEvent.click(jobs.getByText('loose.gcode'));
    expect(await screen.findByText('job page')).toBeTruthy();
  });

  it('flags a customer who has no password yet', async () => {
    renderScreen();
    expect(await screen.findByText('No sign-in yet')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Set password' })).toBeTruthy();
  });

  it('deletes after confirmation and returns to the list', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(
      <MemoryRouter initialEntries={['/customers/7']}>
        <Routes>
          <Route path="/customers/:id" element={<CustomerDetailScreen />} />
          <Route path="/customers" element={<div>customer list</div>} />
        </Routes>
      </MemoryRouter>,
    );
    await userEvent.click(await screen.findByRole('button', { name: /delete/i }));
    expect(confirmSpy).toHaveBeenCalledWith(expect.stringContaining('2 projects are kept but unlinked'));
    expect(await screen.findByText('customer list')).toBeTruthy();
    expect(fetchMock.mock.calls.some(([u, i]) => u === '/api/v1/customers/7' && i?.method === 'DELETE')).toBe(true);
  });

  it('saves edited details with PATCH', async () => {
    renderScreen();
    const phone = await screen.findByDisplayValue('555-1234');
    const save = screen.getByRole<HTMLButtonElement>('button', { name: /save changes/i });
    expect(save.disabled).toBe(true);
    // Focus the mounted field before editing, allowing its initial saved-details
    // effect to settle just as it does before a real user types.
    await userEvent.click(phone);
    // This test holds the PATCH contract; browser specs cover keyboard editing.
    // Set the final edit atomically so clear/type scheduling cannot concatenate
    // the old phone value under a loaded CI worker.
    fireEvent.change(phone, { target: { value: '555-9999' } });
    expect(phone).toHaveValue('555-9999');
    await userEvent.click(save);
    await waitFor(() => expect(fetchMock.mock.calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    const [url, init] = fetchMock.mock.calls.find(([, i]) => i?.method === 'PATCH')!;
    expect(url).toBe('/api/v1/customers/7');
    expect(jsonBodyOf(init)).toEqual({
      name: 'Acme Corp', email: 'ops@acme.test', phone: '555-9999', company: 'Acme Inc', notes: '',
    });
  });
});

describe('CustomerDetailScreen portal password', () => {
  const patches = () => fetchMock.mock.calls.filter(([, i]) => i?.method === 'PATCH').map(([, i]) => jsonBodyOf(i));

  it('is typed into a hidden box, never window.prompt, and Enter saves it alone', async () => {
    const prompt = vi.spyOn(window, 'prompt');
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'Set password' }));
    const box = screen.getByLabelText(/^Portal password for/);
    expect(box).toHaveAttribute('type', 'password');
    await userEvent.type(box, 'hunter22{Enter}');

    await waitFor(() => expect(patches()).toEqual([{ password: 'hunter22' }]));
    await waitFor(() => expect(screen.queryByLabelText(/^Portal password for/)).toBeNull());
    expect(prompt).not.toHaveBeenCalled();
  });

  it('keeps the box open with what was typed when the save fails', async () => {
    renderScreen();
    await userEvent.click(await screen.findByRole('button', { name: 'Set password' }));
    fetchMock.mockImplementation(() => Promise.resolve(new Response('{"detail":"Too short"}', { status: 422 })));
    await userEvent.type(screen.getByLabelText(/^Portal password for/), 'x');
    await userEvent.click(screen.getByRole('button', { name: 'Save password' }));
    await waitFor(() => expect(screen.getByText(/Too short|422/)).toBeTruthy());
    expect(screen.getByLabelText(/^Portal password for/)).toHaveValue('x');
  });
});

describe('CustomerDetailScreen reloads', () => {
  it('ignores a slow old answer that arrives after a newer one', async () => {
    renderScreen();
    await screen.findByRole('button', { name: 'Disable' });
    const answers: ((c: object) => void)[] = [];
    const usual = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation((url, init) => (!init?.method || init.method === 'GET') && url.endsWith('/customers/7')
      ? new Promise<Response>(r => answers.push(c => r(new Response(JSON.stringify({ ...CUSTOMER, ...c }), { status: 200 }))))
      : usual(url, init));
    await userEvent.click(screen.getByRole('button', { name: 'Disable' }));          // each save reloads the customer
    await waitFor(() => expect(answers).toHaveLength(1));
    await userEvent.click(screen.getByRole('button', { name: 'Disable' }));
    await waitFor(() => expect(answers).toHaveLength(2));
    await act(() => { answers[1]!({ enabled: false }); return Promise.resolve(); });
    expect(await screen.findByRole('button', { name: 'Enable' })).toBeTruthy();
    await act(() => { answers[0]!({ enabled: true }); return Promise.resolve(); });
    expect(screen.getByRole('button', { name: 'Enable' })).toBeTruthy();
  });
});
