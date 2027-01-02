import { useEffect } from 'react';
import { useResource, type LoadStatus } from './resource';
import { api, coalesced, makeRequest, openLiveSocket, statusAndText } from './client';
import { parseWsMessage } from './wsMessages';
import type { Refine, Schemas } from './schemaTypes';
import type { OrderId } from './ids';

export type OrderType = Schemas['OrderOut']['order_type'];
export type PaymentStatus = Schemas['OrderOut']['payment_status'];

// An order's parts are free-form JSON in the OpenAPI schema.
export interface ApiOrderPart {
  id: string;
  name: string;
  qty: number;
  material: string;
  est_minutes: number;
  filament_manufacturer?: string | null;
  filament_type?: string | null;
  filament_subtype?: string | null;
  filament_color: string | null;
}

export type OrderJobSummary = Schemas['OrderJobOut'];

// `progress` is 0..1. `jobs` is only on the single-order routes, so it is split off into `ApiOrderDetail`.
export type ApiOrder = Refine<Omit<Schemas['OrderOut'], 'jobs'>, {
  order_type: OrderType;
  parts: ApiOrderPart[];
}>;

export type ApiOrderDetail = ApiOrder & { jobs: OrderJobSummary[] };

export interface OrderPartInput {
  id?: string;
  name: string;
  qty: number;
  material: string;
  est_minutes: number;
  filament_manufacturer?: string | null;
  filament_type?: string | null;
  filament_subtype?: string | null;
  filament_color?: string | null;
}

export interface OrderCreateInput {
  order_type: OrderType;
  customer: string;
  title: string;
  due_date: string | null;
  notes: string | null;
  parts: OrderPartInput[];
  amount_paid?: number | null;
  payment_status?: PaymentStatus;
}

export type OrderPatchInput = Partial<OrderCreateInput & { on_hold: boolean }>;

const request = makeRequest(statusAndText);

export async function getOrders(): Promise<ApiOrder[]> {
  return request(api.GET('/api/v1/orders'));
}

export async function getOrder(id: OrderId): Promise<ApiOrderDetail> {
  return request(api.GET('/api/v1/orders/{order_id}', { params: { path: { order_id: id } } }));
}

export async function createOrder(body: OrderCreateInput): Promise<ApiOrderDetail> {
  return request(api.POST('/api/v1/orders', { body }));
}

export async function updateOrder(id: OrderId, patch: OrderPatchInput): Promise<ApiOrderDetail> {
  return request(api.PATCH('/api/v1/orders/{order_id}', { params: { path: { order_id: id } }, body: patch }));
}

export async function deleteOrder(id: OrderId): Promise<void> {
  await request(api.DELETE('/api/v1/orders/{order_id}', { params: { path: { order_id: id } } }));
}

/** Orders list that refetches when jobs change (so derived progress stays live). */
export function useOrders(): { orders: ApiOrder[]; refetch: () => void; status: LoadStatus; error: string | null } {
  const { data: orders, refetch, status, error } = useResource<ApiOrder[]>(getOrders, []);

  useEffect(() => {
    // Order progress is derived server-side, so refetch rather than patch locally; a burst of frames is one refetch.
    const soon = coalesced(refetch, 500);
    const close = openLiveSocket((e) => {
      try {
        const msg = parseWsMessage(e);
        if (msg && (msg.type === 'job_update' || msg.type === 'queue_update')) soon.call();
      } catch { /* ignore malformed frames */ }
    }, refetch);
    return () => { soon.cancel(); close(); };
  }, [refetch]);   // and once more after a reconnect, for whatever changed while the socket was down

  return { orders, refetch, status, error };
}
