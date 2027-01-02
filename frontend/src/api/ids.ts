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
export type GroupId = Brand<'GroupId'>;
export type ProjectItemId = Brand<'ProjectItemId'>;
export type SlicedVersionId = Brand<'SlicedVersionId'>;
export type PaymentId = Brand<'PaymentId'>;
export type TagId = Brand<'TagId'>;
export type PartId = Brand<'PartId'>;

/** The row id in a URL part or query value, or null when it isn't one (`parseInt` would read "12abc" as 12). */
export function parsePositiveId(text: string | null | undefined): number | null {
  if (!text || !/^\d+$/.test(text)) return null;
  const n = Number(text);
  return Number.isSafeInteger(n) && n > 0 ? n : null;
}

export const asPrinterId = (n: number): PrinterId => n as PrinterId;
export const asJobId = (n: number): JobId => n as JobId;
export const asProjectId = (n: number): ProjectId => n as ProjectId;
export const asFileId = (n: number): FileId => n as FileId;
export const asOrderId = (n: number): OrderId => n as OrderId;
export const asCustomerId = (n: number): CustomerId => n as CustomerId;
export const asGroupId = (n: number): GroupId => n as GroupId;
export const asProjectItemId = (n: number): ProjectItemId => n as ProjectItemId;
export const asSlicedVersionId = (n: number): SlicedVersionId => n as SlicedVersionId;
export const asPaymentId = (n: number): PaymentId => n as PaymentId;
export const asTagId = (n: number): TagId => n as TagId;
export const asPartId = (n: number): PartId => n as PartId;
