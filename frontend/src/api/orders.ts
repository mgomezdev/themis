import { useState, useEffect, useCallback } from 'react';
import type { StatusKey } from '../data/types';
import { api, makeRequest, openLiveSocket, statusAndText } from './client';
import type { Refine, Schemas } from './schemaTypes';

export type OrderType = 'customer' | 'internal';
export type PaymentStatus = 'unpaid' | 'partial' | 'paid';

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
  payment_status: PaymentStatus;
  status: StatusKey;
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

export async function getOrder(id: number): Promise<ApiOrderDetail> {
  return request(api.GET('/api/v1/orders/{order_id}', { params: { path: { order_id: id } } }));
}

export async function createOrder(body: OrderCreateInput): Promise<ApiOrderDetail> {
  return request(api.POST('/api/v1/orders', { body }));
}

export async function updateOrder(id: number, patch: OrderPatchInput): Promise<ApiOrderDetail> {
  return request(api.PATCH('/api/v1/orders/{order_id}', { params: { path: { order_id: id } }, body: patch }));
}

export async function deleteOrder(id: number): Promise<void> {
  await request(api.DELETE('/api/v1/orders/{order_id}', { params: { path: { order_id: id } } }));
}

/** Orders list that refetches when jobs change (so derived progress stays live). */
export function useOrders(): { orders: ApiOrder[]; refetch: () => void } {
  const [orders, setOrders] = useState<ApiOrder[]>([]);
  const [tick, setTick] = useState(0);
  const refetch = useCallback(() => setTick(t => t + 1), []);

  useEffect(() => {
    let alive = true;
    getOrders().then(d => { if (alive) setOrders(d); }).catch(console.error);
    return () => { alive = false; };
  }, [tick]);

  useEffect(() => {
    let alive = true;
    const reload = () => { getOrders().then(d => { if (alive) setOrders(d); }).catch(() => {}); };
    const close = openLiveSocket((e) => {
      try {
        const msg = JSON.parse(e.data) as { type: string };
        // Order progress is derived server-side, so refetch rather than patch locally.
        if (msg.type === 'job_update' || msg.type === 'queue_update') reload();
      } catch { /* ignore malformed frames */ }
    }, reload);   // and once more after a reconnect, for whatever changed while the socket was down
    return () => { alive = false; close(); };
  }, []);

  return { orders, refetch };
}
