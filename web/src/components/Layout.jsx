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
  Search
} from 'lucide-react';
import { useAuth } from '../contexts/useAuth';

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

  const activeFocus = useQuery({ queryKey: ['active-focus'], queryFn: personalAPI.activeFocus, refetchInterval: 10000 });
  const features = useQuery({ queryKey: ['features'], queryFn: personalAPI.features });
  const navItems = [
    { name: 'Today', path: '/', icon: LayoutDashboard },
    { name: 'Memories', path: '/memory', icon: Network },
    { name: 'Timeline', path: '/timeline', icon: Clock },
    { name: 'Ask LifeLog', path: '/ai-insights', icon: Sparkles },
    { name: 'Capture', path: '/captures', icon: Camera },
  ];
  const planningItems = [
    { name: 'Things to do', path: '/work', icon: Calendar },
    { name: 'Inbox', path: '/inbox', icon: Inbox },
    ...(features.data?.school ? [{ name: 'School', path: '/school', icon: GraduationCap }] : []),
  ];
  const moreItems = [
    { name: 'Search your life', path: '/search', icon: Search },
    { name: 'Life Areas', path: '/life-areas', icon: Layers3 },
    { name: 'Sources', path: '/sources', icon: Plug },
    { name: 'Files', path: '/files', icon: FileText },
    { name: 'Devices', path: '/devices', icon: Monitor },
    { name: 'Extensions', path: '/extensions', icon: Package },
    { name: 'Data Explorer', path: '/data-explorer', icon: Database },
    { name: 'Daily Summaries', path: '/summaries', icon: Calendar },
    { name: 'Analytics', path: '/analytics', icon: BarChart3 },
    { name: 'Settings', path: '/settings', icon: Settings },
  ];
  const active = (item) => item.path === '/' ? location.pathname === '/' : location.pathname.startsWith(item.path);
  const navLink = (item) => {
    const Icon = item.icon;
    return <Link key={item.path} to={item.path} aria-current={active(item) ? 'page' : undefined}
      onClick={() => { if (!desktop) setSidebarOpen(false); }}
      className={`flex items-center gap-3 px-4 py-3 rounded-xl transition-colors ${active(item) ? 'bg-teal-50 text-teal-900 font-semibold' : 'text-stone-500 hover:bg-stone-100 hover:text-stone-900'}`}>
      <Icon size={20} /><span className="font-medium">{item.name}</span>
    </Link>;
  };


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
              className="lg:hidden text-gray-500 hover:text-gray-700"
            >
              <X size={24} />
            </button>
          </div>

          {/* Navigation */}
          <nav aria-label="Main navigation" className="flex-1 overflow-y-auto p-4 space-y-1">
            {navItems.map(navLink)}
            <div className="pt-3 mt-3 border-t border-stone-200">{planningItems.map(navLink)}</div>
            <details open={moreItems.some(active) || undefined} className="pt-3 mt-3 border-t border-gray-100">
              <summary className="cursor-pointer px-4 py-2 text-sm font-semibold text-gray-500">Explore &amp; manage</summary>
              {moreItems.map(navLink)}
            </details>
          </nav>

          {/* Logout */}
          <div className="p-4 border-t border-gray-200">
            <button
              onClick={handleLogout}
              className="flex items-center gap-3 w-full px-4 py-3 text-gray-700 hover:bg-gray-100 rounded-lg transition-colors"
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
              className="text-gray-500 hover:text-gray-700"
            >
              <Menu size={24} />
            </button>
            
            <div className="text-sm text-gray-500">
              {activeFocus.data?.commitment_id ? <Link className="text-teal-800 font-semibold" to={`/work/${activeFocus.data.commitment_id}`}>Continue focus session →</Link> : [...navItems, ...planningItems, ...moreItems].find(active)?.name || 'LifeLog'}
            </div>
          </div>
        </header>

        {/* Page content */}
        <main className="px-4 py-5 sm:px-7 lg:px-10 lg:py-8">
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
