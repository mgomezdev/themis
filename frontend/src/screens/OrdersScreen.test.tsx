import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { OrdersScreen } from './OrdersScreen';
import { jsonResponse } from '../test/fetchStub';

const mockFetch = vi.fn();
vi.stubGlobal('fetch', mockFetch);
class FakeWS { onmessage: ((e: MessageEvent) => void) | null = null; close() {} }
vi.stubGlobal('WebSocket', FakeWS);

const ORDER = {
  id: 1, order_type: 'customer', customer: 'Vela Robotics', title: 'Brackets',
  due_date: '2026-06-01', notes: '', on_hold: false,
  parts: [{ id: 'p1', name: 'Arm L', qty: 8, material: 'PA-CF', est_minutes: 78 }],
  status: 'in_progress', progress: 0.5, job_count: 2, created_at: '', updated_at: '',
};

function mockOk(body: unknown) {
  mockFetch.mockImplementation(() => Promise.resolve(jsonResponse(body)));
}

const wrapper = ({ children }: { children: React.ReactNode }) => <MemoryRouter>{children}</MemoryRouter>;
beforeEach(() => vi.clearAllMocks());

describe('OrdersScreen', () => {
  it('says customer sales now live on projects, linking there', async () => {
    mockOk([]);
    render(<OrdersScreen />, { wrapper });
    const banner = await screen.findByTestId('orders-banner');
    expect(banner.textContent).toMatch(/converted to projects/);
    expect(banner.querySelector('a')?.getAttribute('href')).toBe('/projects');
  });

  it('renders orders from the api', async () => {
    mockOk([ORDER]);
    render(<OrdersScreen />, { wrapper });
    await waitFor(() => expect(screen.getByText('Vela Robotics')).toBeTruthy());
  });

  it('shows empty state with no orders', async () => {
    mockOk([]);
    render(<OrdersScreen />, { wrapper });
    await waitFor(() => expect(screen.getByText(/no orders/i)).toBeTruthy());
  });

  it('deletes an order only after the inline confirm', async () => {
    mockOk([ORDER]);
    render(<OrdersScreen />, { wrapper });
    fireEvent.click(await screen.findByRole('button', { name: 'order-1' }));
    const deletes = () => mockFetch.mock.calls.filter(([input, init]) => {
      const method = input instanceof Request ? input.method : (init as RequestInit | undefined)?.method;
      const url = input instanceof Request ? input.url : String(input);
      return method === 'DELETE' && /\/orders\/1$/.test(url);
    });
    fireEvent.click(await screen.findByRole('button', { name: /Delete/ }));
    const group = screen.getByRole('group', { name: /Delete order for Vela Robotics\?/ });
    expect(deletes()).toHaveLength(0);
    fireEvent.click(within(group).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(deletes()).toHaveLength(1));
  });
});
