import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { JobCustomerSelect } from './JobCustomerSelect';
import { Reply, stubFetch } from '../test/fetchStub';

const cust = (id: number, name: string, company: string | null = null) => ({
  id, name, email: null, enabled: true, created_at: '', phone: '555', company, notes: null, has_password: false,
  project_count: 0, active_project_count: 0, outstanding: 0, last_project_at: null,
});

afterEach(() => { vi.unstubAllGlobals(); });

describe('JobCustomerSelect (BIZ-423)', () => {
  it('lists customers by name, company when unnamed, and reports the pick', async () => {
    stubFetch({ 'GET /api/v1/customers': [cust(1, 'Ann'), cust(2, '', 'Vela Robotics')] });
    const onChange = vi.fn();
    render(<JobCustomerSelect value={null} onChange={onChange} />);
    const select = await screen.findByRole('combobox', { name: 'Customer' });
    expect(screen.getByRole('option', { name: 'Vela Robotics' })).toBeTruthy();
    await userEvent.selectOptions(select, '2');
    expect(onChange).toHaveBeenLastCalledWith(2);
  });

  it('renders nothing, and does not crash the form around it, when the list comes back as something other than a list', async () => {
    const api = stubFetch({ 'GET /api/v1/customers': {} });
    vi.spyOn(console, 'error').mockImplementation(() => {});      // a crash would log; the assertion below is what counts
    render(<div><p>rest of the form</p><JobCustomerSelect value={null} onChange={() => {}} /></div>);
    await vi.waitFor(() => expect(api.calls).toHaveLength(1));
    await new Promise(r => setTimeout(r, 0));
    expect(screen.getByText('rest of the form')).toBeTruthy();     // a render crash unmounts the whole tree
    expect(screen.queryByRole('combobox')).toBeNull();
  });

  it('renders nothing when customers can’t be listed', async () => {
    stubFetch({ 'GET /api/v1/customers': new Reply(403, { detail: 'forbidden' }) });
    const { container } = render(<JobCustomerSelect value={null} onChange={() => {}} />);
    await new Promise(r => setTimeout(r, 0));
    expect(container.innerHTML).toBe('');
  });
});
