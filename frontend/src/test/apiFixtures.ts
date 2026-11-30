// Fixtures for the generated response types, which mark every field the API always sends as required. Most tests only care
// about a few, so these helpers take a partial row and leave the rest absent (as the pre-codegen hand-written types allowed);
// `toFleetPrinter` still defaults the absent ones.
import type { FleetPrinter } from '../api/fleet';
import type { ApiPrinter } from '../api/printers';

export const fleetPrinter = (p: Partial<FleetPrinter>): FleetPrinter => p as FleetPrinter;
export const apiPrinter = (p: Partial<ApiPrinter>): ApiPrinter => p as ApiPrinter;
