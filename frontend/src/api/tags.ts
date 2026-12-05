// frontend/src/api/tags.ts
import { useCallback, useEffect, useState } from 'react';
import { api, makeRequest, statusAndText } from './client';
import type { Schemas } from './schemaTypes';
import type { TagId } from './ids';

export type Tag = Schemas['TagWithUsageOut'];

const request = makeRequest(statusAndText);

export const getTags = () => request<Tag[]>(api.GET('/api/v1/tags'));
export const createTag = (b: { name: string; color: string; category: string }) =>
  request<Tag>(api.POST('/api/v1/tags', { body: b }));
export const updateTag = (id: TagId, b: Partial<Pick<Tag, 'name' | 'color' | 'category'>>) =>
  request<Tag>(api.PATCH('/api/v1/tags/{tag_id}', { params: { path: { tag_id: id } }, body: b }));
export const deleteTag = (id: TagId) =>
  request<{ deleted: number }>(api.DELETE('/api/v1/tags/{tag_id}', { params: { path: { tag_id: id } } }));

export function useTags(): { tags: Tag[]; refetch: () => void } {
  const [tags, setTags] = useState<Tag[]>([]);
  const [tick, setTick] = useState(0);
  const refetch = useCallback(() => setTick(t => t + 1), []);
  useEffect(() => {
    let alive = true;
    getTags().then(d => { if (alive) setTags(d); }).catch(console.error);
    return () => { alive = false; };
  }, [tick]);
  return { tags, refetch };
}
