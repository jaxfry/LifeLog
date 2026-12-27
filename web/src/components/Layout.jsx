import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { personalAPI } from '../services/api';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { 
  LayoutDashboard,
  Clock,
  Monitor,
  Package,
  Database,
  Sparkles,
  Calendar, 
  BarChart3, 
  Settings, 
  LogOut, 
  Menu, 
  X,
  FileText,
  Camera,
  Plug,
  Layers3,
  Inbox,
  GraduationCap,
  Network,
  Search,
  Heart,
  Download
} from 'lucide-react';
import { useAuth } from '../contexts/useAuth';
import { DEVELOPER_EVENT, developerEnabled } from '../utils/developer';
import WelcomeDraftBanner from './WelcomeDraftBanner';

const Layout = ({ children }) => {
  const [desktop, setDesktop] = useState(() => window.matchMedia('(min-width: 1024px)').matches);
  const [sidebarOpen, setSidebarOpen] = useState(desktop);
  const toggle = useRef(null);
  const close = useRef(null);
  const drawerOpen = sidebarOpen && !desktop;

  useEffect(() => {
    const media = window.matchMedia('(min-width: 1024px)');
    const resize = event => {
      setDesktop(event.matches);
      setSidebarOpen(event.matches);
    };
    media.addEventListener?.('change', resize);
    return () => media.removeEventListener?.('change', resize);
  }, []);

  useEffect(() => {
    if (!drawerOpen) return;
    const trigger = toggle.current;
    close.current?.focus();
    const escape = event => {
      if (event.key === 'Escape') setSidebarOpen(false);
    };
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('keydown', escape);
      trigger?.focus();
    };
  }, [drawerOpen]);
  const location = useLocation();
  const navigate = useNavigate();
  const { logout } = useAuth();

  const handleLogout = () => {
    logout();
    navigate('/login');
  };

  const features = useQuery({ queryKey: ['features'], queryFn: personalAPI.features });
  // Developer surfaces are behind a flag that is off by default
  // (REAUDIT-c3 items 18/30, c16 ranked #4); routes still work by deep
  // link. The switch lives in Settings only — the drawer shows the
  // tools once the flag is on, never a checkbox to everyone (CW).
  const [developer, setDeveloper] = useState(developerEnabled);
  useEffect(() => {
    const sync = () => setDeveloper(developerEnabled());
    window.addEventListener(DEVELOPER_EVENT, sync);
    return () => window.removeEventListener(DEVELOPER_EVENT, sync);
  }, []);

  // Collapsed nav: four primary doors. "More" is a short list in plain
  // words, not 13–14 peer destinations (REAUDIT-c16 #4): the ways to
  // find a memory sit under one disclosure, everything about where
  // data comes from / who can see it / taking it with you sits under
  // "Your data & connections". Every old destination keeps its route
  // and stays reachable here; the Inbox carries no count (item 8).
  const navItems = [
    { name: 'Today', path: '/', icon: LayoutDashboard },
    { name: 'Capture', path: '/captures', icon: Camera },
    { name: 'Ask LifeLog', path: '/ai-insights', icon: Sparkles },
    { name: 'Things to do', path: '/work', icon: Calendar },
  ];
  const moreItems = [
    { name: 'Memories', path: '/memory', icon: Network },
    { name: 'Inbox', path: '/inbox', icon: Inbox },
    // Plain words matching the page itself (CK renamed the headings;
    // the nav said "Your day & loops" until CW).
    { name: 'Your day', path: '/any-life', icon: Clock },
    ...(features.data?.school ? [{ name: 'School', path: '/school', icon: GraduationCap }] : []),
  ];
  const findItems = [
    { name: 'Find a memory', path: '/search', icon: Search },
    { name: 'Your timeline', path: '/timeline', icon: Clock },
    { name: 'Your life, so far', path: '/life-map', icon: Heart },
  ];
  const dataItems = [
    { name: 'Where this comes from', path: '/sources', icon: Plug },
    { name: 'Apps that can see this', path: '/settings?tab=clients', icon: Plug },
    { name: 'Your files', path: '/files', icon: FileText },
    { name: 'Phones & devices', path: '/devices', icon: Monitor },
    { name: 'Parts of your life', path: '/life-areas', icon: Layers3 },
    { name: 'Download your data', path: '/settings?tab=ownership', icon: Download },
  ];
  const settingsItem = { name: 'Settings', path: '/settings', icon: Settings };
  const developerItems = developer ? [
    { name: 'Extensions', path: '/extensions', icon: Package },
    { name: 'Data Explorer', path: '/data-explorer', icon: Database },
    { name: 'Daily Summaries', path: '/summaries', icon: Calendar },
    { name: 'Analytics', path: '/analytics', icon: BarChart3 },
  ] : [];
  const allMoreItems = [...moreItems, ...findItems, ...dataItems, settingsItem, ...developerItems];
  const active = (item) => {
    const [base, query] = item.path.split('?');
    if (base === '/') return location.pathname === '/';
    if (query) {
      if (query === 'tab=clients' && location.pathname === '/settings' && !location.search) return true;
      return location.pathname === base && location.search === `?${query}`;
    }
    if (base === '/settings') {
      return location.pathname === '/settings'
        && location.search !== ''
        && location.search !== '?tab=clients'
        && location.search !== '?tab=ownership';
    }
    return location.pathname.startsWith(base);
  };
  const navLink = (item, nested = false) => {
    const Icon = item.icon;
    return <Link key={item.path} to={item.path} aria-current={active(item) ? 'page' : undefined}
      onClick={() => { if (!desktop) setSidebarOpen(false); }}
      className={`flex items-center gap-3 min-h-11 px-4 py-3 rounded-xl transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600 ${nested ? 'ml-4' : ''} ${active(item) ? 'bg-teal-50 text-teal-900 font-semibold' : 'text-stone-500 hover:bg-stone-100 hover:text-stone-900'}`}>
      <Icon size={20} aria-hidden="true" />
      <span className="font-medium flex-1">{item.name}</span>
    </Link>;
  };
  // One plain-words disclosure per group; native <details> keeps it
  // keyboard- and touch-accessible on mobile and desktop alike. A
  // group holding the current page starts open so deep links land
  // with their place in the nav visible.
  const navGroup = (label, items) => (
    <details key={label} open={items.some(active) || undefined}>
      <summary className="cursor-pointer flex items-center min-h-11 px-4 py-3 rounded-xl font-medium text-stone-500 hover:bg-stone-100 hover:text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600">
        {label}
      </summary>
      {items.map(item => navLink(item, true))}
    </details>
  );


  return (
    <div className="min-h-screen bg-[#f7f7f2]">
      {/* Sidebar */}
      <aside id="navigation" inert={!sidebarOpen}
        className={`fixed top-0 left-0 z-50 h-dvh transition-transform ${
          sidebarOpen ? 'translate-x-0' : '-translate-x-full'
        } bg-[#fcfcf9] border-r border-stone-200 w-64`}
      >
        <div className="flex flex-col h-full">
          {/* Logo */}
          <div className="flex items-center justify-between p-6 border-b border-gray-200">
            <Link to="/" onClick={() => { if (!desktop) setSidebarOpen(false); }} className="text-2xl font-bold tracking-tight text-teal-950">LifeLog<span className="text-teal-500">.</span></Link>
            <button
              onClick={() => setSidebarOpen(false)}
              ref={close} aria-label="Close navigation"
              className="lg:hidden min-h-11 min-w-11 inline-flex items-center justify-center rounded-xl text-gray-500 hover:text-gray-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600"
            >
              <X size={24} />
            </button>
          </div>

          {/* Navigation */}
          <nav aria-label="Main navigation" className="flex-1 overflow-y-auto p-4 space-y-1">
            {navItems.map(item => navLink(item))}
            <details open={allMoreItems.some(active) || undefined} className="pt-3 mt-3 border-t border-stone-200">
              <summary className="cursor-pointer flex items-center min-h-11 px-4 py-2 text-sm font-semibold text-gray-500 rounded-xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600">More</summary>
              {moreItems.map(item => navLink(item))}
              {navGroup('Look back', findItems)}
              {navGroup('Your data & connections', dataItems)}
              {navLink(settingsItem)}
              {!!developerItems.length && navGroup('Developer tools', developerItems)}
            </details>
          </nav>

          {/* Logout */}
          <div className="p-4 border-t border-gray-200">
            <button
              onClick={handleLogout}
              className="flex items-center gap-3 w-full min-h-11 px-4 py-3 text-gray-700 hover:bg-gray-100 rounded-lg transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600"
            >
              <LogOut size={20} />
              <span className="font-medium">Logout</span>
            </button>
          </div>
        </div>
      </aside>

      {/* Main content */}
      <div inert={drawerOpen} className={`${sidebarOpen ? 'lg:ml-64' : ''} lg:transition-[margin] lg:duration-300`}>
        {/* Top bar */}
        <header className="bg-[#f7f7f2]/95 backdrop-blur border-b border-stone-200 sticky top-0 z-30">
          <div className="flex items-center justify-between p-4">
            <button
              onClick={() => setSidebarOpen(!sidebarOpen)}
              ref={toggle} aria-controls="navigation" aria-label="Toggle navigation"
              aria-expanded={sidebarOpen}
              className="min-h-11 min-w-11 inline-flex items-center justify-center rounded-xl text-gray-500 hover:text-gray-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600"
            >
              <Menu size={24} />
            </button>
            
            <div className="text-sm text-gray-500">
              {[...navItems, ...allMoreItems].find(active)?.name || 'LifeLog'}
            </div>
          </div>
        </header>

        {/* Page content */}
        <main className="px-4 py-5 sm:px-7 lg:px-10 lg:py-8">
          <WelcomeDraftBanner />
          {children}
        </main>
      </div>

      {/* Mobile overlay */}
      {sidebarOpen && (
        <div
          className="fixed inset-0 z-30 bg-black/50 lg:hidden"
          onClick={() => setSidebarOpen(false)}
        />
      )}
    </div>
  );
};

export default Layout;
