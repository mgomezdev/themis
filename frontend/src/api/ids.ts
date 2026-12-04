// Branded row IDs. The backend tags each ID-typed field/param in openapi.json with `x-id-kind` (`backend/app/ids.py`); `npm run gen:api`
// (scripts/genApiOptions.mjs) turns that into these types in schema.gen.ts / schema.request.gen.ts, so a `JobId` can't be passed
// where a `PrinterId` is expected. Brands are types only: at runtime every ID is the plain number the server sent.
//
// Use the `asXxxId` constructors only where a raw number genuinely enters the app (a route param parsed from the URL, user
// input, a fixture). Everything that comes from an API response is already branded.
type Brand<K extends string> = number & { readonly __brand: K };

export type PrinterId = Brand<'PrinterId'>;
export type JobId = Brand<'JobId'>;
export type ProjectId = Brand<'ProjectId'>;
export type FileId = Brand<'FileId'>;
export type OrderId = Brand<'OrderId'>;
export type CustomerId = Brand<'CustomerId'>;

export const asPrinterId = (n: number): PrinterId => n as PrinterId;
export const asJobId = (n: number): JobId => n as JobId;
export const asProjectId = (n: number): ProjectId => n as ProjectId;
export const asFileId = (n: number): FileId => n as FileId;
export const asOrderId = (n: number): OrderId => n as OrderId;
export const asCustomerId = (n: number): CustomerId => n as CustomerId;
