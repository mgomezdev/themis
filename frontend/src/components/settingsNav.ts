// The Settings pages, listed once for the sidebar's sub-menu and the Settings screen's own menus.

export interface SettingsNavItem { id: SettingsPageId; label: string; sub: string }
export interface SettingsNavSection { label: string; items: SettingsNavItem[] }

export type SettingsPageId = 'tags' | 'print' | 'schedules' | 'timeblocks' | 'costs' | 'printer-models' | 'maintenance' | 'inventory'
  | 'plugins' | 'capabilities' | 'webhook' | 'fleet-backup' | 'api-keys' | 'admin-account' | 'about';

export const SETTINGS_NAV: SettingsNavSection[] = [
  { label: 'Workshop', items: [
    { id: 'tags',           label: 'Tags',                   sub: 'Manage labels across files & jobs' },
    { id: 'print',          label: 'Print defaults',         sub: 'Queue interval & profile rescan' },
    { id: 'schedules',      label: 'Availability schedules', sub: 'When printers take queue work' },
    { id: 'timeblocks',     label: 'Priority timeblocks',    sub: 'Long jobs first when nobody is around' },
    { id: 'costs',          label: 'Costs',                  sub: 'Machine & labour rates' },
    { id: 'printer-models', label: 'Printer models',         sub: 'Which models appear when adding a printer' },
    { id: 'maintenance',    label: 'Maintenance',            sub: 'Recurring printer upkeep & schedules' },
  ] },
  { label: 'Integrations', items: [
    { id: 'inventory',    label: 'Filament inventory', sub: 'Provider, deduction & low-stock alerts' },
    { id: 'plugins',      label: 'Plugins',            sub: 'Installed plugins & their settings' },
    { id: 'capabilities', label: 'Capabilities',       sub: 'Which plugin serves each capability' },
    { id: 'webhook',      label: 'Webhooks',           sub: 'Job state notifications' },
  ] },
  { label: 'Data', items: [
    { id: 'fleet-backup', label: 'Fleet backup', sub: 'Export & import printer configs' },
  ] },
  { label: 'Security', items: [
    { id: 'api-keys',      label: 'API Keys',      sub: 'Manage app access & scopes' },
    { id: 'admin-account', label: 'Admin account', sub: 'Password, local sign-in, recovery' },
  ] },
  { label: 'System', items: [
    { id: 'about', label: 'About', sub: 'Version' },
  ] },
];

export const SETTINGS_PAGES: SettingsNavItem[] = SETTINGS_NAV.flatMap(s => s.items);
