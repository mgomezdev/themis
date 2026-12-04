// The frames of the live /ws feed, generated from the backend models (`backend/app/api/schemas/ws.py` -> openapi.json -> gen:api).
// Frames are `{ type, data }`; switch on `type` and `data` narrows to that event's payload. A field the server leaves out when
// it has no value is optional here (the request-side types): a frame carries only what was set.
import { parseFrame } from './client';
import type { RequestSchemas } from './schemaTypes';

export type WsMessage = RequestSchemas['WsMessage'];
export type WsMessageType = WsMessage['type'];

/** The `/ws` text frame as a typed message. Throws on non-JSON (callers ignore malformed frames); the shape is the server's contract. */
export function parseWsMessage(e: MessageEvent): WsMessage {
  return parseFrame(e) as WsMessage;
}
