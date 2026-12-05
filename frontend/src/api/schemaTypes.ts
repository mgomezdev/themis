// Helpers for naming generated response types (`schema.gen.ts`, from ../openapi.json via `npm run gen:api`).
import type { components } from './schema.gen';
import type { components as requestComponents } from './schema.request.gen';

export type Schemas = components['schemas'];

/** The same models generated for *requests*: a field the server defaults is optional here (in `Schemas` it is required, which
 *  suits a response, where the server always sends it). Use for what the client sends; `Schemas` for what it reads. */
export type RequestSchemas = requestComponents['schemas'];

/**
 * A generated type with some fields narrowed. The API declares a few fields as free-form JSON (`unknown`), e.g. a printer's
 * `loaded_filaments`; this keeps every other field generated and replaces only the ones named in `Over` with the shape the
 * client relies on. Prefer fixing the backend model so the override can go.
 */
// Drops an `extra="allow"` model's `[key: string]: unknown` index signature (generated for e.g. FleetPrinterOut), which would
// otherwise collapse `Omit` to `{ [x: string]: unknown }` and widen every named field to `unknown`.
type KnownKeys<T> = { [K in keyof T as string extends K ? never : number extends K ? never : K]: T[K] };

export type Refine<Gen, Over> = Omit<KnownKeys<Gen>, keyof Over> & Over;
