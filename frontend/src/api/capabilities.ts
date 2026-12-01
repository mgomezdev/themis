import { useCallback, useEffect, useState } from 'react';
import type { Refine, Schemas } from './schemaTypes';
import { api } from './client';
import { typedPluginRequest, usePlugins, type CapabilityRef } from './plugins';

export type CapabilityMode = 'exclusive' | 'routed' | 'choose_one' | 'fan_out';
export type CapabilityStatus = 'serving' | 'waiting' | 'error' | 'disabled' | 'none_selected' | 'no_provider' | 'dormant';

// `mode`, `status` and the dormant reason are plain strings in the OpenAPI schema; the backend only emits these values.
export type CapabilityProvider = Refine<Schemas['CapabilityProviderOut'], { status: CapabilityStatus | 'not_selected' }>;

/** `mode`: exclusive: one provider; routed / fan_out: every enabled provider serves it; choose_one: `selected` is the DEFAULT (BIZ-250).
 *  `dormant_default`: a choose-one default that cannot serve right now. Never replaced silently: operations that would use it are blocked. */
export type CapabilityInfo = Refine<Schemas['CapabilityOut'], {
  status: CapabilityStatus;
  providers: CapabilityProvider[];
  mode: CapabilityMode;
  dormant_default: { plugin_id: string; reason: 'plugin_removed' | 'plugin_disabled' | 'provider_unavailable' } | null;
}>;
export type { CapabilityRef };

export const fetchCapabilities = async (): Promise<CapabilityInfo[]> =>
  (await typedPluginRequest<{ capabilities: CapabilityInfo[] }>(api.GET('/api/v1/capabilities'))).capabilities;

/** Every known capability. Refetches when the plugin list changes (a provider switch, enable toggle, install). */
export function useCapabilityList(): { items: CapabilityInfo[]; loaded: boolean; error: string | null; reload: () => void } {
  const { plugins, selections } = usePlugins();
  const [state, setState] = useState<{ items: CapabilityInfo[]; loaded: boolean; error: string | null }>({ items: [], loaded: false, error: null });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let alive = true;
    fetchCapabilities()
      .then(items => { if (alive) setState({ items, loaded: true, error: null }); })
      .catch(e => { if (alive) setState({ items: [], loaded: true, error: e instanceof Error ? e.message : String(e) }); });
    return () => { alive = false; };
  }, [plugins, selections, tick]);
  const reload = useCallback(() => setTick(t => t + 1), []);
  return { ...state, reload };
}
