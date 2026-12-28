import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import type { Crumb } from './topbarOverride';
import { Icons } from './icons';

interface TopbarProps {
  title: string;
  crumbs?: Crumb[];
  actions?: ReactNode;
  onSearch?: () => void;
}

export function Topbar({ title, crumbs = [], actions, onSearch }: TopbarProps) {
  return (
    <div className="topbar">
      <div className="row gap-2" style={{ alignItems: 'center', minWidth: 0 }}>
        {crumbs.map((c, i) => typeof c === 'string'
          ? <span key={i} className="crumb">{c}</span>
          : <Link key={i} to={c.to} className="crumb">{c.label}</Link>)}
        <h1 style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{title}</h1>
      </div>
      <div className="spacer" />
      {onSearch && (
        <button className="btn ghost icon" aria-label="Search" title="Search (Ctrl+K)" onClick={onSearch}>
          {Icons.search}
        </button>
      )}
      {actions}
    </div>
  );
}
