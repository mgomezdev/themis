import { api, makeRequest, validationDetailOrStatus } from './client';
import type { Refine, RequestSchemas, Schemas } from './schemaTypes';

export const PAYMENT_METHODS = [
  { value: 'cash', label: 'Cash' },
  { value: 'card', label: 'Card' },
  { value: 'bank_transfer', label: 'Bank transfer' },
  { value: 'check', label: 'Check' },
  { value: 'other', label: 'Other' },
] as const;
export type PaymentMethod = typeof PAYMENT_METHODS[number]['value'];

export const methodLabel = (m: string): string => PAYMENT_METHODS.find(p => p.value === m)?.label ?? m;

// `method` is a string the client narrows; `received_on` is YYYY-MM-DD, the day the money arrived.
export type ProjectPayment = Refine<Omit<Schemas['PaymentOut'], 'project_name'>, { method: PaymentMethod }>;

/** A payment in a customer's cross-project history (`GET /customers/{id}/payments`). */
export type CustomerPayment = Refine<Schemas['PaymentOut'], { method: PaymentMethod; project_name: string }>;

export type NewPayment = RequestSchemas['PaymentCreate'];

// FastAPI validation errors are a list of {msg}; everything else is a string.
const request = makeRequest(validationDetailOrStatus);

export const listPayments = (projectId: number) =>
  request<ProjectPayment[]>(api.GET('/api/v1/projects/{project_id}/payments', { params: { path: { project_id: projectId } } }));

export const addPayment = (projectId: number, body: NewPayment) =>
  request<ProjectPayment>(api.POST('/api/v1/projects/{project_id}/payments', { params: { path: { project_id: projectId } }, body }));

export const deletePayment = (projectId: number, paymentId: number) =>
  request<Schemas['DeletedOut']>(api.DELETE('/api/v1/projects/{project_id}/payments/{payment_id}', { params: { path: { project_id: projectId, payment_id: paymentId } } }));

export const getCustomerPayments = (customerId: number) =>
  request<CustomerPayment[]>(api.GET('/api/v1/customers/{customer_id}/payments', { params: { path: { customer_id: customerId } } }));
