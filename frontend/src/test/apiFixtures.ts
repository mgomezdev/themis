// Fixtures for the generated response types, which mark every field the API always sends as required. Most tests only care
// about a few, so these helpers take a partial row and leave the rest absent (as the pre-codegen hand-written types allowed);
// `toFleetPrinter` still defaults the absent ones.
import type { FleetPrinter } from '../api/fleet';
import type { ApiPrinter } from '../api/printers';
import type { ApiJobDetails, ApiJobOut, ApiJobPrinterConfig, LowStockWarning } from '../api/queue';

export const fleetPrinter = (p: Partial<FleetPrinter>): FleetPrinter => p as FleetPrinter;
export const apiPrinter = (p: Partial<ApiPrinter>): ApiPrinter => p as ApiPrinter;
export const apiJobOut = (p: Partial<ApiJobOut>): ApiJobOut => p as ApiJobOut;
export const apiJobPrinterConfig = (p: Partial<ApiJobPrinterConfig>): ApiJobPrinterConfig => p as ApiJobPrinterConfig;
export const lowStockWarning = (p: Partial<LowStockWarning>): LowStockWarning => p as LowStockWarning;
export const apiJobDetails = (p: Partial<ApiJobDetails>): ApiJobDetails => p as ApiJobDetails;
