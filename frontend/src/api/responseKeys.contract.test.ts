/// <reference types="vite/client" />
// The shared response-key contract (repo-root contracts/response-keys.json) must match the TypeScript interfaces
// the frontend uses for the same endpoints, key for key. The backend has the mirror test
// (backend/tests/api/test_response_contracts.py) asserting real responses carry these keys.
import { describe, expect, it } from 'vitest';
import contractRaw from '../../../contracts/response-keys.json?raw';
import type { CatalogEntry, LibrarySource, Materialization, FileSourceOrigin } from './library';
import type { LibraryFile } from '../data/types';
import type { SlicedVersion } from './files';
import type { AnalyticsMaterial, AnalyticsPrinter, AnalyticsRange, AnalyticsStats, FleetAnalytics } from './analytics';
import type { FleetPrinter } from './fleet';
import type { CostConfig, ProjectLabor } from './costs';
import type { PortalPayment, PortalProject, PortalQuote } from './customers';
import type { CustomerPayment, ProjectPayment } from './payments';
import type { AlarmSummary, PrinterAlarm } from './alarms';
import type { ApiPrinter, DiscoveredPrinter, PartWaiver, PlateResults, SlotConflicts } from './printers';
import type { MergedPrinterFiles, PrinterFileEntry, PrinterFilesListing } from './printerFiles';
import type { Project, ProjectCosts, ProjectFailure, ProjectGroup, ProjectItem, ProjectJob, ProjectLink, ProjectPart, ProjectReview, ReviewCheck } from './projects';
import type { ApiJob, ApiJobDetails, ApiModelTarget, FilamentMatch, QueuePool } from './queue';
import type { ModelSlicerProfile, ProfileCandidate, ProfileSuggestions, ProfileVariantOption } from './slicerProfiles';
import type { CapabilityInfo } from './capabilities';
import type { PluginConnectionResult, PluginDetail, PluginProvides, PluginSummary } from './plugins';

const contract = JSON.parse(contractRaw) as Record<string, string[]>;
const sorted = (keys: string[]) => [...new Set(keys)].sort();
const keysOf = (o: object) => sorted(Object.keys(o));

// `satisfies Record<keyof T, 1>` makes tsc reject a missing OR an extra key, so each literal tracks its interface.
const LIBRARY_SOURCE = { plugin_id: 1, name: 1, enabled: 1, active: 1, error: 1, last_sync_at: 1 } satisfies Record<keyof LibrarySource, 1>;
const FILE_SOURCE_ORIGIN = { file_id: 1, entry_id: 1, provider_plugin_id: 1, source_url: 1, revision: 1, downloaded_at: 1, metadata: 1, is_latest: 1, source_missing: 1 } satisfies Record<keyof FileSourceOrigin, 1>;
const MATERIALIZATION = { file_id: 1, fresh: 1, warning: 1 } satisfies Record<keyof Materialization, 1>;
const CATALOG_ENTRY = { id: 1, provider_plugin_id: 1, source_file_id: 1, source_url: 1, name: 1, missing: 1, cached_file_id: 1, metadata: 1 } satisfies Record<keyof CatalogEntry, 1>;

// Keys the generated types (`schema.gen.ts`, from openapi.json) carry that the UI never reads, so they are not in the contract JSON.
type GeneratedOnlyKey = 'min_bed_mm' | 'printer_preference' | 'source_app' | 'send_id' | 'outcome' | 'project_item_quantities' | 'completed_at' | 'topology' | 'topology_revision' | 'topology_error' | 'quiet_start' | 'quiet_end' | 'speed_factor' | 'klippy_state' | 'cover_url';

const FLEET = {
  id: 1, name: 1, printer_type: 1, plugin_id: 1, dormant: 1, dormant_reason: 1, enabled: 1, queue_on: 1, queue_paused_reason: 1, configured: 1, config_error: 1, connected: 1, awaiting_plate_clear: 1, no_snapshots_while_idle: 1,
  loaded_filaments: 1, state: 1, progress: 1, remaining_time: 1, layer_num: 1, total_layers: 1, temperatures: 1,
  capabilities: 1, current_print: 1, fan_model: 1, fan_aux: 1, fan_box: 1, alarm_count: 1, alarm_severity: 1, waived_parts: 1, waiver_flag: 1, waiver_stopped: 1,
} satisfies Record<Exclude<keyof FleetPrinter, GeneratedOnlyKey>, 1>;

const PRINTER = {
  topology: 1, topology_revision: 1, topology_error: 1,
  id: 1, name: 1, printer_type: 1, plugin_id: 1, manufacturer_id: 1, model_id: 1, model_uuid: 1, connection_config: 1, awaiting_plate_clear: 1, orca_printer_profiles: 1,
  machine_profile_override: 1, nozzle_variant: 1, machine_profile: 1, machine_profile_reason: 1, model_slicer_plugin_id: 1, brand_slicer_plugin_id: 1, print_artifact_kind: 1, slicer_plugin_id: 1, model_label: 1, enabled: 1, queue_on: 1, queue_paused_reason: 1, configured: 1, config_error: 1, connected: 1, loaded_filaments: 1, build_plate_type: 1,
  no_snapshots_while_idle: 1, bed_x_mm: 1, bed_y_mm: 1, bed_z_mm: 1, machine_rate_per_hour: 1, preferred_slicer_plugin_id: 1, slice_overrides: 1, default_process_profile: 1, single_colour_only: 1, waiver_flag_at: 1, waiver_stop_at: 1, test_print_job_id: 1, quiet_start: 1, quiet_end: 1,
} satisfies Record<keyof ApiPrinter, 1>;

const JOB = {
  id: 1, uploaded_file_id: 1, plate_number: 1, order_id: 1, project_id: 1, assigned_printer_id: 1, queue_position: 1, status: 1,
  overrides: 1, block_reason: 1, actual_filament_grams: 1, actual_seconds: 1, actual_filament_breakdown: 1,
  deduction_skipped: 1, deduction_note: 1, estimate_status: 1, estimate_seconds: 1, estimate_filament_grams: 1,
  estimate_filament_breakdown: 1, estimate_preset_label: 1, created_at: 1, updated_at: 1, materials: 1,
  eligible_printers: 1, model_targets: 1, low_stock_warning: 1, filament_cost: 1, not_before: 1,
  save_slice: 1, save_slice_name: 1, allow_cached_slice: 1, sliced_version_id: 1, slice_cache_info: 1, pool_group_id: 1,
} satisfies Record<Exclude<keyof ApiJob, GeneratedOnlyKey>, 1>;

const PROJECT_REVIEW = { checks: 1, open: 1 } satisfies Record<keyof ProjectReview, 1>;
const REVIEW_CHECK = { level: 1, tab: 1, message: 1, group_id: 1, item_id: 1 } satisfies Record<keyof ReviewCheck, 1>;

const QUEUE_POOL = {
  group_id: 1, name: 1, project_id: 1, project_name: 1, queue_position: 1, done: 1, printing: 1, left: 1, warning: 1,
} satisfies Record<keyof QueuePool, 1>;

// `GET /jobs/{id}/details` carries the job row and its detail keys, but not the queue-only enrichments (materials, eligible_printers,
// low_stock_warning, pool_group_id) that the pre-codegen `ApiJobDetails` declared by extending `ApiJob`.
const JOB_DETAILS = {
  id: 1, uploaded_file_id: 1, plate_number: 1, order_id: 1, project_id: 1, assigned_printer_id: 1, queue_position: 1, status: 1,
  overrides: 1, block_reason: 1, actual_filament_grams: 1, actual_seconds: 1, actual_filament_breakdown: 1,
  deduction_skipped: 1, deduction_note: 1, estimate_status: 1, estimate_seconds: 1, estimate_filament_grams: 1,
  estimate_filament_breakdown: 1, estimate_preset_label: 1, created_at: 1, updated_at: 1, filament_cost: 1, not_before: 1,
  save_slice: 1, save_slice_name: 1, allow_cached_slice: 1, sliced_version_id: 1, slice_cache_info: 1, unmatched_filaments: 1, file: 1, plate: 1, printer_configs: 1, model_targets: 1, assigned_printer: 1, filament_grams_live: 1, estimated_seconds_live: 1,
} satisfies Record<Exclude<keyof ApiJobDetails, GeneratedOnlyKey>, 1>;

const FILAMENT_MATCH = { eligible: 1, slots: 1, reasons: 1 } satisfies Record<keyof FilamentMatch, 1>;
const SLOT_CONFLICTS = { conflicts: 1 } satisfies Record<keyof SlotConflicts, 1>;

const PROJECT = {
  id: 1, name: 1, customer: 1, order_type: 1, on_hold: 1, due_date: 1, notes: 1, result_file_id: 1, source_app: 1,
  source_user: 1, source_layout_id: 1, amount_paid: 1, price: 1, payment_status: 1, stage: 1, customer_id: 1,
  customer_name: 1, created_at: 1,
  updated_at: 1, items: 1, links: 1, parts: 1, jobs_total: 1, jobs_complete: 1, estimate_filament_grams_total: 1,
  estimate_seconds_total: 1, estimate_filament_grams_remaining: 1, estimate_seconds_remaining: 1,
  actual_filament_grams: 1, actual_seconds: 1, filament_cost_total: 1, costs: 1, price_visible: 1, quote_accepted_at: 1,
} satisfies Record<Exclude<keyof Project, 'external_ref'>, 1>;

const PROJECT_FAILURE = {
  id: 1, project_item_id: 1, file_name: 1, job_id: 1, printer_id: 1, printer_name: 1, quantity_failed: 1, created_at: 1, resolution: 1,
} satisfies Record<keyof ProjectFailure, 1>;

const PLATE_RESULTS = { job_id: 1, project_id: 1, parts: 1, test_print_waiver_id: 1, print_failed: 1 } satisfies Record<keyof PlateResults, 1>;

const PART_WAIVER = { id: 1, part_key: 1, file_name: 1, failures: 1, last_failure_at: 1, projects: 1 } satisfies Record<keyof PartWaiver, 1>;

const PROJECT_GROUP = {
  id: 1, project_id: 1, name: 1, sort_order: 1, is_default: 1, strategy: 1, envelope_x: 1, envelope_y: 1, mix_colours: 1, targets: 1,
  max_parts: 1, pool: 1, pool_warning: 1, overrides: 1,
} satisfies Record<Exclude<keyof ProjectGroup, 'printer_preference'>, 1>;

const PROJECT_ITEM = {
  min_bed_mm: 1, source_app: 1, send_id: 1,
  id: 1, project_id: 1, file_id: 1, file_name: 1, quantity: 1, quantity_completed: 1, quantity_failed: 1,
  filament_manufacturer: 1, filament_type: 1, filament_subtype: 1, filament_color: 1, sort_order: 1, group_id: 1, quantity_held: 1, kind: 1, source_ref: 1, pack_rule: 1,
} satisfies Record<keyof ProjectItem, 1>;

const PROJECT_LINK = { id: 1, project_id: 1, url: 1, label: 1, sort_order: 1, created_at: 1 } satisfies Record<keyof ProjectLink, 1>;

const PROJECT_PART = {
  id: 1, project_id: 1, name: 1, quantity: 1, allocated: 1, sort_order: 1, created_at: 1, unit_cost: 1,
} satisfies Record<keyof ProjectPart, 1>;

const PROJECT_JOB = {
  id: 1, plate_number: 1, status: 1, queue_position: 1, assigned_printer_id: 1, block_reason: 1, outcome: 1,
  created_at: 1, updated_at: 1, completed_at: 1, file_name: 1, total_parts: 1,
} satisfies Record<keyof ProjectJob, 1>;

const LIBRARY_FILE = {
  id: 1, original_filename: 1, relative_path: 1, folder: 1, size_bytes: 1, plate_count: 1, uploaded_at: 1, missing: 1,
  tags: 1, thumbnail_url: 1, plate_thumbnails: 1, kind: 1, sliced_version_count: 1, sliced_version: 1, eligibility: 1,
} satisfies Record<keyof LibraryFile, 1>;

const SLICED_VERSION = {
  id: 1, file_id: 1, name: 1, kind: 1, plate_number: 1, machine_preset: 1, process_preset: 1, filament_presets: 1, filament_type: 1, filament_color: 1, bed_type: 1, overrides: 1, estimated_seconds: 1, filament_grams: 1, created_at: 1, source_changed: 1, stale: 1, stale_reasons: 1, printable_now: 1, model_uuids: 1, provider_plugin_id: 1,
} satisfies Record<keyof SlicedVersion, 1>;

const MODEL_SLICER_PROFILE = {
  id: 1, model_uuid: 1, provider_plugin_id: 1, nozzle_diameter_mm: 1, flow: 1, machine_profile: 1, is_default: 1,
} satisfies Record<keyof ModelSlicerProfile, 1>;
const PROFILE_SUGGESTIONS = {
  provider_plugin_id: 1, available: 1, candidates: 1, variants: 1, error: 1,
} satisfies Record<keyof ProfileSuggestions, 1>;
const PROFILE_CANDIDATE = {
  name: 1, nozzle_diameter_mm: 1, flow: 1, ref: 1, confidence: 1, match_reason: 1,
} satisfies Record<keyof ProfileCandidate, 1>;
const PROFILE_VARIANT = {
  name: 1, nozzle_diameter_mm: 1, flow: 1, ref: 1, is_default_guess: 1,
} satisfies Record<keyof ProfileVariantOption, 1>;
const MODEL_TARGET = {
  model_uuid: 1, model_label: 1, print_profile: 1, filament_profile: 1,
  filament_manufacturer: 1, filament_type: 1, filament_subtype: 1, filament_color: 1, filament_map: 1,
} satisfies Record<Exclude<keyof ApiModelTarget, 'overrides'>, 1>;

const ANALYTICS = { range: 1, totals: 1, printers: 1, materials: 1 } satisfies Record<keyof FleetAnalytics, 1>;
const ANALYTICS_RANGE = { start: 1, end: 1, days: 1 } satisfies Record<keyof AnalyticsRange, 1>;
const ANALYTICS_TOTALS = {
  completed: 1, failed: 1, cancelled: 1, success_rate: 1, print_seconds: 1, filament_grams: 1, filament_cost: 1,
} satisfies Record<keyof AnalyticsStats, 1>;
const PRINTER_FILE = {
  id: 1, name: 1, size: 1, modified_at: 1, is_dir: 1, metadata: 1, printable: 1,
} satisfies Record<keyof PrinterFileEntry, 1>;
const PRINTER_FILES_LISTING = {
  printer_id: 1, directory: 1, files: 1, can_delete: 1, can_download: 1,
} satisfies Record<keyof PrinterFilesListing, 1>;
const PRINTER_FILES_MERGED = {
  printer_id: 1, printer_name: 1, files: 1, error: 1, can_delete: 1, can_download: 1,
} satisfies Record<keyof MergedPrinterFiles, 1>;
const PRINTER_ALARM = {
  id: 1, printer_id: 1, printer_name: 1, code: 1, severity: 1, message: 1, source: 1, help_url: 1, first_seen: 1, last_seen: 1,
  resolved_at: 1, acknowledged_at: 1, active: 1,
} satisfies Record<keyof PrinterAlarm, 1>;
const ALARM_SUMMARY = { count: 1, worst: 1, printers: 1 } satisfies Record<keyof AlarmSummary, 1>;
const ANALYTICS_PRINTER = { ...ANALYTICS_TOTALS, printer_id: 1, name: 1, utilization_pct: 1 } satisfies Record<keyof AnalyticsPrinter, 1>;
const ANALYTICS_MATERIAL = { material: 1, grams: 1, jobs: 1 } satisfies Record<keyof AnalyticsMaterial, 1>;
const PROJECT_PAYMENT = {
  id: 1, project_id: 1, amount: 1, received_on: 1, method: 1, note: 1, created_at: 1,
} satisfies Record<keyof ProjectPayment, 1>;
const CUSTOMER_PAYMENT = { ...PROJECT_PAYMENT, project_name: 1 } satisfies Record<keyof CustomerPayment, 1>;

const PROJECT_LABOR = { id: 1, project_id: 1, minutes: 1, logged_on: 1, note: 1, created_at: 1 } satisfies Record<keyof ProjectLabor, 1>;
const PROJECT_COSTS = {
  filament: 1, machine: 1, labour: 1, parts: 1, machine_hours: 1, labour_hours: 1, total: 1,
} satisfies Record<keyof ProjectCosts, 1>;
const COST_CONFIG = { machine_rate_per_hour: 1, labour_rate_per_hour: 1 } satisfies Record<keyof CostConfig, 1>;
const PORTAL_PROJECT = {
  id: 1, name: 1, notes: 1, stage: 1, due_date: 1, created_at: 1, updated_at: 1, items: 1, jobs: 1, jobs_total: 1,
  jobs_complete: 1, quote: 1,
} satisfies Record<keyof PortalProject, 1>;
const PORTAL_QUOTE = { price: 1, paid: 1, balance: 1, accepted_at: 1, payments: 1 } satisfies Record<keyof PortalQuote, 1>;
const PORTAL_PAYMENT = { id: 1, received_on: 1, amount: 1, method: 1 } satisfies Record<keyof PortalPayment, 1>;

const PLUGIN_SUMMARY = {
  id: 1, name: 1, can_test_connection: 1, version: 1, description: 1, docs_url: 1, source: 1, loaded: 1, install: 1, provides: 1, requires: 1, optional: 1,
  defines: 1, ui: 1, diagnostics: 1, enabled: 1, active: 1, error: 1,
} satisfies Record<keyof PluginSummary, 1>;
const PLUGIN_PROVIDES = { capability: 1, version: 1, features: 1, selected: 1, mode: 1, status: 1, waiting_on: 1 } satisfies Record<keyof PluginProvides, 1>;
const PLUGIN_CONNECTION_RESULT = { ok: 1, state: 1 } satisfies Record<keyof PluginConnectionResult, 1>;
const DISCOVERED_PRINTER = {
  model_uuid: 1, printer_type: 1, plugin_id: 1, display_name: 1, ip: 1, model: 1, name: 1, serial: 1, connection_config: 1, note: 1,
  already_added: 1, added_printer: 1, ip_in_use_by: 1,
} satisfies Record<keyof DiscoveredPrinter, 1>;
const PLUGIN_DISCOVERY = { printer_discovery: 1 } satisfies Record<keyof Pick<PluginDetail, 'printer_discovery'>, 1>;
const CAPABILITY_INFO = {
  id: 1, version: 1, label: 1, description: 1, definer: 1, features: 1, required_methods: 1, selected: 1, explicit: 1, status: 1,
  waiting_on: 1, error: 1, providers: 1, requires_by: 1, mode: 1, dormant_default: 1,
} satisfies Record<keyof CapabilityInfo, 1>;

describe('contracts/response-keys.json matches the frontend interfaces', () => {
  const cases: [string, string[], string[]][] = [
    ['fleet printer (offline keys + connected-only keys)', [...contract.fleet_printer, ...contract.fleet_printer_connected_only], keysOf(FLEET)],
    ['printer', contract.printer, keysOf(PRINTER)],
    ['queue rows + job details core cover every ApiJob key', [...contract.queue_job, ...contract.job_details_core], keysOf(JOB)],
    ['job details (core + extra + the slicing-cache keys of the job row)', [...contract.job_details_core, ...contract.job_details_extra, 'save_slice', 'save_slice_name', 'allow_cached_slice', 'sliced_version_id', 'slice_cache_info'], keysOf(JOB_DETAILS)],
    ['filament match (job details printer_configs[].filament_match)', contract.filament_match, keysOf(FILAMENT_MATCH)],
    ['slot conflicts (GET /printers/{id}/slot-conflicts)', contract.slot_conflicts, keysOf(SLOT_CONFLICTS)],
    ['project', contract.project, keysOf(PROJECT)],
    ['sliced version (GET /files/{id}/sliced-versions item)', contract.sliced_version_item, keysOf(SLICED_VERSION)],
    ['model slicer profile mapping', contract.printer_model_slicer_profile, keysOf(MODEL_SLICER_PROFILE)],
    ['slicer profile suggestions', contract.slicer_profile_suggestions, keysOf(PROFILE_SUGGESTIONS)],
    ['slicer profile candidate', contract.slicer_profile_candidate, keysOf(PROFILE_CANDIDATE)],
    ['slicer profile variant option', contract.slicer_profile_variant, keysOf(PROFILE_VARIANT)],
    ['job model target', contract.model_target, keysOf(MODEL_TARGET)],
    ['project item', contract.project_item, keysOf(PROJECT_ITEM)],
    ['project group', contract.project_group, keysOf(PROJECT_GROUP)],
    ['queue pool', contract.queue_pool, keysOf(QUEUE_POOL)],
    ['project review', contract.project_review, keysOf(PROJECT_REVIEW)],
    ['review check', contract.review_check, keysOf(REVIEW_CHECK)],
    ['project failure', contract.project_failure, keysOf(PROJECT_FAILURE)],
    ['plate results', contract.plate_results, keysOf(PLATE_RESULTS)],
    ['part waiver', contract.part_waiver, keysOf(PART_WAIVER)],
    ['project link', contract.project_link, keysOf(PROJECT_LINK)],
    ['project part', contract.project_part, keysOf(PROJECT_PART)],
    ['project job', contract.project_job, keysOf(PROJECT_JOB)],
    ['library file', contract.library_file, keysOf(LIBRARY_FILE)],
    ['project labour', contract.project_labor, keysOf(PROJECT_LABOR)],
    ['project costs', contract.project_costs, keysOf(PROJECT_COSTS)],
    ['cost config', contract.cost_config, keysOf(COST_CONFIG)],
    ['portal project', contract.portal_project, keysOf(PORTAL_PROJECT)],
    ['portal quote', contract.portal_quote, keysOf(PORTAL_QUOTE)],
    ['portal payment', contract.portal_payment, keysOf(PORTAL_PAYMENT)],
    ['analytics', contract.analytics, keysOf(ANALYTICS)],
    ['analytics range', contract.analytics_range, keysOf(ANALYTICS_RANGE)],
    ['analytics totals', contract.analytics_totals, keysOf(ANALYTICS_TOTALS)],
    ['printer alarm', contract.printer_alarm, keysOf(PRINTER_ALARM)],
    ['alarm summary', contract.alarm_summary, keysOf(ALARM_SUMMARY)],
    ['printer file', contract.printer_file, keysOf(PRINTER_FILE)],
    ['printer files listing', contract.printer_files_listing, keysOf(PRINTER_FILES_LISTING)],
    ['printer files merged', contract.printer_files_merged, keysOf(PRINTER_FILES_MERGED)],
    ['analytics printer', contract.analytics_printer, keysOf(ANALYTICS_PRINTER)],
    ['analytics material', contract.analytics_material, keysOf(ANALYTICS_MATERIAL)],
    ['project payment', contract.project_payment, keysOf(PROJECT_PAYMENT)],
    ['customer payment', contract.customer_payment, keysOf(CUSTOMER_PAYMENT)],
    ['plugin summary', contract.plugin_summary, keysOf(PLUGIN_SUMMARY)],
    ['plugin provides entry', contract.plugin_provides, keysOf(PLUGIN_PROVIDES)],
    ['plugin connection result', contract.plugin_connection_result, keysOf(PLUGIN_CONNECTION_RESULT)],
    ['plugin discovery', contract.plugin_discovery, keysOf(PLUGIN_DISCOVERY)],
    ['discovered printer (POST /printers/discover found[])', contract.discovered_printer, keysOf(DISCOVERED_PRINTER)],
    ['capability info', contract.capability_info, keysOf(CAPABILITY_INFO)],
    ['library source', contract.library_source, keysOf(LIBRARY_SOURCE)],
    ['catalog entry', contract.catalog_entry, keysOf(CATALOG_ENTRY)],
    ['library materialization', contract.library_materialization, keysOf(MATERIALIZATION)],
    ['file source origin', contract.file_source_origin, keysOf(FILE_SOURCE_ORIGIN)],
  ];

  it.each(cases)('%s', (_name, fromContract, fromInterface) => {
    expect(sorted(fromContract)).toEqual(fromInterface);
  });

  it('has no unexamined entries (every contract list is compared above)', () => {
    const used = new Set(['_doc', 'fleet_printer', 'fleet_printer_connected_only', 'printer', 'queue_job', 'job_details_core',
      'job_details_extra', 'project', 'project_item', 'project_group', 'queue_pool', 'project_review', 'review_check', 'project_failure', 'plate_results', 'part_waiver', 'project_link', 'project_part', 'project_job', 'library_file',
      'project_payment', 'customer_payment',
      'portal_project', 'portal_quote', 'portal_payment',
      'printer_alarm', 'alarm_summary', 'printer_file', 'printer_files_listing', 'printer_files_merged',
      'analytics', 'analytics_range', 'analytics_totals', 'analytics_printer', 'analytics_material',
      'project_labor', 'project_costs', 'cost_config', 'sliced_version_item',
      'printer_model_slicer_profile', 'slicer_profile_suggestions', 'slicer_profile_candidate', 'slicer_profile_variant', 'model_target',
      'plugin_summary', 'plugin_provides', 'plugin_connection_result', 'plugin_discovery', 'discovered_printer', 'capability_info', 'filament_match', 'slot_conflicts', 'library_source', 'catalog_entry', 'library_materialization', 'file_source_origin']);
    expect(Object.keys(contract).sort()).toEqual([...used].sort());
  });
});
