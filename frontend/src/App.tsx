import React, { Suspense, useMemo, useState, useEffect } from 'react';
import { BrowserRouter, Routes, Route, Navigate, useLocation, useNavigate, useParams } from 'react-router-dom';
import { Sidebar } from './components/Sidebar';
import { Topbar } from './components/Topbar';
import { TopbarOverrideContext, type Crumb, type TopbarOverride } from './components/topbarOverride';
import { Icons } from './components/icons';
import { Empty, ResyncButton } from './components/ui';
import { SearchModal } from './components/SearchModal';
import { useQueue, useQueueConfig } from './api/queue';
import { useFleetData } from './api/fleet';
import { AuthGate } from './auth/AuthGate';
import { useLaminusStatus } from './api/orca';
import { parsePositiveId } from './api/ids';
import { getSession, type Role } from './auth/session';
import { CAP, useInventory } from './api/inventory';
import { InventoryBanner } from './components/InventoryBanner';
import { PluginRedirects } from './plugins/PluginRedirects';

import { QueueScreen }     from './screens/QueueScreen';
// Every screen but the queue (the landing page) is its own chunk, loaded on first visit.
function lazyScreen<M, K extends keyof M>(load: () => Promise<M>, key: K) {
  return React.lazy(async () => ({ default: (await load())[key] as React.ComponentType }));
}
const CustomerPortal = lazyScreen(() => import('./screens/CustomerPortal'), 'CustomerPortal');
const PluginPage = lazyScreen(() => import('./screens/PluginPage'), 'PluginPage');
const FilamentLibraryScreen = lazyScreen(() => import('./screens/FilamentLibraryScreen'), 'FilamentLibraryScreen');
const FleetScreen = lazyScreen(() => import('./screens/FleetScreen'), 'FleetScreen');
const PrinterConsoleScreen = lazyScreen(() => import('./screens/PrinterConsoleScreen'), 'PrinterConsoleScreen');
const OrdersScreen = lazyScreen(() => import('./screens/OrdersScreen'), 'OrdersScreen');
const NewJobScreen = lazyScreen(() => import('./screens/NewJobScreen'), 'NewJobScreen');
const NewOrderScreen = lazyScreen(() => import('./screens/NewOrderScreen'), 'NewOrderScreen');
const JobDetailScreen = lazyScreen(() => import('./screens/JobDetailScreen'), 'JobDetailScreen');
const EditJobScreen = lazyScreen(() => import('./screens/EditJobScreen'), 'EditJobScreen');
const FilesScreen = lazyScreen(() => import('./screens/FilesScreen'), 'FilesScreen');
const PartsScreen = lazyScreen(() => import('./screens/PartsScreen'), 'PartsScreen');
const PartDetailScreen = lazyScreen(() => import('./screens/PartDetailScreen'), 'PartDetailScreen');
const PrinterFilesScreen = lazyScreen(() => import('./screens/PrinterFilesScreen'), 'PrinterFilesScreen');
const RecordingsScreen = lazyScreen(() => import('./screens/RecordingsScreen'), 'RecordingsScreen');
const AlarmsScreen = lazyScreen(() => import('./screens/AlarmsScreen'), 'AlarmsScreen');
const CameraWallScreen = lazyScreen(() => import('./screens/CameraWallScreen'), 'CameraWallScreen');
const SettingsScreen = lazyScreen(() => import('./screens/SettingsScreen'), 'SettingsScreen');
const ProjectsScreen = lazyScreen(() => import('./screens/ProjectsScreen'), 'ProjectsScreen');
const ProjectBuilderScreen = lazyScreen(() => import('./screens/ProjectBuilderScreen'), 'ProjectBuilderScreen');
const ProjectDetailScreen = lazyScreen(() => import('./screens/ProjectDetailScreen'), 'ProjectDetailScreen');
const HistoryScreen = lazyScreen(() => import('./screens/HistoryScreen'), 'HistoryScreen');
const AnalyticsScreen = lazyScreen(() => import('./screens/AnalyticsScreen'), 'AnalyticsScreen');
const SharedProjectScreen = lazyScreen(() => import('./screens/SharedProjectScreen'), 'SharedProjectScreen');
const CustomersScreen = lazyScreen(() => import('./screens/CustomersScreen'), 'CustomersScreen');
const CustomerDetailScreen = lazyScreen(() => import('./screens/CustomerDetailScreen'), 'CustomerDetailScreen');

import { useAlarmSummary }      from './api/alarms';
import { LibrarySourceBubbles } from './components/LibrarySourceChips';

function ScreenLoading() {
  return <div className="muted small list-loading" role="status">Loading…</div>;
}

/** A screen about one row (`:id`). An id that isn't one says so instead of loading forever, and another id is a fresh screen: nothing
 *  typed, loaded or still on its way for the last one can show under the next. `keep` leaves the screen's state alone across ids (the
 *  Builder moves from /projects/new to the project it just created). */
function ById({ keep = false, children }: { keep?: boolean; children: React.ReactNode }) {
  const { id } = useParams();
  if (id !== undefined && parsePositiveId(id) === null) {
    return <Empty title="Nothing here" sub="This address doesn't lead to anything. Pick it from its list instead." icon={Icons.search} />;
  }
  return <React.Fragment key={keep ? undefined : id}>{children}</React.Fragment>;
}

type SvcStatus = 'up' | 'down' | 'unconfigured';

function ServiceBubble({ name, status }: { name: string; status: SvcStatus }) {
  const dot = status === 'up' ? 'var(--ok)' : status === 'down' ? 'var(--err)' : 'var(--idle)';
  return (
    <span className="service-bubble">
      <span className="service-dot" style={{ background: dot }} />
      {name}
    </span>
  );
}

function useServicesHealth(): { laminusStatus: SvcStatus } {
  const { data, failed } = useLaminusStatus();
  if (failed) return { laminusStatus: 'down' };
  if (!data?.laminus_configured) return { laminusStatus: 'unconfigured' };
  return { laminusStatus: data.laminus !== null ? 'up' : 'down' };
}

const BOTTOM_NAV_ITEMS = [
  { to: '/queue',    label: 'Queue',    icon: 'queue'    },
  { to: '/fleet',    label: 'Fleet',    icon: 'fleet'    },
  { to: '/projects', label: 'Projects', icon: 'layers'   },
  { to: '/settings', label: 'Settings', icon: 'settings' },
] as const;

// Destinations the four-slot bar has no room for; reachable from its "More" sheet.
const MORE_NAV_ITEMS = [
  { to: '/customers', label: 'Customers', icon: 'user'  },
  { to: '/files',     label: 'Files',     icon: 'files' },
  { to: '/parts',     label: 'Parts',     icon: 'cube' },
  { to: '/printer-files', label: 'Printer files', icon: 'printer' },
  { to: '/recordings', label: 'Recordings', icon: 'film' },
  { to: '/wall',      label: 'Camera wall', icon: 'camera' },
  { to: '/alarms',    label: 'Alarms',    icon: 'alert' },
  { to: '/history',   label: 'History',   icon: 'clock' },
  { to: '/analytics', label: 'Analytics', icon: 'chart' },
] as const;

function BottomNav({ queueCounts }: { queueCounts: { active: number; pending: number; blocked: number } }) {
  const location = useLocation();
  const [moreOpen, setMoreOpen] = useState(false);
  useEffect(() => setMoreOpen(false), [location.pathname]);
  const navigate = useNavigate();
  const path = '/' + location.pathname.split('/').filter(Boolean)[0];
  const total = queueCounts.active + queueCounts.pending + queueCounts.blocked;
  const inventory = useInventory();
  const moreItems = inventory.has(CAP.MANAGE_MATERIALS) || inventory.has(CAP.MANAGE_SPOOLS)
    ? [...MORE_NAV_ITEMS, { to: '/library', label: 'Filament library', icon: 'spool' as const }] : MORE_NAV_ITEMS;
  return (
    <>
    {moreOpen && (
      <div className="more-sheet" role="menu" aria-label="More destinations">
        {moreItems.map(item => (
          <button key={item.to} role="menuitem" className={`more-sheet-item ${path === item.to ? 'active' : ''}`}
                  onClick={() => navigate(item.to)}>
            {Icons[item.icon]}
            <span>{item.label}</span>
          </button>
        ))}
      </div>
    )}
    <nav className="bottom-nav">
      {BOTTOM_NAV_ITEMS.map(item => (
        <button
          key={item.to}
          className={`bottom-nav-item ${path === item.to ? 'active' : ''}`}
          onClick={() => navigate(item.to)}
        >
          {Icons[item.icon]}
          {item.to === '/queue' && total > 0 && (
            <span className="bn-count">{total}</span>
          )}
          <span>{item.label}</span>
        </button>
      ))}
      <button className={`bottom-nav-item ${moreOpen || moreItems.some(i => i.to === path) ? 'active' : ''}`}
              aria-expanded={moreOpen} aria-haspopup="menu" onClick={() => setMoreOpen(o => !o)}>
        {Icons.more}
        <span>More</span>
      </button>
    </nav>
    </>
  );
}

function AppShell() {
  const { jobs } = useQueue();
  const { config: queueConfig } = useQueueConfig();
  const [printers] = useFleetData();
  const alarmSummary = useAlarmSummary();
  const queueCounts = useMemo(() => ({
    active:  jobs.filter(j => ['printing','paused','slicing','uploading'].includes(j.status)).length,
    pending: jobs.filter(j => j.status === 'queued' || j.status === 'sliced').length,
    blocked: jobs.filter(j => j.status === 'blocked').length,
  }), [jobs]);
  const [navCollapsed, setNavCollapsed] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const location = useLocation();
  const navigate = useNavigate();
  const { laminusStatus } = useServicesHealth();
  const [topbarOverride, setTopbarOverride] = useState<TopbarOverride | null>(null);

  useEffect(() => {
    if (location.pathname.startsWith('/settings')) {
      setNavCollapsed(false);
    }
  }, [location.pathname]);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setSearchOpen(true);
      }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  const screenConfig: Record<string, { title: string; crumbs: Crumb[]; actions?: React.ReactNode }> = {
    '/queue':      { title: 'Job queue',        crumbs: ['Workshop'],
                     actions: <><ResyncButton />
                                <button className="btn primary sm" onClick={() => navigate('/queue/new')}>{Icons.plus} New job</button></> },
    '/queue/new':  { title: 'New job',           crumbs: ['Workshop', 'Job queue'] },
    '/fleet':      { title: 'Fleet',             crumbs: ['Workshop'],
                     actions: <ResyncButton /> },
    '/fleet/console': { title: 'Printer',         crumbs: ['Workshop', { label: 'Fleet', to: '/fleet' }] },
    '/orders':     { title: 'Orders',            crumbs: ['Workshop'],
                     actions: <button className="btn primary sm" onClick={() => navigate('/orders/new')}>{Icons.plus} New order</button> },
    '/orders/new': { title: 'New order',         crumbs: ['Workshop', 'Orders'] },
    '/orders/edit': { title: 'Edit order',        crumbs: ['Workshop', 'Orders'] },
    '/jobs/detail': { title: 'Job details',       crumbs: ['Workshop', 'Job queue'] },
    '/jobs/edit':   { title: 'Edit job settings', crumbs: ['Workshop', 'Job queue'] },
    '/files':      { title: 'Model library',     crumbs: ['Workshop'] },
    '/parts':         { title: 'Part library',     crumbs: ['Workshop'],
                       actions: <button className="btn primary sm" onClick={() => navigate('/parts?new=1')}>{Icons.plus} New part</button> },
    '/parts/detail':  { title: 'Part',             crumbs: ['Workshop', { label: 'Parts', to: '/parts' }] },
    '/printer-files': { title: 'Printer files',    crumbs: ['Workshop'] },
    '/recordings':    { title: 'Recordings',       crumbs: ['Workshop'] },
    '/alarms':       { title: 'Alarms',           crumbs: ['Workshop'] },
    '/wall':         { title: 'Camera wall',      crumbs: ['Workshop'] },
    '/projects':        { title: 'Projects',      crumbs: ['Workshop'],
                         actions: <button className="btn primary sm" onClick={() => navigate('/projects/new')}>{Icons.plus} New project</button> },
    '/projects/new':    { title: 'New project',  crumbs: ['Workshop', { label: 'Projects', to: '/projects' }] },
    '/projects/detail': { title: 'Project',      crumbs: ['Workshop', { label: 'Projects', to: '/projects' }] },
    '/projects/edit':   { title: 'Edit project', crumbs: ['Workshop', { label: 'Projects', to: '/projects' }] },
    '/customers':        { title: 'Customers', crumbs: ['Workshop'],
                           actions: <button className="btn primary sm" onClick={() => navigate('/customers?new=1')}>{Icons.plus} New customer</button> },
    '/customers/detail': { title: 'Customer',  crumbs: ['Workshop', { label: 'Customers', to: '/customers' }] },
    '/history':    { title: 'History',           crumbs: ['Workshop'] },
    '/analytics':  { title: 'Analytics',         crumbs: ['Workshop'] },
    '/library':    { title: 'Filament library',  crumbs: ['Workshop'] },
    '/settings':   { title: 'Settings',          crumbs: [] },
  };

  const segments = location.pathname.split('/').filter(Boolean);
  const path = segments[0] === 'settings'
    ? '/settings'                       // every settings sub-page shares one top-bar config
    : segments[0] === 'plugins'
    ? '/settings'                       // plugin pages are settings pages too
    : segments[0] === 'fleet' && segments[2] === 'console'
    ? '/fleet/console'
    : segments[0] === 'orders' && segments[2] === 'edit'
    ? '/orders/edit'
    : segments[0] === 'jobs' && segments[2] === 'edit'
    ? '/jobs/edit'
    : segments[0] === 'jobs' && segments.length >= 2
    ? '/jobs/detail'
    : segments[0] === 'projects' && segments.length >= 2
    ? (segments[1] === 'new' ? '/projects/new'
       : segments.length >= 3 && segments[2] === 'edit' ? '/projects/edit'
       : '/projects/detail')
    : segments[0] === 'customers' && segments.length >= 2
    ? '/customers/detail'
    : segments[0] === 'parts' && segments.length >= 2
    ? '/parts/detail'
    : '/' + segments.slice(0, 2).join('/');
  const baseCfg = screenConfig[path] ?? screenConfig['/queue']!;
  const override = topbarOverride?.path === location.pathname ? topbarOverride : null;
  const cfg = {
    ...baseCfg,
    title: override?.title ?? baseCfg.title,
    crumbs: override?.crumbs ?? baseCfg.crumbs,
  };

  return (
    <div className="app" data-nav={navCollapsed ? 'collapsed' : 'expanded'}>
      <Sidebar queueCounts={queueCounts} alarmCount={alarmSummary.count} alarmWorst={alarmSummary.worst}
               operatorName={queueConfig?.operator_name ?? null} printerCount={printers.length}
               collapsed={navCollapsed} onToggle={() => setNavCollapsed(c => !c)} />
      <div className="main">
      <BottomNav queueCounts={queueCounts} />
        <Topbar title={cfg.title} crumbs={cfg.crumbs} actions={cfg.actions} onSearch={() => setSearchOpen(true)} />
        <div className="content" data-density="balanced">
          <InventoryBanner />
          <TopbarOverrideContext.Provider value={setTopbarOverride}>
          <PluginRedirects />
          <Suspense fallback={<ScreenLoading />}>
          <Routes>
            <Route path="/"             element={<Navigate to="/queue" replace />} />
            <Route path="/queue"        element={<QueueScreen />} />
            <Route path="/queue/new"    element={<NewJobScreen />} />
            <Route path="/fleet"        element={<FleetScreen />} />
            <Route path="/fleet/:id/console" element={<PrinterConsoleScreen />} />
            <Route path="/orders"       element={<OrdersScreen />} />
            <Route path="/orders/new"   element={<NewOrderScreen />} />
            <Route path="/orders/:id/edit" element={<ById><NewOrderScreen /></ById>} />
            <Route path="/jobs/:id"        element={<ById><JobDetailScreen /></ById>} />
            <Route path="/jobs/:id/edit"   element={<ById><EditJobScreen /></ById>} />
            <Route path="/files"           element={<FilesScreen />} />
            <Route path="/parts"           element={<PartsScreen />} />
            <Route path="/parts/:id"       element={<ById><PartDetailScreen /></ById>} />
            <Route path="/printer-files"   element={<PrinterFilesScreen />} />
            <Route path="/recordings"      element={<RecordingsScreen />} />
            <Route path="/alarms"          element={<AlarmsScreen />} />
            <Route path="/wall"            element={<CameraWallScreen />} />
            <Route path="/projects"            element={<ProjectsScreen />} />
            <Route path="/projects/new"        element={<ById keep><ProjectBuilderScreen /></ById>} />
            <Route path="/projects/:id"        element={<ById><ProjectDetailScreen /></ById>} />
            <Route path="/projects/:id/edit"   element={<ById keep><ProjectBuilderScreen /></ById>} />
            <Route path="/customers"      element={<CustomersScreen />} />
            <Route path="/customers/:id"  element={<ById><CustomerDetailScreen /></ById>} />
            <Route path="/history"        element={<HistoryScreen />} />
            <Route path="/analytics"      element={<AnalyticsScreen />} />
            <Route path="/library"        element={<FilamentLibraryScreen />} />
            <Route path="/plugins/:id"      element={<PluginPage />} />
            <Route path="/plugins/:id/:tab" element={<PluginPage />} />
            {/* Customers used to live under Settings. */}
            <Route path="/settings/customers" element={<Navigate to="/customers" replace />} />
            <Route path="/settings/*"     element={<SettingsScreen />} />
            <Route path="*"               element={<Navigate to="/queue" replace />} />
          </Routes>
          </Suspense>
          </TopbarOverrideContext.Provider>
        </div>
        {/* Below the sidebar breakpoint the sidebar (and its status chips) is gone; this strip says it instead. */}
        <div className="statusbar">
          <ServiceBubble name="Laminus" status={laminusStatus} />
          <LibrarySourceBubbles />
        </div>
      </div>
      <SearchModal open={searchOpen} onClose={() => setSearchOpen(false)} jobs={jobs} printers={printers} />
    </div>
  );
}

/** Customers get the portal; everyone else (local admin, staff API key) the full app.
 *  Waits for the role so staff-only hooks never fire under a customer session. */
function RoleSwitch() {
  const [role, setRole] = useState<Role | undefined>(undefined);
  useEffect(() => {
    let alive = true;
    void getSession().then(s => { if (alive) setRole(s?.role ?? null); });
    return () => { alive = false; };
  }, []);
  if (role === undefined) return null;
  return role === 'customer' ? <Suspense fallback={<ScreenLoading />}><CustomerPortal /></Suspense> : <AppShell />;
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/share/:token" element={<Suspense fallback={<ScreenLoading />}><SharedProjectScreen /></Suspense>} />
        <Route
          path="/*"
          element={
            <AuthGate>
              <RoleSwitch />
            </AuthGate>
          }
        />
      </Routes>
    </BrowserRouter>
  );
}
