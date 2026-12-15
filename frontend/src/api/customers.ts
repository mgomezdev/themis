import { api, detailOrStatus, makeRequest, uploadForm } from './client';
import type { Refine, Schemas } from './schemaTypes';
import type { CustomerId, ProjectId } from './ids';

const request = makeRequest(detailOrStatus);

// ---- Staff: customer accounts ----

export type Customer = Schemas['CustomerOut'];   // `has_password` false: the account exists but can't sign in to the portal yet

/** `GET /customers` row: the customer plus light project/balance rollups. */
export type CustomerListItem = Schemas['CustomerListItemOut'];

/** Same buckets as the Projects screen filter: no jobs yet / in progress / all jobs done. */
export type CustomerProjectStatus = Schemas['CustomerProjectOut']['status'];

export type CustomerProject = Schemas['CustomerProjectOut'];

export type FinancialWindow = '30d' | '60d' | '90d' | 'all';

export type ExpenseBreakdown = Schemas['ExpenseBreakdownOut'];

/** One window of a customer's financials: `revenue` = amount paid, `expenses` = job filament cost, `billed` = quoted price,
 *  `outstanding` = price - paid (unpaid/partial projects only). */
export type FinancialSummary = Schemas['FinancialWindowOut'];

// `windows` is keyed by the four `FinancialWindow`s; `unpriced_unpaid` counts unpaid projects with no price set (balance unknown).
export type CustomerDetail = Refine<Schemas['CustomerDetailOut'], {
  financials: { windows: Record<FinancialWindow, FinancialSummary>; unpriced_unpaid: number };
}>;

/** One of the customer's jobs, current or past (customer page). */
export type CustomerJob = Schemas['CustomerJobOut'];

export interface CustomerFields {
  name: string;
  email: string;
  phone: string;
  company: string;
  notes: string;
}

/** What to call a customer: the name, else the company (one of the two is required, BIZ-423). */
export function customerName(c: Pick<Customer, 'name' | 'company'>): string {
  return c.name.trim() || (c.company ?? '').trim() || 'Unnamed customer';
}

/** Why these details can't be saved, or null: a customer needs an email or a phone, and a name or a company (BIZ-423). */
export function contactProblem(f: Partial<Pick<CustomerFields, 'name' | 'email' | 'phone' | 'company'>>): string | null {
  if (!(f.email ?? '').trim() && !(f.phone ?? '').trim()) return 'Add an email or a phone number';
  if (!(f.name ?? '').trim() && !(f.company ?? '').trim()) return 'Add a name or a company';
  return null;
}

export const listCustomers = () => request<CustomerListItem[]>(api.GET('/api/v1/customers'));
export const getCustomer = (id: CustomerId) => request<CustomerDetail>(api.GET('/api/v1/customers/{customer_id}', { params: { path: { customer_id: id } } }));
export const createCustomer = (body: Partial<CustomerFields> & { password?: string }) =>
  request<Customer>(api.POST('/api/v1/customers', { body }));
export const updateCustomer = (id: CustomerId, body: Partial<CustomerFields & { password: string; enabled: boolean }>) =>
  request<Customer>(api.PATCH('/api/v1/customers/{customer_id}', { params: { path: { customer_id: id } }, body }));
export const deleteCustomer = (id: CustomerId) =>
  request<Schemas['CustomerDeletedOut']>(api.DELETE('/api/v1/customers/{customer_id}', { params: { path: { customer_id: id } } }));

/** A project with a typed customer name but no linked account (`GET /customers/unlinked-projects`); `suggested_customer_id` is set when the name matches exactly one account. */
export type UnlinkedProject = Schemas['UnlinkedProjectOut'];

export const getUnlinkedProjects = () => request<UnlinkedProject[]>(api.GET('/api/v1/customers/unlinked-projects'));
export const linkProjects = (links: { project_id: ProjectId; customer_id: CustomerId }[]) =>
  request<Schemas['LinkedOut']>(api.POST('/api/v1/customers/link-projects', { body: { links } }));

/** Portal state shown on staff screens. */
export function portalStatus(c: Pick<Customer, 'enabled' | 'has_password' | 'email'>): { label: string; tone: 'ok' | '' } {
  if (!c.email) return { label: 'No email: can’t sign in', tone: '' };
  if (!c.enabled) return { label: 'Portal disabled', tone: '' };
  if (!c.has_password) return { label: 'No sign-in yet', tone: '' };
  return { label: 'Portal enabled', tone: 'ok' };
}

// ---- Staff: project stage ----

export type ProjectStage = Schemas['ProjectOut']['stage'];
export const NEXT_STAGE: Record<ProjectStage, ProjectStage | null> = { draft: 'planning', planning: 'queued', queued: null };

export const promoteProject = (projectId: ProjectId, stage: ProjectStage) =>
  request<Schemas['ProjectOut']>(api.POST('/api/v1/projects/{project_id}/promote', { params: { path: { project_id: projectId } }, body: { stage } }));

// ---- Customer portal ----

export type PortalJob = Schemas['PortalJobOut'];

export type PortalPayment = Schemas['PortalPaymentOut'];   // `received_on` is YYYY-MM-DD

/** Present only once staff have made the price visible; null = show nothing money-related. */
export type PortalQuote = Schemas['PortalQuoteOut'];

export type PortalProject = Schemas['PortalProjectOut'];

export const listMyProjects = () => request<PortalProject[]>(api.GET('/api/v1/customer/projects'));
export const createDraft = (body: { name: string; notes?: string }) =>
  request<PortalProject>(api.POST('/api/v1/customer/projects', { body }));
export const updateDraft = (id: ProjectId, body: { name?: string; notes?: string }) =>
  request<PortalProject>(api.PATCH('/api/v1/customer/projects/{project_id}', { params: { path: { project_id: id } }, body }));
export const acceptQuote = (id: ProjectId) =>
  request<PortalProject>(api.POST('/api/v1/customer/projects/{project_id}/quote/accept', { params: { path: { project_id: id } } }));
export function uploadToDraft(id: number, file: File) {
  const fd = new FormData();
  fd.append('file', file);
  return uploadForm<PortalProject>(`/api/v1/customer/projects/${id}/files`, fd, detailOrStatus);
}
