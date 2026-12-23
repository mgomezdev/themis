// Bringing a library part into a project: which file prints each part, asked only where the library doesn't already say.
import { useEffect, useRef, useState } from 'react';
import { canChoose, mustChoose, picksFor, type PartPick } from '../../lib/partLibrary';
import type { PartContents } from '../../api/parts';
import type { FileId, PartId } from '../../api/ids';

export function PartFileChooser({ contents, onPick, onCancel }: {
  contents: PartContents; onPick: (picks: PartPick[]) => void; onCancel: () => void;
}) {
  const [chosen, setChosen] = useState<ReadonlyMap<PartId, FileId>>(new Map());
  // it takes the place of a list the person has scrolled down in
  const top = useRef<HTMLDivElement>(null);
  useEffect(() => { top.current?.scrollIntoView?.({ block: 'start' }); }, []);
  const asked = contents.lines.filter(canChoose);
  const open = asked.filter(l => mustChoose(l) && !chosen.has(l.part_id));
  return (
    <div ref={top} className="card col gap-3 builder-file-selection" role="group" aria-label={`Files for ${contents.name}`}>
      <strong className="builder-item-name">{contents.name}</strong>
      <span className="small muted">Choose which file to print {asked.length === 1 ? asked[0]!.name : 'each part'} from.</span>
      {asked.map(line => (
        <fieldset key={line.part_id} className="part-choice">
          <legend className="small fw-500">{line.name}</legend>
          {line.files.map(f => (
            <label key={f.file_id} className="row gap-2 small part-choice-file">
              <input type="radio" name={`part-file-${line.part_id}`} disabled={!f.usable}
                     checked={(chosen.get(line.part_id) ?? line.file_id) === f.file_id}
                     onChange={() => setChosen(new Map(chosen).set(line.part_id, f.file_id))} />
              <span className="col min-0">
                <span className="builder-item-name">{f.filename}{f.is_default && <span className="muted"> (default)</span>}</span>
                <span className="tiny muted builder-item-name">
                  {f.usable ? [f.folder || '/', f.items.map(i => i.label).filter(Boolean).join(', ')].filter(Boolean).join(' · ') : 'Missing on disk'}
                </span>
              </span>
            </label>
          ))}
        </fieldset>
      ))}
      <div className="row gap-2 wrap">
        <button className="btn" disabled={open.length > 0} onClick={() => onPick(picksFor(contents.lines, chosen))}>Add to project</button>
        <button className="btn ghost" onClick={onCancel}>Back to parts</button>
      </div>
    </div>
  );
}
