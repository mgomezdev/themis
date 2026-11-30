import { apiFetch } from './client';
import type { Refine, Schemas } from './schemaTypes';

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await apiFetch(url, init);
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({}));
    throw new Error(typeof body?.detail === 'string' ? body.detail : `${resp.status}`);
  }
  return resp.json();
}

const json = (method: string, body: unknown): RequestInit => ({
  method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
});

// ---- Staff: customer accounts ----

export type Customer = Schemas['CustomerOut'];   // `has_password` false: the account exists but can't sign in to the portal yet

/** `GET /customers` row: the customer plus light project/balance rollups. */
export type CustomerListItem = Schemas['CustomerListItemOut'];

/** Same buckets as the Projects screen filter: no jobs yet / in progress / all jobs done. */
export type CustomerProjectStatus = 'pending' | 'active' | 'completed';

// `stage`, `status` and `payment_status` are strings the client narrows.
export type CustomerProject = Refine<Schemas['CustomerProjectOut'], {
  stage: ProjectStage;
  status: CustomerProjectStatus;
  payment_status: 'unpaid' | 'partial' | 'paid';
}>;

export type FinancialWindow = '30d' | '60d' | '90d' | 'all';

export type ExpenseBreakdown = Schemas['ExpenseBreakdownOut'];

/** One window of a customer's financials: `revenue` = amount paid, `expenses` = job filament cost, `billed` = quoted price,
 *  `outstanding` = price - paid (unpaid/partial projects only). */
export type FinancialSummary = Schemas['FinancialWindowOut'];

// `windows` is keyed by the four `FinancialWindow`s; `unpriced_unpaid` counts unpaid projects with no price set (balance unknown).
export type CustomerDetail = Refine<Schemas['CustomerDetailOut'], {
  projects: CustomerProject[];
  financials: { windows: Record<FinancialWindow, FinancialSummary>; unpriced_unpaid: number };
}>;

export interface CustomerFields {
  name: string;
  email: string;
  phone: string;
  company: string;
  notes: string;
}

export const listCustomers = () => request<CustomerListItem[]>('/api/v1/customers');
export const getCustomer = (id: number) => request<CustomerDetail>(`/api/v1/customers/${id}`);
export const createCustomer = (body: Partial<CustomerFields> & { name: string; email: string; password?: string }) =>
  request<Customer>('/api/v1/customers', json('POST', body));
export const updateCustomer = (id: number, body: Partial<CustomerFields & { password: string; enabled: boolean }>) =>
  request<Customer>(`/api/v1/customers/${id}`, json('PATCH', body));
export const deleteCustomer = (id: number) =>
  request<Schemas['CustomerDeletedOut']>(`/api/v1/customers/${id}`, { method: 'DELETE' });

/** A project with a typed customer name but no linked account (`GET /customers/unlinked-projects`); `suggested_customer_id` is set when the name matches exactly one account. */
export type UnlinkedProject = Schemas['UnlinkedProjectOut'];

export const getUnlinkedProjects = () => request<UnlinkedProject[]>('/api/v1/customers/unlinked-projects');
export const linkProjects = (links: { project_id: number; customer_id: number }[]) =>
  request<Schemas['LinkedOut']>('/api/v1/customers/link-projects', json('POST', { links }));

/** Portal state shown on staff screens. */
export function portalStatus(c: Pick<Customer, 'enabled' | 'has_password'>): { label: string; tone: 'ok' | '' } {
  if (!c.enabled) return { label: 'Portal disabled', tone: '' };
  if (!c.has_password) return { label: 'No sign-in yet', tone: '' };
  return { label: 'Portal enabled', tone: 'ok' };
}

// ---- Staff: project stage ----

export type ProjectStage = 'draft' | 'planning' | 'queued';
export const NEXT_STAGE: Record<ProjectStage, ProjectStage | null> = { draft: 'planning', planning: 'queued', queued: null };

export const promoteProject = (projectId: number, stage: ProjectStage) =>
  request<Schemas['ProjectOut']>(`/api/v1/projects/${projectId}/promote`, json('POST', { stage }));

// ---- Customer portal ----

export type PortalJob = Schemas['PortalJobOut'];

export type PortalPayment = Schemas['PortalPaymentOut'];   // `received_on` is YYYY-MM-DD

/** Present only once staff have made the price visible; null = show nothing money-related. */
export type PortalQuote = Schemas['PortalQuoteOut'];

export type PortalProject = Refine<Schemas['PortalProjectOut'], { stage: ProjectStage }>;

export const listMyProjects = () => request<PortalProject[]>('/api/v1/customer/projects');
export const createDraft = (body: { name: string; notes?: string }) =>
  request<PortalProject>('/api/v1/customer/projects', json('POST', body));
export const updateDraft = (id: number, body: { name?: string; notes?: string }) =>
  request<PortalProject>(`/api/v1/customer/projects/${id}`, json('PATCH', body));
export const acceptQuote = (id: number) =>
  request<PortalProject>(`/api/v1/customer/projects/${id}/quote/accept`, { method: 'POST' });
export function uploadToDraft(id: number, file: File) {
  const fd = new FormData();
  fd.append('file', file);
  return request<PortalProject>(`/api/v1/customer/projects/${id}/files`, { method: 'POST', body: fd });
}
