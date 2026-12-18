// @vitest-environment node
/// <reference types="vite/client" />
// `schema.gen.ts` and `schema.request.gen.ts` are generated from the repo-root openapi.json (`npm run gen:api`); a route or model
// change that updates openapi.json without regenerating them would leave the frontend typed against a stale API. Regenerate in
// memory and compare.
import { describe, expect, it } from 'vitest';
import openapiTS, { astToString, COMMENT_HEADER } from 'openapi-typescript';
import { openapiTsOptions } from '../../scripts/genApiOptions.mjs';
import openapiRaw from '../../../openapi.json?raw';
import committed from './schema.gen.ts?raw';
import committedRequest from './schema.request.gen.ts?raw';

describe('schema.gen.ts', () => {
  it('matches what `npm run gen:api` would generate from openapi.json', async () => {
    const fresh = COMMENT_HEADER + astToString(await openapiTS(JSON.parse(openapiRaw), openapiTsOptions()));
    // Compare as a boolean: a mismatch would otherwise print the whole 20k-line file.
    expect(committed === fresh, 'schema.gen.ts is stale: run `npm run gen:api` in frontend/ and commit it').toBe(true);
  });
});

describe('schema.request.gen.ts', () => {
  it('matches what `npm run gen:api` would generate from openapi.json (fields with a default optional)', async () => {
    const fresh = COMMENT_HEADER + astToString(await openapiTS(JSON.parse(openapiRaw), openapiTsOptions({ defaultNonNullable: false })));
    expect(committedRequest === fresh, 'schema.request.gen.ts is stale: run `npm run gen:api` in frontend/ and commit it').toBe(true);
  });
});
