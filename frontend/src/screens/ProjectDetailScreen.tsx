import { describeAsk } from '../lib/filamentAsk';
import { Fragment, useState, useEffect, useCallback, useRef } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { Icons } from '../components/icons';
import { ItemProgress } from '../components/ItemProgress';
import { PartCounts } from '../components/PartCounts';
import { partCounts, totalCounts } from '../lib/partCounts';
import { plateLabel } from '../lib/plateLabel';
import { useTopbarOverride, type Crumb } from '../components/topbarOverride';
import { PrintGroupsCard } from '../components/PrintGroupsCard';
import { StlViewer } from '../components/StlViewer';
import { FailureLogCard } from '../components/FailureLogCard';
import { ReprintDialog } from '../components/ReprintDialog';
import { PackBedNote, PrinterTargetPicker, coveredPrinterIds, splitTargets, toggleKey, useEnabledPrinters } from '../components/PrinterTargetPicker';
import { ProcessPresetPicker } from '../components/ProcessPresetPicker';
import { fmtDate, fmtDuration, fmtMoney } from '../data/helpers';
import {
  getProject, getProjectJobs, generateProject, updateProjectPart, addProjectItem, saveProjectParts, type GenerateOut,
  getProjectShare, createOrRegenerateProjectShare, revokeProjectShare,
  patchProject, type Project, type ProjectJob, type ProjectShare,
  pooledGroups, generateWarnings, generateHeadline,
} from '../api/projects';
import { PaymentsCard } from '../components/PaymentsCard';
import { LinkJobsModal } from '../components/LinkJobsModal';
import { CostsCard } from '../components/CostsCard';
import { FileDropZone } from '../components/FileDropZone';
import { customerName, listCustomers, promoteProject, NEXT_STAGE, type Customer } from '../api/customers';
import type { LibraryFile } from '../data/types';
import { asCustomerId, asProjectId, type ProjectItemId } from '../api/ids';

const STAGE_LABEL = { draft: 'Draft', planning: 'Planning', queued: 'Queued' } as const;

const STATUS_META: Record<string, { label: string; color: string }> = {
  queued:    { label: 'Queued',    color: 'var(--text-3)' },
  slicing:   { label: 'Slicing',  color: 'var(--accent)' },
  uploading: { label: 'Uploading',color: 'var(--accent)' },
  printing:  { label: 'Printing', color: 'var(--ok)' },
  paused:    { label: 'Paused',   color: 'var(--warn)' },
  blocked:   { label: 'Blocked',  color: 'var(--err)' },
  complete:  { label: 'Done',     color: 'var(--ok)' },
  cancelled: { label: 'Cancelled',color: 'var(--text-4)' },
};

export function ProjectDetailScreen() {
  const { id } = useParams<{ id: string }>();
  const projectId = id ? asProjectId(parseInt(id)) : null;
  const navigate = useNavigate();

  const [project, setProject] = useState<Project | null>(null);
  // Count what was asked for (a reload, or a save whose reply is the project): an answer older than the newest one is dropped.
  const projectReads = useRef(0);
  const jobReads = useRef(0);
  const [jobs, setJobs] = useState<ProjectJob[]>([]);
  const [linking, setLinking] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [generateError, setGenerateError] = useState('');
  const [savingParts, setSavingParts] = useState(false);
  const [previewItem, setPreviewItem] = useState<ProjectItemId | null>(null);   // one 3D preview open at a time
  const [saveParts, setSaveParts] = useState<{ saved: number } | { error: string } | null>(null);
  useEffect(() => setSaveParts(null), [projectId]);   // the note belongs to the project it was saved on
  const [generateResult, setGenerateResult] = useState<{ jobCount: number; pools: number; warnings: string[]; files: GenerateOut['files'] } | null>(null);
  const [allowCached, setAllowCached] = useState(true);
  const [showPrinterPicker, setShowPrinterPicker] = useState(false);
  const [showReprint, setShowReprint] = useState(false);
  const [eligibleKeys, setEligibleKeys] = useState<string[]>([]);       // PrinterTargetPicker selection keys (BIZ-357)
  const targetPrinters = useEnabledPrinters();
  const [processPreset, setProcessPreset] = useState<string | null>(null);
  const [share, setShare] = useState<ProjectShare | null>(null);
  const [showShare, setShowShare] = useState(false);
  const [shareBusy, setShareBusy] = useState(false);
  const [confirmAction, setConfirmAction] = useState<'regenerate' | 'revoke' | null>(null);
  const [customers, setCustomers] = useState<Customer[] | null>(null);
  const [stageError, setStageError] = useState('');

  // Loaded on first focus, not mount: a key without customers:read would otherwise get a 403
  // toast every time any project opens.
  function loadCustomers() {
    if (customers === null) listCustomers().then(setCustomers).catch(() => setCustomers([]));
  }

  async function handlePromote() {
    if (!project) return;
    const next = NEXT_STAGE[project.stage];
    if (!next) return;
    setStageError('');
    try { await promoteProject(project.id, next); reload(); }
    catch (e) { setStageError(e instanceof Error ? e.message : String(e)); }
  }

  function showSaved(p: Project) {
    projectReads.current++;
    setProject(p);
  }

  async function handleCustomerChange(value: string) {
    if (!project) return;
    setStageError('');
    try { showSaved(await patchProject(project.id, { customer_id: value ? asCustomerId(Number(value)) : null })); }
    catch (e) { setStageError(e instanceof Error ? e.message : String(e)); }
  }

  async function handlePriceVisible(visible: boolean) {
    if (!project) return;
    setStageError('');
    try { showSaved(await patchProject(project.id, { price_visible: visible })); }
    catch (e) { setStageError(e instanceof Error ? e.message : String(e)); }
  }

  const reload = useCallback(() => {
    if (!projectId) return;
    const mine = ++projectReads.current;
    const mineJobs = ++jobReads.current;
    getProject(projectId).then(p => { if (mine === projectReads.current) setProject(p); }).catch(console.error);
    getProjectJobs(projectId).then(js => { if (mineJobs === jobReads.current) setJobs(js); }).catch(console.error);
  }, [projectId]);

  useEffect(() => { reload(); }, [reload]);

  // Breadcrumbs end with the customer (linked when it's a customer account) and the project name.
  const customerCrumb: Crumb | null = !project ? null
    : project.customer_id != null && project.customer_name
      ? { label: project.customer_name, to: `/customers/${project.customer_id}` }
      : project.customer || null;
  useTopbarOverride(
    project?.name,
    project ? ['Workshop', { label: 'Projects', to: '/projects' }, ...(customerCrumb ? [customerCrumb] : [])] : undefined,
  );

  const loadShare = useCallback(() => {
    if (!projectId) return;
    getProjectShare(projectId).then(setShare).catch(console.error);
  }, [projectId]);

  function toggleShare() {
    if (!showShare) loadShare();
    setShowShare(!showShare);
  }

  async function handleCreateOrRegenerateShare() {
    if (!projectId) return;
    setShareBusy(true);
    try {
      setShare(await createOrRegenerateProjectShare(projectId));
    } finally {
      setShareBusy(false);
      setConfirmAction(null);
    }
  }

  async function handleRevokeShare() {
    if (!projectId) return;
    setShareBusy(true);
    try {
      setShare(await revokeProjectShare(projectId));
    } finally {
      setShareBusy(false);
      setConfirmAction(null);
    }
  }

  async function toggleAllocated(partId: number, allocated: boolean) {
    if (!projectId) return;
    setProject(prev => prev && {
      ...prev,
      parts: prev.parts.map(p => p.id === partId ? { ...p, allocated } : p),
    });
    try {
      await updateProjectPart(projectId, partId, { allocated });
    } catch (e) {
      console.error(e);
      reload();
    }
  }

  async function handleSaveParts() {
    if (!projectId) return;
    setSavingParts(true);
    setSaveParts(null);
    try {
      const { saved } = await saveProjectParts(projectId);
      setSaveParts({ saved });
      reload();
    } catch (e) {
      setSaveParts({ error: e instanceof Error ? e.message : String(e) });
    } finally {
      setSavingParts(false);
    }
  }

  async function handleGenerate(onlyRemaining: boolean) {
    if (!projectId) return;
    setGenerating(true);
    setGenerateError('');
    setGenerateResult(null);
    setShowPrinterPicker(false);
    try {
      const t = splitTargets(eligibleKeys);
      const result = await generateProject(projectId, t.printerIds, processPreset, { allowCached, onlyRemaining },
                                           { modelUuids: t.modelUuids, anyPrinter: t.anyPrinter });
      setGenerateResult({ jobCount: result.jobs.length, pools: pooledGroups(result), warnings: generateWarnings(result), files: result.files ?? [] });
      reload();
    } catch (e) {
      setGenerateError(e instanceof Error ? e.message : String(e));
    } finally {
      setGenerating(false);
    }
  }

  if (!project) {
    return <div style={{ padding: 24, color: 'var(--text-3)' }}>Loading…</div>;
  }

  const dueStr = fmtDate(project.due_date);
  const isOverdue = project.due_date ? new Date(project.due_date) < new Date() : false;

  // A file dropped on the page is uploaded to the library and added as an item (the Default Group, quantity 1).
  async function addDroppedFile(f: LibraryFile) {
    if (!projectId) return;
    await addProjectItem(projectId, { file_id: f.id, quantity: 1 });
    reload();
  }

  return (
    <FileDropZone onUploaded={addDroppedFile} label="Drop to upload and add to this project">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 16, maxWidth: 900 }}>

        {/* ── Header card ─────────────────────────────────────────────────── */}
        <div className="card" style={{ padding: 20 }}>
          <div style={{ display: 'flex', alignItems: 'flex-start', gap: 10, flexWrap: 'wrap' }}>
            <div className="grow min-0 project-head-text">
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <h2 style={{ margin: 0, fontSize: 18, fontWeight: 700, color: 'var(--text-1)' }}>
                  {project.name}
                </h2>
                <span style={{
                  fontSize: 11, fontWeight: 600, padding: '2px 7px', borderRadius: 10,
                  background: 'var(--bg-2)', color: 'var(--text-4)',
                }}>
                  #{project.id}
                </span>
                <span className={`tint-bg tone-text ${project.stage === 'queued' ? 'tone-ok' : 'tone-warn'}`} style={{
                  fontSize: 10, fontWeight: 600, padding: '2px 7px', borderRadius: 10,
                  textTransform: 'uppercase', letterSpacing: '0.04em',
                }}>{STAGE_LABEL[project.stage] ?? project.stage}</span>
                {project.order_type === 'customer' && (
                  <span style={{
                    fontSize: 10, fontWeight: 600, padding: '2px 7px', borderRadius: 10,
                    background: 'var(--bg-2)', color: 'var(--text-3)',
                    textTransform: 'uppercase', letterSpacing: '0.04em',
                  }}>Customer</span>
                )}
                {project.on_hold && (
                  <span className="tone-warn tint-bg tone-text" style={{ fontSize: 10, fontWeight: 600, padding: '2px 7px', borderRadius: 10, textTransform: 'uppercase', letterSpacing: '0.04em' }}>On hold</span>
                )}
                <span className={project.payment_status === 'paid' ? 'tone-ok tint-bg tone-text' : project.payment_status === 'partial' ? 'tone-warn tint-bg tone-text' : undefined} style={{
                  fontSize: 10, fontWeight: 600, padding: '2px 7px', borderRadius: 10,
                  ...(project.payment_status === 'paid' || project.payment_status === 'partial' ? {} : { background: 'var(--bg-2)', color: 'var(--text-4)' }),
                  textTransform: 'uppercase', letterSpacing: '0.04em',
                }}>
                  {project.payment_status}{project.amount_paid != null ? ` · $${project.amount_paid.toFixed(2)}` : ''}
                </span>
              </div>
              {project.customer_id != null && project.customer_name ? (
                <div style={{ fontSize: 13, marginTop: 3 }}>
                  <Link to={`/customers/${project.customer_id}`} style={{ color: 'var(--accent)', textDecoration: 'none' }}>
                    {project.customer_name}
                  </Link>
                </div>
              ) : project.customer && (
                <div style={{ fontSize: 13, color: 'var(--text-3)', marginTop: 3 }}>
                  {project.customer}
                </div>
              )}
              <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 12, color: 'var(--text-4)', marginTop: 6 }}>
                {dueStr && (
                  <span style={{ color: isOverdue ? 'var(--err)' : 'var(--text-3)' }}>
                    Due {dueStr}
                  </span>
                )}
                {project.notes && <span>{project.notes}</span>}
                {project.price != null && (
                  <span>
                    Price: {fmtMoney(project.price)}
                    {project.payment_status !== 'paid' && project.price > (project.amount_paid ?? 0) && (
                      <span className="text-warn">
                        {' '}· {fmtMoney(project.price - (project.amount_paid ?? 0))} outstanding
                      </span>
                    )}
                  </span>
                )}
                {project.filament_cost_total != null && (
                  <span>Filament cost: ${project.filament_cost_total.toFixed(2)}</span>
                )}
                {project.customer_id != null && (
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}
                         title={project.price == null ? 'Set a price first' : 'Show the price, what has been paid and the balance in the customer portal'}>
                    <input type="checkbox" checked={project.price_visible} disabled={project.price == null}
                           onChange={e => void handlePriceVisible(e.target.checked)} />
                    Show price to customer
                  </label>
                )}
                {project.quote_accepted_at && (
                  <span className="text-ok">Quote accepted {new Date(project.quote_accepted_at).toLocaleDateString()}</span>
                )}
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  Account
                  <select className="input" style={{ fontSize: 12, padding: '1px 4px' }}
                          value={project.customer_id ?? ''}
                          onFocus={loadCustomers}
                          onChange={e => void handleCustomerChange(e.target.value)}>
                    <option value="">None</option>
                    {project.customer_id != null && !customers?.some(c => c.id === project.customer_id) && (
                      <option value={project.customer_id}>{project.customer_name ?? `Customer #${project.customer_id}`}</option>
                    )}
                    {customers?.map(c => <option key={c.id} value={c.id}>{customerName(c)}{c.email ? ` (${c.email})` : ''}</option>)}
                  </select>
                </label>
                {project.source_layout_id != null && (
                  <span title={`source_app: ${project.source_app ?? '?'}`}>
                    {Icons.link}
                    {' '}Ordinus layout #{project.source_layout_id}
                    {project.source_user ? ` · ${project.source_user}` : ''}
                  </span>
                )}
              </div>
            </div>

            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              {NEXT_STAGE[project.stage] && (
                <button className="btn sm" onClick={() => void handlePromote()}>
                  Promote to {STAGE_LABEL[NEXT_STAGE[project.stage]!]}
                </button>
              )}
              <button className="btn sm" onClick={toggleShare}>
                Share
              </button>
              <button className="btn sm" onClick={() => navigate(`/projects/${project.id}/edit`)}>
                Edit
              </button>
              <button className="btn sm" onClick={() => setShowReprint(true)} disabled={project.items.length === 0}
                      title="A new project with the same parts, settings and filament">
                Reprint…
              </button>
              <button
                className="btn primary sm"
                onClick={() => { setShowPrinterPicker(v => !v); setGenerateError(''); setGenerateResult(null); }}
                disabled={generating || project.items.length === 0 || project.stage === 'draft'}
                title={project.stage === 'draft' ? 'Promote to planning before creating jobs' : undefined}
              >
                {generating ? 'Generating…' : 'Generate…'}
              </button>
            </div>
          </div>

          {stageError && (
            <div style={{ marginTop: 8, fontSize: 13, color: 'var(--err)' }}>{stageError}</div>
          )}

          {/* Progress: items done (every copy counts); estimates and actuals from the jobs */}
          {(project.items_total > 0 || project.jobs_total > 0) && (
            <div style={{ marginTop: 14 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4,
                            fontSize: 12, color: 'var(--text-3)', gap: 12 }}>
                <span style={{ flex: '1 1 200px' }}><ItemProgress p={project} large /></span>
                <span style={{ display: 'flex', flexDirection: 'column', gap: 2, alignItems: 'flex-end', fontSize: 11 }}>
                  <span style={{ color: 'var(--text-3)' }}>
                    Est. total:{' '}
                    {project.estimate_filament_grams_total != null
                      ? `${project.estimate_filament_grams_total.toFixed(1)} g`
                      : '—'}
                    {' / '}
                    {project.estimate_seconds_total != null
                      ? fmtDuration(project.estimate_seconds_total)
                      : '—'}
                  </span>
                  <span style={{ color: 'var(--text-3)' }}>
                    Est. remaining:{' '}
                    {project.estimate_filament_grams_remaining != null
                      ? `${project.estimate_filament_grams_remaining.toFixed(1)} g`
                      : '—'}
                    {' / '}
                    {project.estimate_seconds_remaining != null
                      ? fmtDuration(project.estimate_seconds_remaining)
                      : '—'}
                  </span>
                  <span style={{ color: 'var(--text-3)' }}>
                    Printed:{' '}
                    {project.actual_filament_grams != null
                      ? `${project.actual_filament_grams.toFixed(1)} g`
                      : '—'}
                    {' / '}
                    {project.actual_seconds != null
                      ? fmtDuration(project.actual_seconds)
                      : '—'}
                  </span>
                  {(project.sliced_unprinted_filament_grams != null || project.sliced_unprinted_seconds != null) && (
                    <span className="muted">
                      Sliced, not printed:{' '}
                      {project.sliced_unprinted_filament_grams != null
                        ? `${project.sliced_unprinted_filament_grams.toFixed(1)} g`
                        : '—'}
                      {' / '}
                      {project.sliced_unprinted_seconds != null
                        ? fmtDuration(project.sliced_unprinted_seconds)
                        : '—'}
                    </span>
                  )}
                </span>
              </div>
            </div>
          )}

          {showPrinterPicker && !generating && (
            <div style={{
              marginTop: 14, padding: '14px 16px',
              border: '1px solid var(--border-1)', borderRadius: 8,
              background: 'var(--bg-1)',
            }}>
              <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--text-3)',
                            textTransform: 'uppercase', letterSpacing: '0.05em', marginBottom: 10 }}>
                Eligible printers
              </div>
              <div className="tiny muted" style={{ marginBottom: 8 }}>
                For the Default Group when it has no printers of its own; groups with printers set below use those.
              </div>
              <PrinterTargetPicker printers={targetPrinters} selected={eligibleKeys} onToggle={k => setEligibleKeys(ks => toggleKey(ks, k))} />
              <PackBedNote keys={eligibleKeys} printers={targetPrinters} />
              <div style={{ marginTop: 12 }}>
                <ProcessPresetPicker printerIds={coveredPrinterIds(eligibleKeys, targetPrinters)} value={processPreset} onChange={setProcessPreset} />
              </div>
              <div className="col gap-2" style={{ marginTop: 12 }}>
                <label className="row gap-2 small" style={{ alignItems: 'center', cursor: 'pointer' }}>
                  <input type="checkbox" checked={allowCached} onChange={e => setAllowCached(e.target.checked)} />
                  Use cached slices when available
                </label>
              </div>
              <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end', marginTop: 12 }}>
                <button className="btn sm" onClick={() => setShowPrinterPicker(false)}>Cancel</button>
                {([['Generate all', false], ['Generate remaining', true]] as const).map(([text, onlyRemaining]) => (
                  <button
                    key={text}
                    className={eligibleKeys.length === 0 || !onlyRemaining ? 'btn sm' : 'btn primary sm'}
                    onClick={() => void handleGenerate(onlyRemaining)}
                    title={[
                      onlyRemaining ? 'Only copies not yet printed, queued, printing or held' : 'Every item’s full quantity',
                      ...(eligibleKeys.length === 0 ? ['No printers selected: jobs will be created but not dispatched'] : []),
                    ].join('. ')}
                  >
                    {eligibleKeys.length === 0 ? `${text} without dispatch` : text}
                  </button>
                ))}
              </div>
            </div>
          )}

          {generateResult && (
            <div style={{
              marginTop: 12, border: '1px solid var(--ok)', borderRadius: 8,
              padding: '10px 14px', background: 'oklch(55% 0.15 142 / 0.06)',
              display: 'flex', alignItems: 'center', gap: 10,
            }}>
              <span className="text-ok">{Icons.check}</span>
              <span style={{ fontSize: 13, flex: 1 }}>
                {generateHeadline(generateResult.jobCount, generateResult.pools, 'queued')}
                {generateResult.warnings.map(w => <span key={w} className="tiny" style={{ display: 'block', color: 'var(--warn)' }}>{w}</span>)}
                {generateResult.files.map(f => (f.pack_reused || f.cached_plates > 0) && (
                  <span key={f.id} className="tiny muted" data-testid="generate-cache-info" style={{ display: 'block' }}>
                    {f.original_filename}:{f.pack_reused ? ' reused previous pack' : ''}
                    {f.pack_reused && f.cached_plates > 0 ? ',' : ''}
                    {f.cached_plates > 0 ? ` ${f.cached_plates} plate${f.cached_plates === 1 ? ' has' : 's have'} cached versions` : ''}
                  </span>
                ))}
              </span>
              <button className="btn sm" onClick={() => navigate('/queue')}>View Queue</button>
            </div>
          )}
          {generateError && (
            <div className="tone-err tint" style={{ marginTop: 12, display: 'flex', alignItems: 'center', gap: 8, borderRadius: 6, padding: '10px 14px' }}>
              <span className="text-err">{Icons.alert}</span>
              <span style={{ fontSize: 13, color: 'var(--err)', flex: 1 }}>{generateError}</span>
            </div>
          )}
        </div>

        {showShare && (
          <div className="card" style={{ padding: 20 }}>
            {!share ? (
              <p style={{ color: 'var(--text-3)', margin: 0 }}>Loading…</p>
            ) : !share.enabled ? (
              <div>
                <p style={{ color: 'var(--text-3)', marginTop: 0 }}>
                  This project isn't shared. Anyone with the link can view its status - no login required.
                </p>
                <button className="btn primary sm" onClick={() => void handleCreateOrRegenerateShare()} disabled={shareBusy}>
                  {shareBusy ? 'Creating…' : 'Create share link'}
                </button>
              </div>
            ) : (
              <div>
                <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
                  <input
                    className="input"
                    readOnly
                    value={`${window.location.origin}/share/${share.token}`}
                    style={{ flex: 1 }}
                    onFocus={e => e.target.select()}
                  />
                  <button
                    className="btn sm"
                    onClick={() => void navigator.clipboard.writeText(`${window.location.origin}/share/${share.token}`)}
                  >
                    Copy
                  </button>
                </div>
                {share.created_at && (
                  <div style={{ fontSize: 12, color: 'var(--text-4)', marginBottom: 12 }}>
                    Shared since {new Date(share.created_at).toLocaleString(undefined, {
                      month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit',
                    })}
                  </div>
                )}
                {confirmAction === null ? (
                  <div style={{ display: 'flex', gap: 8 }}>
                    <button className="btn sm" onClick={() => setConfirmAction('regenerate')} disabled={shareBusy}>
                      Regenerate
                    </button>
                    <button className="btn sm" onClick={() => setConfirmAction('revoke')} disabled={shareBusy}>
                      Revoke
                    </button>
                  </div>
                ) : (
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                    <span style={{ fontSize: 13, color: 'var(--warn)' }}>
                      {confirmAction === 'regenerate'
                        ? 'This invalidates the current link. Continue?'
                        : 'This disables the current link. Continue?'}
                    </span>
                    <button
                      className="btn primary sm"
                      disabled={shareBusy}
                      onClick={() => void (confirmAction === 'regenerate' ? handleCreateOrRegenerateShare() : handleRevokeShare())}
                    >
                      Confirm
                    </button>
                    <button className="btn sm" onClick={() => setConfirmAction(null)} disabled={shareBusy}>
                      Cancel
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* ── Links ───────────────────────────────────────────────────────── */}
        {project.links && project.links.length > 0 && (
          <div className="card" style={{ padding: 20 }}>
            <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-1)', marginBottom: 10 }}>
              Links
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {project.links.map(link => (
                <div key={link.id} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span style={{ color: 'var(--text-4)', fontSize: 13 }}>{Icons.link}</span>
                  <a
                    href={link.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    style={{ fontSize: 13, color: 'var(--accent)', textDecoration: 'none' }}
                    onMouseOver={e => (e.currentTarget.style.textDecoration = 'underline')}
                    onMouseOut={e => (e.currentTarget.style.textDecoration = 'none')}
                  >
                    {link.label || link.url}
                  </a>
                  {link.label && (
                    <span style={{ fontSize: 11, color: 'var(--text-4)' }}>{link.url}</span>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}

        {/* ── Parts ───────────────────────────────────────────────────────── */}
        <div className="card" style={{ padding: 20 }}>
          <div className="row between gap-2 wrap project-parts-head">
            <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-1)' }}>
              Parts ({project.items.length})
            </div>
            {project.items.some(i => i.kind === 'stl' && i.library_part_id === null) && (
              <button className="btn sm" disabled={savingParts} onClick={() => void handleSaveParts()}>
                {savingParts ? 'Saving…' : 'Save to part library'}
              </button>
            )}
          </div>
          {saveParts && ('error' in saveParts
            ? <div role="alert" className="small text-err project-parts-note">{saveParts.error}</div>
            : <div role="status" className="small muted project-parts-note">
                Saved {saveParts.saved} {saveParts.saved === 1 ? 'part' : 'parts'} to the <Link className="part-link-to" to="/parts">part library</Link>.
              </div>)}
          {project.items.length === 0 ? (
            <div style={{ color: 'var(--text-4)', fontSize: 13 }}>
              No parts — edit the project, or drop a .3mf / .stl file on this page, to add parts.
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 0 }}>
              <div className="project-item-cols project-item-heads" style={{
                padding: '0 4px 6px',
                fontSize: 11, fontWeight: 500, color: 'var(--text-4)',
                textTransform: 'uppercase', letterSpacing: '0.05em',
              }}>
                <span>File</span><span>Filament</span><span>Qty</span><span>Pending</span><span>In progress</span><span>Done</span>
              </div>
              {project.items.map(item => (
                <Fragment key={item.id}>
                <div className="project-item-cols" data-testid="part-row" style={{
                  alignItems: 'center', padding: '7px 4px',
                  borderTop: '1px solid var(--border-1)',
                }}>
                  <span className="project-item-name" style={{ fontSize: 13, color: 'var(--text-1)' }} title={item.file_name}>
                    <Link className="part-link-to project-item-link" to={`/files?file=${item.file_id}`}>
                      {item.part_name ? <>{item.part_name} <span className="muted">· {item.file_name}</span></> : item.file_name}
                    </Link>
                    {item.kind === 'stl' && (
                      <button className="btn ghost sm project-item-view" aria-expanded={previewItem === item.id}
                              aria-label={`3D preview of ${item.file_name}`}
                              onClick={() => setPreviewItem(v => v === item.id ? null : item.id)}>
                        {previewItem === item.id ? 'Hide' : '3D'}
                      </button>
                    )}
                  </span>
                  <span className="project-item-filament" style={{ fontSize: 12, color: 'var(--text-3)' }}>{describeAsk(item)}</span>
                  <PartCounts counts={partCounts(item)} failed={item.quantity_failed} held={item.quantity_held} />
                </div>
                {previewItem === item.id && (
                  <div className="project-item-preview">
                    <StlViewer fileId={item.file_id} name={item.file_name} />
                  </div>
                )}
                </Fragment>
              ))}
              {project.items.length > 1 && (
                <div className="project-item-cols" data-testid="part-total" style={{
                  alignItems: 'center', padding: '7px 4px', fontWeight: 600,
                  borderTop: '1px solid var(--border-2)',
                }}>
                  <span className="project-item-name" style={{ fontSize: 13 }}>Total</span>
                  <span className="project-item-filament" />
                  <PartCounts counts={totalCounts(project.items)} />
                </div>
              )}
            </div>
          )}
        </div>

        {/* ── Print groups (BIZ-360) ─────────────────────────────────────── */}
        <PrintGroupsCard projectId={project.id} items={project.items} onChanged={reload} />

        {/* ── Failures (BIZ-364) ─────────────────────────────────────────── */}
        <FailureLogCard projectId={project.id} items={project.items} onChanged={reload} />

        {/* ── Payments ───────────────────────────────────────────────────── */}
        <PaymentsCard projectId={project.id} price={project.price} onChanged={reload} />

        {/* ── Expenses (filament + machine + labour + parts) ─────────────── */}
        {project.costs && <CostsCard projectId={project.id} costs={project.costs} onChanged={reload} />}

        {/* ── Non-printed parts ──────────────────────────────────────────── */}
        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-1)', marginBottom: 12 }}>
            Non-printed parts ({project.parts.length})
          </div>
          {project.parts.length === 0 ? (
            <div style={{ color: 'var(--text-4)', fontSize: 13 }}>
              No non-printed parts — edit the project to add hardware (magnets, screws, etc).
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 0 }}>
              <div style={{
                display: 'grid', gridTemplateColumns: '1fr 60px 90px',
                gap: 8, padding: '0 4px 6px',
                fontSize: 11, fontWeight: 500, color: 'var(--text-4)',
                textTransform: 'uppercase', letterSpacing: '0.05em',
              }}>
                <span>Part</span><span>Qty</span><span>Allocated</span>
              </div>
              {project.parts.map(part => (
                <div key={part.id} style={{
                  display: 'grid', gridTemplateColumns: '1fr 60px 90px',
                  gap: 8, alignItems: 'center', padding: '7px 4px',
                  borderTop: '1px solid var(--border-1)',
                }}>
                  <span style={{
                    fontSize: 13, overflow: 'hidden', textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap', color: 'var(--text-1)',
                  }} title={part.name}>
                    {part.name}{part.needs_file && <span className="muted"> · printed part, no file when added</span>}
                  </span>
                  <span style={{ fontSize: 13, color: 'var(--text-1)' }}>×{part.quantity}</span>
                  <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={part.allocated}
                      onChange={e => void toggleAllocated(part.id, e.target.checked)}
                    />
                    <span style={{ fontSize: 12, color: part.allocated ? 'var(--ok)' : 'var(--text-4)' }}>
                      {part.allocated ? 'Yes' : 'No'}
                    </span>
                  </label>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* ── Jobs ────────────────────────────────────────────────────────── */}
        <div className="card" style={{ padding: 20 }}>
          <div className="row between" style={{ alignItems: 'center', marginBottom: 12 }}>
            <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--text-1)' }}>
              Jobs ({jobs.length})
            </div>
            <div className="row gap-2">
              <button
                className="btn sm"
                onClick={() => setLinking(true)}
                disabled={project.stage === 'draft'}
                title={project.stage === 'draft' ? 'Promote to planning before adding jobs' : undefined}
              >
                Link existing job
              </button>
              <button
                className="btn sm"
                onClick={() => navigate(`/queue/new?project=${project.id}`)}
                disabled={project.stage === 'draft'}
                title={project.stage === 'draft' ? 'Promote to planning before adding jobs' : undefined}
              >
                {Icons.plus} Add job
              </button>
            </div>
          </div>
          {jobs.length === 0 ? (
            <div style={{ color: 'var(--text-4)', fontSize: 13 }}>
              No jobs yet — click Generate to create print jobs, or add or link one by hand.
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 0 }}>
              <div style={{
                display: 'grid', gridTemplateColumns: '44px 1fr 90px 70px 72px',
                gap: 8, padding: '0 4px 6px',
                fontSize: 11, fontWeight: 500, color: 'var(--text-4)',
                textTransform: 'uppercase', letterSpacing: '0.05em',
              }}>
                <span>#</span><span>File</span><span>Status</span><span>Parts</span><span />
              </div>
              {jobs.map(job => {
                const st = STATUS_META[job.status] ?? { label: job.status, color: 'var(--text-3)' };
                // The queue engine starts a project's jobs only once the project itself is Queued.
                const held = project.stage !== 'queued' && (job.status === 'queued' || job.status === 'blocked');
                return (
                  <div key={job.id} style={{
                    display: 'grid', gridTemplateColumns: '44px 1fr 90px 70px 72px',
                    gap: 8, alignItems: 'center', padding: '8px 4px',
                    borderTop: '1px solid var(--border-1)',
                  }}>
                    <span style={{ fontSize: 12, color: 'var(--text-4)' }}>#{job.id}</span>
                    <span style={{
                      fontSize: 13, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
                      color: 'var(--text-1)',
                    }} title={job.file_name ?? undefined}>
                      {plateLabel(job)}
                      {' '}<span style={{ fontSize: 11, color: 'var(--text-4)' }}>{job.file_name ?? '—'}</span>
                    </span>
                    <span style={{ fontSize: 12, fontWeight: 500, color: st.color }}
                          title={held ? `Held until ${project.name} is moved to Queued` : undefined}>
                      {st.label}{held ? ' · held' : ''}
                    </span>
                    <span style={{ fontSize: 12, color: 'var(--text-3)' }}>
                      {job.total_parts > 0 ? `${job.total_parts}` : '—'}
                    </span>
                    <button
                      className="btn ghost sm"
                      style={{ fontSize: 11 }}
                      onClick={() => navigate(`/jobs/${job.id}`)}
                    >
                      Details
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {linking && (
          <LinkJobsModal
            projectId={project.id}
            projectName={project.name}
            projectStage={project.stage}
            onClose={() => setLinking(false)}
            onLinked={reload}
          />
        )}
        {showReprint && (
          <ReprintDialog projectId={project.id} projectName={project.name} onClose={() => setShowReprint(false)} />
        )}
      </div>
    </FileDropZone>
  );
}
