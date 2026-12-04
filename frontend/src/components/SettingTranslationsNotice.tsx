import type { SettingTranslation } from '../api/laminus';

const VERB: Record<string, string> = { rename: 'renamed', map: 'remapped', clamp: 'clamped', drop: 'dropped' };

/** BIZ-385: the settings this 3MF changed that the slicing provider rewrites before slicing (Settings -> Laminus ->
 *  Setting translations), so nothing about the file's settings changes silently. */
export function SettingTranslationsNotice({ translations }: { translations: SettingTranslation[] }) {
  return (
    <div className="card" role="note" aria-label="Setting translations" style={{ padding: 12, background: 'var(--bg-2)' }}>
      <div className="small fw-500">Some of this file's settings are adjusted for OrcaSlicer</div>
      <ul className="tiny" style={{ margin: '6px 0 0', paddingLeft: 18 }}>
        {translations.map(t => (
          <li key={`${t.key}-${t.action}`}>
            <code>{t.key}</code> {VERB[t.action] ?? t.action}:{' '}
            {t.action === 'drop'
              ? <>“{t.from}” is not sent to the slicer</>
              : t.action === 'rename'
                ? <>sent as <code>{t.to_key}</code> = “{t.to}”</>
                : <>“{t.from}” → “{t.to}”</>}
          </li>
        ))}
      </ul>
    </div>
  );
}
