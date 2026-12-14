// The frames of the live /ws feed, generated from the backend models (`backend/app/api/schemas/ws.py` -> openapi.json -> gen:api).
// Frames are `{ type, data }`; switch on `type` and `data` narrows to that event's payload. A field the server leaves out when
// it has no value is optional here (the request-side types): a frame carries only what was set.
import { parseFrame } from './client';
import type { RequestSchemas } from './schemaTypes';

export type WsMessage = RequestSchemas['WsMessage'];
export type WsMessageType = WsMessage['type'];

const isObject = (v: unknown): v is object => typeof v === 'object' && v !== null;

/** The `/ws` text frame as a typed message, or null when it isn't one: not JSON, not an object with a string `type`, or a `data`
 *  that is neither an object nor an array. Callers ignore a null. Only the envelope is checked here (cheap); the payload's fields
 *  are the server's contract, enforced by its tests, so a reader that dereferences a field still guards what it needs. */
export function parseWsMessage(e: MessageEvent): WsMessage | null {
  let frame: unknown;
  try {
    frame = parseFrame(e);
  } catch {
    return null;
  }
  if (!isObject(frame) || Array.isArray(frame)) return null;
  const { type, data } = frame as { type?: unknown; data?: unknown };
  if (typeof type !== 'string' || !isObject(data)) return null;
  return frame as WsMessage;
}
