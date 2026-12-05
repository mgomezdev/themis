// `npm run gen:api`: regenerate src/api/schema.gen.ts (responses) and schema.request.gen.ts (fields with a server default optional)
// from ../openapi.json. Options live in genApiOptions.mjs so the staleness test uses the same ones.
import { readFileSync, writeFileSync } from 'node:fs';
import openapiTS, { astToString, COMMENT_HEADER } from 'openapi-typescript';
import { openapiTsOptions } from './genApiOptions.mjs';

// openapi-typescript annotates discriminator schemas in place, so each run gets its own copy (the staleness test parses afresh).
const spec = JSON.parse(readFileSync(new URL('../../openapi.json', import.meta.url), 'utf8'));
const out = (name) => new URL(`../src/api/${name}`, import.meta.url);

writeFileSync(out('schema.gen.ts'), COMMENT_HEADER + astToString(await openapiTS(structuredClone(spec), openapiTsOptions())));
writeFileSync(
  out('schema.request.gen.ts'),
  COMMENT_HEADER + astToString(await openapiTS(structuredClone(spec), openapiTsOptions({ defaultNonNullable: false }))),
);
