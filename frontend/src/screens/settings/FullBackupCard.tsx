// Settings → Fleet backup: the full backup of the whole install (BIZ-415) — download one archive, schedule backups to a
// folder with a retention count, and stage a backup to restore on the next start.
import React, { useCallback, useEffect, useState } from 'react';
import {
  cancelRestore, downloadFullBackup, getBackups, runBackupNow, saveBackupConfig, stageRestore,
  type BackupConfigUpdate, type Backups,
} from '../../api/settings';
import { FieldRow, Toggle } from '../../components/settingsUi';

const MB = 1024 * 1024;

function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export function FullBackupCard() {
  const [data, setData] = useState<Backups | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const fileRef = React.useRef<HTMLInputElement>(null);

  const load = useCallback(() => { getBackups().then(setData).catch((e: unknown) => setError(errText(e))); }, []);
  useEffect(load, [load]);
  if (data === null) return error ? <div className="small text-err">{error}</div> : null;

  async function act(label: string, fn: () => Promise<unknown>, done?: string) {
    setBusy(label);
    setError(null);
    setNotice(null);
    try {
      await fn();
      if (done) setNotice(done);
      load();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(null);
    }
  }

  const save = (patch: BackupConfigUpdate) => void act('save', () => saveBackupConfig(patch));

  async function onRestoreFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    await act('restore', () => stageRestore(file), 'Backup checked and staged: restart Themis to restore it.');
    if (fileRef.current) fileRef.current.value = '';
  }

  return (
    <div className="card" style={{ padding: 28 }} data-testid="full-backup">
      <div style={{ fontSize: 15, fontWeight: 500, marginBottom: 4 }}>Full backup &amp; restore</div>
      <div className="small muted" style={{ marginBottom: 16 }}>
        Everything — jobs, projects, customers, inventory, maintenance, settings, plugins and library files — in one archive,
        so a rebuilt host comes back whole.
      </div>

      <FieldRow label="Include library files" hint="Leave them out for a small archive of everything else.">
        <Toggle checked={data.include_library} label="Include library files" onChange={v => save({ include_library: v })} />
      </FieldRow>
      {data.include_library && (
        <FieldRow label="Skip library files over" hint="Large models and gcode are left out of the archive. 0 keeps every file.">
          <div className="row gap-2">
            <input className="input" type="number" min={0} step={1} style={{ width: 90 }} aria-label="Skip library files over"
                   key={data.max_file_mb} defaultValue={data.max_file_mb}
                   onBlur={e => { const v = Math.max(0, Math.round(Number(e.target.value)) || 0); if (v !== data.max_file_mb) save({ max_file_mb: v }); }} />
            <span className="muted small">MB</span>
          </div>
        </FieldRow>
      )}
      <FieldRow label="Include credentials"
                hint="Printer access codes, plugin secrets and webhook secrets. Off: they are left out and re-entered after a restore, and the archive is safe to store anywhere.">
        <Toggle checked={data.include_credentials} label="Include credentials" onChange={v => save({ include_credentials: v })} />
      </FieldRow>
      <FieldRow label="Download a backup" hint="With the options above.">
        <button className="btn primary sm" disabled={busy !== null} style={{ width: 'fit-content' }}
                onClick={() => void act('download', () => downloadFullBackup({
                  includeLibrary: data.include_library, includeCredentials: data.include_credentials, maxFileMb: data.max_file_mb }))}>
          {busy === 'download' ? 'Preparing…' : 'Download full backup'}
        </button>
      </FieldRow>

      <FieldRow label="Scheduled backups" hint={`Into ${data.effective_folder}.`}>
        <Toggle checked={data.enabled} label="Scheduled backups" onChange={v => save({ enabled: v })} />
      </FieldRow>
      {data.enabled && (
        <>
          <FieldRow label="Every" hint="Hours between backups.">
            <input className="input" type="number" min={1} style={{ width: 90 }} aria-label="Backup every"
                   key={`i${data.interval_hours}`} defaultValue={data.interval_hours}
                   onBlur={e => { const v = Math.max(1, Math.round(Number(e.target.value)) || 1); if (v !== data.interval_hours) save({ interval_hours: v }); }} />
          </FieldRow>
          <FieldRow label="Keep" hint="The newest backups kept; older ones are deleted.">
            <input className="input" type="number" min={1} style={{ width: 90 }} aria-label="Backups to keep"
                   key={`k${data.keep}`} defaultValue={data.keep}
                   onBlur={e => { const v = Math.max(1, Math.round(Number(e.target.value)) || 1); if (v !== data.keep) save({ keep: v }); }} />
          </FieldRow>
          <FieldRow label="Folder" hint="An absolute path on the Themis host. Blank = the default folder in the data directory.">
            <input className="input" style={{ maxWidth: 320 }} aria-label="Backup folder" placeholder="Default"
                   key={`f${data.folder ?? ''}`} defaultValue={data.folder ?? ''}
                   onBlur={e => { const v = e.target.value.trim(); if (v !== (data.folder ?? '')) save({ folder: v }); }} />
          </FieldRow>
        </>
      )}
      <div className="row gap-2" style={{ alignItems: 'center', margin: '8px 0 16px' }}>
        <button className="btn sm" disabled={busy !== null} onClick={() => void act('run', runBackupNow, 'Backup written.')}>
          {busy === 'run' ? 'Backing up…' : 'Back up now'}
        </button>
        <span className="tiny muted">
          {data.last_run_at ? `Last run ${new Date(data.last_run_at).toLocaleString()}` : 'Never run'}
          {data.last_error ? ` — failed: ${data.last_error}` : ''}
        </span>
      </div>
      {data.backups.length > 0 && (
        <div className="col gap-1" style={{ marginBottom: 16 }}>
          {data.backups.map(b => (
            <div key={b.name} className="row between small"><span className="mono">{b.name}</span><span className="muted">{(b.size / MB).toFixed(1)} MB</span></div>
          ))}
        </div>
      )}

      <FieldRow label="Restore a backup"
                hint="The archive is checked now and restored when Themis next starts: the current database is kept aside, and an older backup is upgraded to this version.">
        <div className="col gap-2">
          <input ref={fileRef} type="file" accept=".zip,application/zip" aria-label="Restore a backup" disabled={busy !== null}
                 onChange={e => void onRestoreFile(e)} />
          {data.pending_restore && (
            <div className="row gap-2 small" style={{ alignItems: 'center' }} data-testid="pending-restore">
              <span>Restore pending (backup from {new Date(data.pending_restore.created_at).toLocaleString()}): restart Themis to apply.</span>
              <button className="btn ghost sm" disabled={busy !== null} onClick={() => void act('cancel', cancelRestore)}>Cancel</button>
            </div>
          )}
        </div>
      </FieldRow>
      {notice && <div className="small" style={{ color: 'var(--ok)' }}>{notice}</div>}
      {error && <div className="small text-err">{error}</div>}
    </div>
  );
}
