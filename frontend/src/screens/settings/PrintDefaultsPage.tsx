// Settings → Print defaults: queue behaviour, slicing cache and the slicer catalog controls.
import { useState, useEffect, useRef } from 'react';
import { getQueueConfig, saveQueueConfig, type QueueConfig } from '../../api/queue';
import { timeZoneOptions } from '../../api/timeZones';
import { rescanProfiles } from '../../api/printers';
import { getOrcaCatalogStatus, type OrcaCatalogStatus } from '../../api/orca';
import {
  appliedRemapTotal,
  refreshCatalog,
  rescanCatalog,
  type SyncResponse,
  type PendingRemaps,
  type ConfirmResult,
} from '../../api/laminus';
import { RemapModal } from '../../components/RemapModal';
import { Icons } from '../../components/icons';
import { FieldRow, PageHeader, Toggle } from '../../components/settingsUi';
import { PowerBudgetSettings } from './PowerBudgetSettings';
import { SlicerVersionSettings } from './SlicerVersionSettings';
import { PrinterHoldSettings } from './PrinterHoldSettings';

export function PrintDefaultsPage() {
  // Last values the server confirmed, so a refused save can put the field back instead of leaving the
  // screen claiming a value that was never stored.
  const saved = useRef<{
    check: number; dead: number; retry: number; waive: number; flagAt: number; stopAt: number; strategy: 'pool' | 'fixed';
    clearComplete: QueueConfig['plate_clear_complete']; clearFailed: QueueConfig['plate_clear_failed'];
    pauseAfter: number; snapshot: number; name: string; estimates: boolean; useLatest: boolean; zone: string;
  }>({ check: 5, dead: 30, retry: 2, waive: 2, flagAt: 0, stopAt: 0, strategy: 'pool', clearComplete: 'assume_good', clearFailed: 'assume_failed', pauseAfter: 3, snapshot: 2, name: '', estimates: false, useLatest: true, zone: 'UTC' });
  const [saveError, setSaveError] = useState<string | null>(null);
  async function persist(
    label: string, patch: Partial<QueueConfig>, revert: () => void, onSaved: () => void, setBusy?: (b: boolean) => void,
  ) {
    setSaveError(null);
    setBusy?.(true);
    try { await saveQueueConfig(patch); onSaved(); }
    catch (e) { revert(); setSaveError(`Couldn't save ${label}: ${e instanceof Error ? e.message : String(e)}`); }
    finally { setBusy?.(false); }
  }

  // Queue check interval
  const [checkInterval, setCheckInterval] = useState<number>(5);
  const [savingInterval, setSavingInterval] = useState(false);
  useEffect(() => {
    getQueueConfig().then(c => { saved.current.check = c.check_interval_minutes; setCheckInterval(c.check_interval_minutes); }).catch(console.error);
  }, []);
  async function commitInterval(minutes: number) {
    const v = Math.max(1, Math.round(minutes) || 1);
    setCheckInterval(v);
    await persist('the queue check interval', { check_interval_minutes: v },
      () => setCheckInterval(saved.current.check), () => { saved.current.check = v; }, setSavingInterval);
  }

  // How long a printer may be offline before it is considered dead
  const [deadAfter, setDeadAfter] = useState<number>(30);
  const [savingDeadAfter, setSavingDeadAfter] = useState(false);
  useEffect(() => {
    getQueueConfig().then(c => { const v = c.printer_dead_after_minutes ?? 30; saved.current.dead = v; setDeadAfter(v); }).catch(console.error);
  }, []);
  async function commitDeadAfter(minutes: number) {
    const v = Math.min(1440, Math.max(0, Math.round(minutes) || 0));
    setDeadAfter(v);
    await persist('the printer offline limit', { printer_dead_after_minutes: v },
      () => setDeadAfter(saved.current.dead), () => { saved.current.dead = v; }, setSavingDeadAfter);
  }

  // Hold a part after it fails on this many different printers (BIZ-364)
  const [retryLimit, setRetryLimit] = useState<number>(2);
  const [savingRetry, setSavingRetry] = useState(false);
  useEffect(() => {
    getQueueConfig().then(c => { const v = c.part_retry_limit ?? 2; saved.current.retry = v; setRetryLimit(v); }).catch(console.error);
  }, []);
  async function commitRetryLimit(n: number) {
    const v = Math.min(20, Math.max(1, Math.round(n) || 1));
    setRetryLimit(v);
    await persist('the part retry limit', { part_retry_limit: v },
      () => setRetryLimit(saved.current.retry), () => { saved.current.retry = v; }, setSavingRetry);
  }

  // Waive a printer for a part after this many failures of it there (BIZ-365)
  const [waiveAfter, setWaiveAfter] = useState<number>(2);
  const [savingWaive, setSavingWaive] = useState(false);
  useEffect(() => {
    getQueueConfig().then(c => { const v = c.waive_after ?? 2; saved.current.waive = v; setWaiveAfter(v); }).catch(console.error);
  }, []);
  async function commitWaiveAfter(n: number) {
    const v = Math.min(20, Math.max(1, Math.round(n) || 1));
    setWaiveAfter(v);
    await persist('the printer waiver limit', { waive_after: v },
      () => setWaiveAfter(saved.current.waive), () => { saved.current.waive = v; }, setSavingWaive);
  }

  // How a new print group packs (a group's own choice on the project page overrides it)
  const [strategy, setStrategy] = useState<'pool' | 'fixed'>('pool');
  const [savingStrategy, setSavingStrategy] = useState(false);
  useEffect(() => {
    getQueueConfig().then(c => {
      const v = c.default_group_strategy === 'fixed' ? 'fixed' : 'pool';
      saved.current.strategy = v; setStrategy(v);
    }).catch(console.error);
  }, []);
  async function commitStrategy(v: 'pool' | 'fixed') {
    setStrategy(v);
    await persist('how new print groups pack', { default_group_strategy: v },
      () => setStrategy(saved.current.strategy), () => { saved.current.strategy = v; }, setSavingStrategy);
  }

  // Fleet-wide waiver thresholds: flag / take out of the queue a printer waived for this many parts (0 = off)
  const [flagAt, setFlagAt] = useState<number>(0);
  const [savingFlagAt, setSavingFlagAt] = useState(false);
  const [stopAt, setStopAt] = useState<number>(0);
  const [savingStopAt, setSavingStopAt] = useState(false);
  useEffect(() => {
    getQueueConfig().then(c => {
      const f = c.waiver_flag_at ?? 0; const st = c.waiver_stop_at ?? 0;
      saved.current.flagAt = f; saved.current.stopAt = st; setFlagAt(f); setStopAt(st);
    }).catch(console.error);
  }, []);
  async function commitFlagAt(n: number) {
    const v = Math.min(1000, Math.max(0, Math.round(n) || 0));
    setFlagAt(v);
    await persist('the waiver flag limit', { waiver_flag_at: v },
      () => setFlagAt(saved.current.flagAt), () => { saved.current.flagAt = v; }, setSavingFlagAt);
  }
  async function commitStopAt(n: number) {
    const v = Math.min(1000, Math.max(0, Math.round(n) || 0));
    setStopAt(v);
    await persist('the waiver stop limit', { waiver_stop_at: v },
      () => setStopAt(saved.current.stopAt), () => { saved.current.stopAt = v; }, setSavingStopAt);
  }

  // What happens to a plate cleared without results, and when repeated failures pause a printer
  const [clearComplete, setClearComplete] = useState<QueueConfig['plate_clear_complete']>('assume_good');
  const [savingClearComplete, setSavingClearComplete] = useState(false);
  const [clearFailed, setClearFailed] = useState<QueueConfig['plate_clear_failed']>('assume_failed');
  const [savingClearFailed, setSavingClearFailed] = useState(false);
  const [pauseAfter, setPauseAfter] = useState<number>(3);
  const [savingPauseAfter, setSavingPauseAfter] = useState(false);
  useEffect(() => {
    getQueueConfig().then(c => {
      const cc = c.plate_clear_complete === 'ask' ? 'ask' : 'assume_good';
      const cf = c.plate_clear_failed === 'ask' ? 'ask' : 'assume_failed';
      const pa = c.pause_after_failed_prints ?? 3;
      saved.current.clearComplete = cc; saved.current.clearFailed = cf; saved.current.pauseAfter = pa;
      setClearComplete(cc); setClearFailed(cf); setPauseAfter(pa);
    }).catch(console.error);
  }, []);
  async function commitClearComplete(v: QueueConfig['plate_clear_complete']) {
    setClearComplete(v);
    await persist('what a finished print cleared without results counts as', { plate_clear_complete: v },
      () => setClearComplete(saved.current.clearComplete), () => { saved.current.clearComplete = v; }, setSavingClearComplete);
  }
  async function commitClearFailed(v: QueueConfig['plate_clear_failed']) {
    setClearFailed(v);
    await persist('what a failed print cleared without results counts as', { plate_clear_failed: v },
      () => setClearFailed(saved.current.clearFailed), () => { saved.current.clearFailed = v; }, setSavingClearFailed);
  }
  async function commitPauseAfter(n: number) {
    const v = Math.min(20, Math.max(0, Math.round(n) || 0));
    setPauseAfter(v);
    await persist('the failed-print pause limit', { pause_after_failed_prints: v },
      () => setPauseAfter(saved.current.pauseAfter), () => { saved.current.pauseAfter = v; }, setSavingPauseAfter);
  }

  // Snapshot interval
  const [snapshotInterval, setSnapshotInterval] = useState<number>(2);
  const [savingSnapshot, setSavingSnapshot] = useState(false);
  useEffect(() => {
    getQueueConfig().then(c => {
      const v = c.snapshot_interval_seconds ?? 2;
      saved.current.snapshot = v;
      setSnapshotInterval(v);
    }).catch(console.error);
  }, []);
  async function commitSnapshotInterval(seconds: number) {
    const v = Math.max(1, Math.round(seconds) || 1);
    setSnapshotInterval(v);
    await persist('the snapshot interval', { snapshot_interval_seconds: v },
      () => setSnapshotInterval(saved.current.snapshot), () => { saved.current.snapshot = v; }, setSavingSnapshot);
  }

  // Operator display name
  const [operatorName, setOperatorName] = useState<string>('');
  const [savingName, setSavingName] = useState(false);
  const nameTouchedRef = useRef(false);
  useEffect(() => {
    getQueueConfig().then(c => {
      saved.current.name = c.operator_name ?? '';
      if (!nameTouchedRef.current) setOperatorName(c.operator_name ?? '');
    }).catch(console.error);
  }, []);
  async function commitOperatorName(name: string) {
    const v = name.trim();
    await persist('the display name', { operator_name: v },
      () => setOperatorName(saved.current.name), () => { saved.current.name = v; }, setSavingName);
  }

  // Themis timezone (BIZ-403): availability schedules and priority timeblocks run on it
  const [zone, setZone] = useState<string>('UTC');
  const [savingZone, setSavingZone] = useState(false);
  useEffect(() => {
    getQueueConfig().then(c => { const z = c.timezone ?? 'UTC'; saved.current.zone = z; setZone(z); }).catch(console.error);
  }, []);
  async function commitZone(v: string) {
    setZone(v);
    await persist('the timezone', { timezone: v }, () => setZone(saved.current.zone), () => { saved.current.zone = v; }, setSavingZone);
  }

  // Estimate generation toggle
  const [estimatesEnabled, setEstimatesEnabled] = useState<boolean>(false);
  useEffect(() => {
    getQueueConfig().then(c => { saved.current.estimates = c.estimates_enabled ?? false; setEstimatesEnabled(c.estimates_enabled ?? false); }).catch(console.error);
  }, []);
  async function commitEstimatesEnabled(enabled: boolean) {
    setEstimatesEnabled(enabled);
    await persist('estimate generation', { estimates_enabled: enabled },
      () => setEstimatesEnabled(saved.current.estimates), () => { saved.current.estimates = enabled; });
  }

  // Slicing cache: reslice cached gcode whose presets/OrcaSlicer changed, or keep printing it (pinned)
  const [useLatestSettings, setUseLatestSettings] = useState<boolean>(true);
  useEffect(() => {
    getQueueConfig().then(c => {
      const v = c.slice_cache_use_latest_settings ?? true;
      saved.current.useLatest = v;
      setUseLatestSettings(v);
    }).catch(console.error);
  }, []);
  async function commitUseLatestSettings(enabled: boolean) {
    setUseLatestSettings(enabled);
    await persist('the slicer-settings policy', { slice_cache_use_latest_settings: enabled },
      () => setUseLatestSettings(saved.current.useLatest), () => { saved.current.useLatest = enabled; });
  }

  // Printer preset rescan (old legacy rescan endpoint)
  const [rescanning, setRescanning] = useState(false);
  const [rescanMsg, setRescanMsg] = useState<string | null>(null);
  async function doRescan() {
    setRescanning(true);
    setRescanMsg(null);
    try {
      const r = await rescanProfiles();
      setRescanMsg(`Found ${r.machine_presets} printer presets.`);
    } catch {
      setRescanMsg('Rescan failed — is OrcaSlicer config reachable?');
    } finally {
      setRescanning(false);
    }
  }

  // Orca profile library cache controls
  const [catalogStatus, setCatalogStatus] = useState<OrcaCatalogStatus | null>(null);
  const [catalogOp, setCatalogOp] = useState<'idle' | 'refreshing' | 'rescanning'>('idle');
  const [catalogMsg, setCatalogMsg] = useState<string | null>(null);
  const [pendingRemap, setPendingRemap] = useState<PendingRemaps | null>(null);

  useEffect(() => {
    getOrcaCatalogStatus().then(setCatalogStatus).catch(console.error);
  }, []);

  async function doLoadCatalogStatus() {
    const s = await getOrcaCatalogStatus();
    setCatalogStatus(s);
  }

  async function doRefreshCatalog() {
    setCatalogOp('refreshing');
    setCatalogMsg(null);
    try {
      const r: SyncResponse = await refreshCatalog();
      if (r.status === 'pending_remaps') {
        setPendingRemap(r);
      } else {
        setCatalogMsg(`Catalog refreshed — ${(r.bytes / 1024).toFixed(0)} KB cached.`);
        void doLoadCatalogStatus();
      }
    } catch (e) {
      setCatalogMsg(`Refresh failed: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setCatalogOp('idle');
    }
  }

  async function doRescanCatalog() {
    setCatalogOp('rescanning');
    setCatalogMsg(null);
    try {
      const r: SyncResponse = await rescanCatalog();
      if (r.status === 'pending_remaps') {
        setPendingRemap(r);
      } else {
        setCatalogMsg(`Rescan complete — ${(r.bytes / 1024).toFixed(0)} KB cached.`);
        void doLoadCatalogStatus();
      }
    } catch (e) {
      setCatalogMsg(`Rescan failed: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setCatalogOp('idle');
    }
  }

  const orcaCount = catalogStatus?.catalog_counts;
  const catalogSummary = orcaCount
    ? `${orcaCount.machine} machines · ${orcaCount.process} processes · ${orcaCount.filament} filaments`
    : catalogStatus?.cached
    ? `${(catalogStatus.cached_bytes / 1024).toFixed(0)} KB cached`
    : 'Not cached';

  return (
    <>
    <div className="card" style={{ padding: 28 }}>
      <PageHeader title="Print defaults"
                  sub="Workshop-wide print behavior. Per-job overrides win when set during new-job intake." />

      {saveError && (
        <div role="alert" className="small tone-err tint tone-text" style={{ padding: '10px 14px', marginBottom: 14, borderRadius: 6 }}>
          {saveError}
        </div>
      )}

      <FieldRow label="Queue check interval"
                hint="How often the queue engine scans for an available printer and claims the next compatible job. Minutes.">
        <div className="row gap-2">
          <input className="input" type="number" min={1} step={1}
                 value={checkInterval}
                 onChange={e => setCheckInterval(Number(e.target.value))}
                 onBlur={e => void commitInterval(Number(e.target.value))}
                 style={{ width: 90 }} />
          <span className="muted small">min{savingInterval ? ' · saving…' : ''}</span>
        </div>
      </FieldRow>

      <FieldRow label="Camera snapshot interval"
                hint="How often printer tiles refresh their camera snapshot. Applies to all printers unless 'No snapshots while idle' is set on a specific printer.">
        <div className="row gap-2">
          <input className="input" type="number" min={1} step={1}
                 value={snapshotInterval}
                 onChange={e => setSnapshotInterval(Number(e.target.value))}
                 onBlur={e => void commitSnapshotInterval(Number(e.target.value))}
                 style={{ width: 90 }} />
          <span className="muted small">sec{savingSnapshot ? ' · saving…' : ''}</span>
        </div>
      </FieldRow>

      <FieldRow label="Printer offline limit"
                hint="How long a printer may stay offline before it is considered dead. A shorter drop changes nothing, so a flaky network does not keep reprocessing the queue. When a printer is declared dead, the job it was printing fails and goes back to the top of the queue. 0 = never.">
        <div className="row gap-2">
          <input className="input" type="number" min={0} max={1440} step={1}
                 aria-label="Printer offline limit"
                 value={deadAfter}
                 onChange={e => setDeadAfter(Number(e.target.value))}
                 onBlur={e => void commitDeadAfter(Number(e.target.value))}
                 style={{ width: 90 }} />
          <span className="muted small">min{savingDeadAfter ? ' · saving…' : ''}</span>
        </div>
      </FieldRow>

      <FieldRow label="Hold a failed part after"
                hint="When a part fails on this many different printers it is held on its project for you to Reprint or Drop, instead of going back into the queue again.">
        <div className="row gap-2">
          <input className="input" type="number" min={1} max={20} step={1}
                 aria-label="Hold a failed part after"
                 value={retryLimit}
                 onChange={e => setRetryLimit(Number(e.target.value))}
                 onBlur={e => void commitRetryLimit(Number(e.target.value))}
                 style={{ width: 90 }} />
          <span className="muted small">printers{savingRetry ? ' · saving…' : ''}</span>
        </div>
      </FieldRow>

      <FieldRow label="Waive a printer for a part after"
                hint="When one printer fails the same part this many times, it stops getting that part, in every project. Clear it on the Printers page, or test-print it there.">
        <div className="row gap-2">
          <input className="input" type="number" min={1} max={20} step={1}
                 aria-label="Waive a printer for a part after"
                 value={waiveAfter}
                 onChange={e => setWaiveAfter(Number(e.target.value))}
                 onBlur={e => void commitWaiveAfter(Number(e.target.value))}
                 style={{ width: 90 }} />
          <span className="muted small">failures{savingWaive ? ' · saving…' : ''}</span>
        </div>
      </FieldRow>

      <FieldRow label="Flag a printer after it is waived for"
                hint="Flags a printer on the Printers page once it is waived for this many parts. 0 turns it off. A printer's own limit (Printers → the printer → Waived parts) overrides it.">
        <div className="row gap-2">
          <input className="input" type="number" min={0} max={1000} step={1}
                 aria-label="Flag a printer after it is waived for"
                 value={flagAt}
                 onChange={e => setFlagAt(Number(e.target.value))}
                 onBlur={e => void commitFlagAt(Number(e.target.value))}
                 style={{ width: 90 }} />
          <span className="muted small">parts{savingFlagAt ? ' · saving…' : ''}</span>
        </div>
      </FieldRow>

      <FieldRow label="Take a printer out of the queue after it is waived for"
                hint="A printer waived for this many parts takes no more work until its waivers are cleared. 0 turns it off. A printer's own limit (Printers → the printer → Waived parts) overrides it.">
        <div className="row gap-2">
          <input className="input" type="number" min={0} max={1000} step={1}
                 aria-label="Take a printer out of the queue after it is waived for"
                 value={stopAt}
                 onChange={e => setStopAt(Number(e.target.value))}
                 onBlur={e => void commitStopAt(Number(e.target.value))}
                 style={{ width: 90 }} />
          <span className="muted small">parts{savingStopAt ? ' · saving…' : ''}</span>
        </div>
      </FieldRow>

      <FieldRow label="A finished print cleared without results"
                hint="A plate cleared from a QR code or automation, or without answering the results dialog, gets this result. Assumed plates are labelled in History and can be corrected there.">
        <div className="row gap-2">
          <select className="select" aria-label="A finished print cleared without results" value={clearComplete}
                  onChange={e => void commitClearComplete(e.target.value === 'ask' ? 'ask' : 'assume_good')} style={{ maxWidth: 260 }}>
            <option value="assume_good">Assume every part is good</option>
            <option value="ask">Leave it for me to report</option>
          </select>
          {savingClearComplete && <span className="muted small">saving…</span>}
        </div>
      </FieldRow>

      <FieldRow label="A failed print cleared without results"
                hint="Assumed failures are printed again, but they do not count against a part or a printer's waivers (nobody said which part failed).">
        <div className="row gap-2">
          <select className="select" aria-label="A failed print cleared without results" value={clearFailed}
                  onChange={e => void commitClearFailed(e.target.value === 'ask' ? 'ask' : 'assume_failed')} style={{ maxWidth: 260 }}>
            <option value="assume_failed">Assume the whole plate failed and print it again</option>
            <option value="ask">Leave it for me to report</option>
          </select>
          {savingClearFailed && <span className="muted small">saving…</span>}
        </div>
      </FieldRow>

      <FieldRow label="Pause a printer after failed prints in a row"
                hint="Its queue is switched off and Fleet says why. Switch the queue back on to resume. 0 turns it off.">
        <div className="row gap-2">
          <input className="input" type="number" min={0} max={20} step={1}
                 aria-label="Pause a printer after failed prints in a row"
                 value={pauseAfter}
                 onChange={e => setPauseAfter(Number(e.target.value))}
                 onBlur={e => void commitPauseAfter(Number(e.target.value))}
                 style={{ width: 90 }} />
          <span className="muted small">prints{savingPauseAfter ? ' · saving…' : ''}</span>
        </div>
      </FieldRow>

      <PrinterHoldSettings />

      <PowerBudgetSettings />

      <SlicerVersionSettings />

      <FieldRow label="Pack new print groups"
                hint="When a printer picks it up: each free printer packs the fullest plate for its own bed from the parts still to print. Now, for one bed size: plates are fixed when the project is generated. Applies to new groups; change any group on its project page.">
        <div className="row gap-2">
          <select className="select" aria-label="Pack new print groups" value={strategy}
                  onChange={e => void commitStrategy(e.target.value === 'fixed' ? 'fixed' : 'pool')} style={{ maxWidth: 260 }}>
            <option value="pool">When a printer picks it up</option>
            <option value="fixed">Now, for one bed size</option>
          </select>
          {savingStrategy && <span className="muted small">saving…</span>}
        </div>
      </FieldRow>

      <FieldRow label="Display name" hint="Shown in the sidebar. Leave blank to hide it.">
        <input className="input" value={operatorName}
               onChange={e => { nameTouchedRef.current = true; setOperatorName(e.target.value); }}
               onBlur={e => void commitOperatorName(e.target.value)}
               placeholder="e.g. Workshop Lead" style={{ width: '100%' }} />
        {savingName && <span className="muted small">saving…</span>}
      </FieldRow>

      <FieldRow label="Timezone" hint="Availability schedules and priority timeblocks use this clock. Changing it restarts every schedule from now.">
        <select className="input" aria-label="Timezone" value={zone} disabled={savingZone} onChange={e => void commitZone(e.target.value)}>
          {timeZoneOptions(zone).map(z => <option key={z} value={z}>{z}</option>)}
        </select>
        {savingZone && <span className="muted small">saving…</span>}
      </FieldRow>

      <FieldRow label="Enable estimate generation"
                hint="When enabled, a test slice runs immediately after job creation to estimate print time and filament use. The gcode is discarded — only time and grams are stored.">
        <Toggle checked={estimatesEnabled} onChange={v => void commitEstimatesEnabled(v)} label="Enable estimate generation" />
      </FieldRow>

      <FieldRow label="Always use latest slicer settings"
                hint="When unchecked, cached gcode sliced with older presets or an older OrcaSlicer version is still printed and marked stale. Use this to keep a proven print unchanged after a profile/slicer update.">
        <label className="row gap-2 small" style={{ alignItems: 'center', cursor: 'pointer' }}>
          <input type="checkbox" aria-label="Always use latest slicer settings" checked={useLatestSettings}
                 onChange={e => void commitUseLatestSettings(e.target.checked)} />
          {useLatestSettings ? 'Reslice stale cached gcode' : 'Keep printing stale cached gcode (marked stale)'}
        </label>
      </FieldRow>

      <FieldRow label="OrcaSlicer profiles"
                hint="Themis caches your OrcaSlicer printer/process/filament presets. Rescan after adding or editing presets so new options appear in printer setup and new jobs.">
        <div className="row gap-2">
          <button className="btn sm" disabled={rescanning} onClick={() => void doRescan()}>
            {Icons.refresh} {rescanning ? 'Rescanning…' : 'Rescan profiles'}
          </button>
          {rescanMsg && <span className="muted small">{rescanMsg}</span>}
        </div>
      </FieldRow>

      <FieldRow
        label="Profile library"
        hint="Themis caches the full machine/process/filament catalog from Orca. Refresh fetches the latest copy from Orca. Rescan & rebuild tells Orca to re-read all profiles from disk first (needed after installing new OrcaSlicer profiles).">
        <div className="col gap-2">
          <div className="muted small" style={{ marginBottom: 2 }}>
            {catalogStatus?.laminus?.catalog_building
              ? 'Orca is building catalog…'
              : catalogStatus?.cached
              ? catalogSummary
              : 'Not yet cached'}
          </div>
          <div className="row gap-2 wrap">
            <button className="btn sm" disabled={catalogOp !== 'idle'} onClick={() => void doRefreshCatalog()}>
              {Icons.refresh} {catalogOp === 'refreshing' ? 'Refreshing…' : 'Refresh catalog'}
            </button>
            <button className="btn sm" disabled={catalogOp !== 'idle'} onClick={() => void doRescanCatalog()}>
              {Icons.refresh} {catalogOp === 'rescanning' ? 'Rescanning… (up to 60 s)' : 'Rescan & rebuild'}
            </button>
          </div>
          {catalogMsg && (
            <span className="small" style={{ color: catalogMsg.includes('failed') ? 'var(--err)' : 'var(--ok)' }}>
              {catalogMsg}
            </span>
          )}
        </div>
      </FieldRow>

    </div>
    {pendingRemap && (
      <RemapModal
        payload={pendingRemap}
        onDone={(result: ConfirmResult) => {
          setPendingRemap(null);
          const total = appliedRemapTotal(result);
          setCatalogMsg(`Remapping applied — ${total} reference${total !== 1 ? 's' : ''} updated.`);
          void doLoadCatalogStatus();
        }}
        onCancel={() => {
          setPendingRemap(null);
          setCatalogMsg('Remap cancelled — stale references unchanged.');
        }}
      />
    )}
    </>
  );
}

// =========================================================================
// About page
// =========================================================================
