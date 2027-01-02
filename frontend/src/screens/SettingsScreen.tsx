import React from 'react';
import { CostSettings } from '../components/CostSettings';
import { useLocation, useNavigate } from 'react-router-dom';
import { Icons } from '../components/icons';
import { PageHeader } from '../components/settingsUi';
import { PrinterModelsPanel } from './PrinterModelsPanel';
import { FilamentInventoryPage } from './FilamentInventoryPage';
import { PluginsPage } from './PluginsPage';
import { CapabilitiesPage } from './CapabilitiesPage';
import { navigablePlugins, usePlugins } from '../api/plugins';
import { TagsPage } from './settings/TagsPage';
import { PrintDefaultsPage } from './settings/PrintDefaultsPage';
import { TimeblocksPage } from './settings/TimeblocksPage';
import { SchedulesPage } from './settings/SchedulesPage';
import { AboutPage } from './settings/AboutPage';
import { FleetBackupPage } from './settings/FleetBackupPage';
import { WebhookPage } from './settings/WebhookPage';
import { MaintenancePage } from './settings/MaintenancePage';
import { ApiKeysPage } from './settings/ApiKeysPage';
import { AdminAccountPage } from './settings/AdminAccountPage';
import { SETTINGS_NAV, SETTINGS_PAGES, type SettingsPageId } from '../components/settingsNav';
import { SettingsIcons } from './settings/icons';
import { useMediaQuery } from '../components/useMediaQuery';

// =========================================================================
// Local icons not in the main Icons set
// =========================================================================

function PrinterModelsPage() {
  return (
    <div className="col gap-4">
      <PageHeader title="Printer models" sub="Only enabled models are offered when adding a printer or choosing which machines a G-code file fits." />
      <PrinterModelsPanel />
    </div>
  );
}

const PAGE_ICONS: Record<SettingsPageId, React.ReactElement> = {
  tags: SettingsIcons.tag, print: Icons.printer, schedules: Icons.printer, timeblocks: Icons.printer, costs: Icons.layers,
  'printer-models': Icons.printer, maintenance: SettingsIcons.maintenance, inventory: SettingsIcons.inventory, plugins: Icons.layers,
  capabilities: Icons.layers, webhook: SettingsIcons.webhook, 'fleet-backup': SettingsIcons.backup, 'api-keys': SettingsIcons.apikey,
  'admin-account': SettingsIcons.apikey, about: SettingsIcons.info,
};

function pageFromPath(pathname: string): SettingsPageId {
  const seg = pathname.replace(/^\/settings\/?/, '').split('/')[0]!;
  return SETTINGS_PAGES.find(p => p.id === seg)?.id ?? 'tags';
}

export function SettingsScreen() {
  const location = useLocation();
  const navigate = useNavigate();
  const activePage = pageFromPath(location.pathname);
  const setActivePage = (id: SettingsPageId) => navigate(`/settings/${id}`);
  const { plugins } = usePlugins();
  const phone = useMediaQuery('(max-width: 600px)');
  // A plugin that asks for its own page gets a sidebar entry only while it is installed, running and enabled.
  const pluginPages = navigablePlugins(plugins).filter(p => p.ui.nav_placement === 'settings');

  const sections = SETTINGS_NAV.map(s => ({ ...s, items: s.items.map(i => ({ ...i, icon: PAGE_ICONS[i.id] })) }));

  return (
    <div>
      {phone && <label className="settings-mobile-picker">
        <span className="label">Settings section</span>
        <select className="select" value={`/settings/${activePage}`} onChange={e => navigate(e.target.value)}>
          {pluginPages.map(p => (
            <option key={p.id} value={`/plugins/${p.id}`}>{p.ui.nav_label}</option>
          ))}
          {sections.flatMap(s => s.items).map(item => (
            <option key={item.id} value={`/settings/${item.id}`}>{item.label}</option>
          ))}
        </select>
      </label>}
      {/* mobile tab bar */}
      {!phone && <nav className="settings-tabs" style={{ gap: 4, overflowX: 'auto', paddingBottom: 12, marginBottom: 8 }}>
        {pluginPages.map(p => (
          <button key={p.id} onClick={() => navigate(`/plugins/${p.id}`)} className="settings-tab nowrap">
            {p.ui.nav_label}
          </button>
        ))}
        {sections.flatMap(s => s.items).map(item => (
          <button key={item.id}
                  onClick={() => setActivePage(item.id)}
                  className={`settings-tab ${activePage === item.id ? 'active' : ''}`}
                  style={{ whiteSpace: 'nowrap' }}>
            {item.label}
          </button>
        ))}
      </nav>}

      {/* page content */}
      {activePage === 'tags'              && <TagsPage />}
      {activePage === 'print'             && <PrintDefaultsPage />}
      {activePage === 'schedules'         && <SchedulesPage />}
      {activePage === 'timeblocks'        && <TimeblocksPage />}
      {activePage === 'costs'             && <CostSettings />}
      {activePage === 'printer-models'    && <PrinterModelsPage />}
      {activePage === 'maintenance'        && <MaintenancePage />}
      {activePage === 'inventory'         && <FilamentInventoryPage />}
      {activePage === 'plugins'           && <PluginsPage />}
      {activePage === 'capabilities'      && <CapabilitiesPage />}
      {activePage === 'webhook'           && <WebhookPage />}
      {activePage === 'fleet-backup'      && <FleetBackupPage />}
      {activePage === 'api-keys'          && <ApiKeysPage />}
      {activePage === 'admin-account'     && <AdminAccountPage />}
      {activePage === 'about'             && <AboutPage />}
    </div>
  );
}
