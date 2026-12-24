// openapi-typescript options shared by `npm run gen:api` (scripts/genApi.mjs) and the staleness test (src/api/schema.gen.test.ts),
// so the committed schema.gen.ts / schema.request.gen.ts are compared against exactly what the script writes.
import ts from 'typescript';

// openapi.json `x-id-kind` (emitted by backend/app/ids.py) -> brand type exported from src/api/ids.ts.
const BRANDS = {
  printer: 'PrinterId',
  job: 'JobId',
  project: 'ProjectId',
  file: 'FileId',
  order: 'OrderId',
  customer: 'CustomerId',
  group: 'GroupId',
  'project-item': 'ProjectItemId',
  'sliced-version': 'SlicedVersionId',
  payment: 'PaymentId',
  tag: 'TagId',
  part: 'PartId',
};

export const ID_IMPORT = `import type { ${Object.values(BRANDS).join(', ')} } from './ids';\n\n`;

export function openapiTsOptions(extra = {}) {
  return {
    inject: ID_IMPORT,
    transform(schemaObject) {
      const brand = BRANDS[schemaObject['x-id-kind']];
      if (!brand) return undefined;
      return ts.factory.createTypeReferenceNode(brand);
    },
    ...extra,
  };
}
