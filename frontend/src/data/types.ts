import type { Refine, Schemas } from '../api/schemaTypes';
export interface Material {
  name: string;
  type: string;
  color: string;
}

export interface Printer {
  id: string;
  name: string;
  nickname: string;
  model: string;
  /** The plugin serving this printer (its connection form comes from the plugin's declared models). */
  pluginId?: string;
  /** Set when the printer's plugin is disabled or removed: the printer takes no work until it is back. */
  dormantReason?: string;
  badge: string;
  buildVolume: string;
  capabilities: string[];
  /** The printer can skip objects on its active print (capability `skip_objects`, BIZ-396). */
  canSkipObjects?: boolean;
  chamber: boolean;
  status: 'printing' | 'idle' | 'paused' | 'error' | 'offline' | 'claiming';
  progress: number;
  timeRemaining: number;
  timeElapsed: number;
  layer: { now: number; total: number } | null;
  nozzleTemp: number;
  nozzleTempTarget?: number;
  /** Per-tool temperatures for tool-changer printers (Snapmaker U1: T0..T3); absent for single-nozzle printers. */
  nozzles?: { index: number; temp: number; target: number }[];
  bedTemp: number;
  chamberTemp: number | null;
  material: Material;
  materials?: Material[];
  currentJobId: string | null;
  accent: string;
  note?: string;
  fanModel: number;
  fanAux: number;
  fanBox: number;
  bedTempTarget: number;
  queueOn: boolean;
  /** Why Themis switched the queue off by itself (e.g. failed prints in a row); null when a person did or it is on. */
  queuePausedReason?: string | null;
  holds?: string[];               // BIZ-413/414: why it claims no queue work although its queue is on
  holdKind?: 'external' | 'alarm' | 'halt' | 'offline' | null;   // BIZ-414: a hold Themis placed (Resume ends it)
  scheduleId?: number | null;           // BIZ-403: availability schedule (Settings → Schedules)
  schedulePaused?: boolean;             // queue switched off by hand: the schedule waits for Resume
  /** BIZ-369: false until a connection confirms its setup; such a printer takes no work. Absent = configured. */
  configured?: boolean;
  /** Why setup is incomplete (last test failure / missing field). */
  configError?: string | null;
  awaitingPlateClear: boolean;
  /** Why it is paused or in error, in the printer's own words; null when it gives no reason. */
  statusReason?: string | null;
  /** The backend client's own idle verdict (fleet/WS `idle`). `status` falls back to 'idle' when no state is reported, so plate-clear
   *  prompts check this instead: a printer that hasn't said it stopped is never asked to have its plate cleared. */
  confirmedIdle?: boolean;
  noSnapshotsWhileIdle: boolean;
  alarmCount?: number;
  alarmSeverity?: 'info' | 'warning' | 'error' | 'fatal' | null;
  waivedParts?: number;          // BIZ-365
  waiverFlag?: boolean;
  waiverStopped?: boolean;
}

export interface OrderPart {
  id: string;
  name: string;
  qty: number;
  printed: number;
  material: string;
  est: number;
  thumbColor: string;
}

export interface Order {
  id: string;
  type: 'customer' | 'internal';
  customer: string;
  title: string;
  placed: string;
  due: string;
  status: 'queued' | 'in_progress' | 'partial' | 'complete' | 'hold';
  notes: string;
  parts: OrderPart[];
}

export interface JobPart {
  orderId: string;
  partId: string;
  qty: number;
}

export interface Job {
  id: string;
  plateName: string;
  status: 'printing' | 'queued' | 'complete' | 'paused' | 'error';
  printerId: string | null;
  eligiblePrinters: string[];
  actualPrinter?: string;
  material: string;
  parts: JobPart[];
  estTime: number;
  elapsed: number;
  progress: number;
  layer?: { now: number; total: number };
  priority: number;
  sliced: boolean;
  note?: string;
  completedAt?: string;
}

export interface FilamentProfile {
  printerId: string;
  name: string;
  nozzle: string;
  bedTemp: number;
  hotendTemp: number;
  layerHeight: number;
  notes: string;
}

export interface PurchaseLink {
  vendor: string;
  url: string;
}

export interface Filament {
  id: string;
  name: string;
  manufacturer: string;
  type: string;
  subtype: string;
  color: string;
  colorName: string;
  diameter: number;
  dryTemp: number;
  purchaseLinks: PurchaseLink[];
  profiles: FilamentProfile[];
  notes: string;
  favorite?: boolean;
}

export interface ProcessPreset {
  id: string;
  printerId: string;
  name: string;
  nozzle: string;
  layerHeight: number;
  infill: number;
  walls: number;
  speed: string;
  description: string;
}

export interface Tag {
  id: string;
  name: string;
  color: string;
  category: string;
}

export interface FileEntry {
  id: string;
  name: string;
  size: string;
  parts: number;
  updated: string;
  thumbColor: string;
  folder: string;
  tags: string[];
}

export type StatusKey =
  | 'printing' | 'queued' | 'waiting' | 'claiming' | 'slicing' | 'uploading'
  | 'paused' | 'error' | 'offline' | 'idle' | 'ready' | 'complete'
  | 'hold' | 'in_progress' | 'partial' | 'blocked' | 'failed' | 'cancelled';

// The cached version's `filament_presets` is JSON in the OpenAPI schema, so it is narrowed here.
/** `kind`: 3mf / stl = sliceable model; gcode / gcode_3mf = pre-sliced (BIZ-190). `sliced_version_count`: how many cached versions this model has (BIZ-196).
 *  `sliced_version`: set when this file IS a cached version of a model. `eligibility` (pre-sliced G-code only, BIZ-263): `known` false =
 *  legacy/unknown machine eligibility; `model_uuids` = printer models it may be sent to (registry ids); null for model files. */
export type LibraryFile = Refine<Schemas['LibraryFileOut'], {
  sliced_version: SlicedVersionSummary | null;
}>;

export type SlicedVersionSummary = Refine<Schemas['SlicedVersionSummaryOut'], { filament_presets: string[] }>;

export type FolderNode = Schemas['FolderNodeOut'];
