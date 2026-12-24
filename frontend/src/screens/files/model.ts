// Files: constants and small rules shared by the screen and its panels.
import type { FolderNode } from '../../data/types';

export const JOB_UPLOADS = 'Job Uploads';

/** What still sits in a folder, as text; '' when it is empty (only an empty folder can be deleted). */
export function folderContents(node: FolderNode): string {
  const folders = Object.keys(node.children).length;
  return [
    node.count > 0 ? `${node.count} file${node.count === 1 ? '' : 's'}` : '',
    folders > 0 ? `${folders} subfolder${folders === 1 ? '' : 's'}` : '',
    node.others > 0 ? `${node.others} file${node.others === 1 ? '' : 's'} on the disk that Themis doesn't list` : '',
  ].filter(Boolean).join(' and ');
}

/** The library root and Job Uploads (where job files land) stay. */
export const canDeleteFolder = (path: string) => path !== '' && path !== '/' && path !== `/${JOB_UPLOADS}`;

export type FilesView = 'grid' | 'list';
const VIEW_KEY = 'themis-files-view';

export function loadFilesView(): FilesView {
  try { return localStorage.getItem(VIEW_KEY) === 'list' ? 'list' : 'grid'; } catch { return 'grid'; }
}
export function saveFilesView(view: FilesView) {
  try { localStorage.setItem(VIEW_KEY, view); } catch { /* storage unavailable: just don't remember */ }
}
