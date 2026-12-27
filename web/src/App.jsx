import { lazy, Suspense } from 'react';
import { BrowserRouter as Router, Routes, Route, Navigate } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AuthProvider } from './contexts/AuthContext';
import Layout from './components/Layout';
import ProtectedRoute from './components/ProtectedRoute';

const Login = lazy(() => import('./pages/Login'));
const Welcome = lazy(() => import('./pages/Welcome'));
const CreateAccount = lazy(() => import('./pages/CreateAccount'));
const RecoverAccount = lazy(() => import('./pages/RecoverAccount'));
const Dashboard = lazy(() => import('./pages/Dashboard'));
const Timeline = lazy(() => import('./pages/Timeline'));
const DailySummaries = lazy(() => import('./pages/DailySummaries'));
const Analytics = lazy(() => import('./pages/Analytics'));
const Settings = lazy(() => import('./pages/Settings'));
const Devices = lazy(() => import('./pages/Devices'));
const Extensions = lazy(() => import('./pages/Extensions'));
const DataExplorer = lazy(() => import('./pages/DataExplorer'));
const AIInsights = lazy(() => import('./pages/AIInsights'));
const Files = lazy(() => import('./pages/Files'));
const Captures = lazy(() => import('./pages/Captures'));
const Sources = lazy(() => import('./pages/Sources'));
const LifeAreas = lazy(() => import('./pages/LifeAreas'));
const Inbox = lazy(() => import('./pages/Inbox'));
const WorkDetail = lazy(() => import('./pages/WorkDetail'));
const School = lazy(() => import('./pages/School'));
const Memory = lazy(() => import('./pages/Memory'));
const MemoryDetail = lazy(() => import('./pages/MemoryDetail'));
const MemorySearch = lazy(() => import('./pages/MemorySearch'));
const CaptureDetail = lazy(() => import('./pages/CaptureDetail'));
const LifeMap = lazy(() => import('./pages/LifeMap'));
const AnyLife = lazy(() => import('./pages/AnyLife'));

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: 1,
      staleTime: 30000,
    },
  },
});

function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <Router>
          <Suspense fallback={<main className="p-6 text-slate-600">Loading LifeLog…</main>}>
            <Routes>
            <Route path="/login" element={<Login />} />
            <Route path="/welcome" element={<Welcome />} />
            <Route path="/create-account" element={<CreateAccount />} />
            <Route path="/recover" element={<RecoverAccount />} />
            <Route path="/start" element={<Welcome />} />
            <Route
              path="/"
              element={
                <ProtectedRoute>
                  <Layout>
                    <Dashboard />
                  </Layout>
                </ProtectedRoute>
              }
            />
            <Route
              path="/timeline"
              element={
                <ProtectedRoute>
                  <Layout>
                    <Timeline />
                  </Layout>
                </ProtectedRoute>
              }
            />
            <Route
              path="/devices"
              element={
                <ProtectedRoute>
                  <Layout>
                    <Devices />
                  </Layout>
                </ProtectedRoute>
              }
            />
            <Route
              path="/extensions"
              element={
                <ProtectedRoute>
                  <Layout>
                    <Extensions />
                  </Layout>
                </ProtectedRoute>
              }
            />
            <Route
              path="/data-explorer"
              element={
                <ProtectedRoute>
                  <Layout>
                    <DataExplorer />
                  </Layout>
                </ProtectedRoute>
              }
            />
            <Route
              path="/captures"
              element={<ProtectedRoute><Layout><Captures /></Layout></ProtectedRoute>}
            />
            <Route path="/captures/:id" element={<ProtectedRoute><Layout><CaptureDetail /></Layout></ProtectedRoute>} />
            <Route path="/memory" element={<ProtectedRoute><Layout><Memory /></Layout></ProtectedRoute>} />
            <Route path="/memory/:id" element={<ProtectedRoute><Layout><MemoryDetail /></Layout></ProtectedRoute>} />
            <Route path="/life-map" element={<ProtectedRoute><Layout><LifeMap /></Layout></ProtectedRoute>} />
            <Route path="/about-me" element={<Navigate to="/life-map" replace />} />
            <Route path="/context" element={<Navigate to="/life-map" replace />} />
            <Route path="/search" element={<ProtectedRoute><Layout><MemorySearch /></Layout></ProtectedRoute>} />
            <Route
              path="/sources"
              element={<ProtectedRoute><Layout><Sources /></Layout></ProtectedRoute>}
            />
            <Route path="/work/:id" element={<ProtectedRoute><Layout><WorkDetail /></Layout></ProtectedRoute>} />
            <Route path="/work" element={<ProtectedRoute><Layout><Dashboard workOnly /></Layout></ProtectedRoute>} />
            <Route path="/life-areas" element={<ProtectedRoute><Layout><LifeAreas /></Layout></ProtectedRoute>} />
            <Route path="/inbox" element={<ProtectedRoute><Layout><Inbox /></Layout></ProtectedRoute>} />
            <Route path="/any-life" element={<ProtectedRoute><Layout><AnyLife /></Layout></ProtectedRoute>} />
            <Route path="/school/*" element={<ProtectedRoute><Layout><School /></Layout></ProtectedRoute>} />
            <Route
              path="/files"
              element={
                <ProtectedRoute>
                  <Layout>
                    <Files />
                  </Layout>
                </ProtectedRoute>
              }
            />
            <Route
              path="/ai-insights"
              element={
                <ProtectedRoute>
                  <Layout>
                    <AIInsights />
                  </Layout>
                </ProtectedRoute>
              }
            />
            <Route
              path="/summaries"
              element={
                <ProtectedRoute>
                  <Layout>
                    <DailySummaries />
                  </Layout>
                </ProtectedRoute>
              }
            />
            <Route
              path="/analytics"
              element={
                <ProtectedRoute>
                  <Layout>
                    <Analytics />
                  </Layout>
                </ProtectedRoute>
              }
            />
            <Route
              path="/settings"
              element={
                <ProtectedRoute>
                  <Layout>
                    <Settings />
                  </Layout>
                </ProtectedRoute>
              }
            />
            <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </Suspense>
        </Router>
      </AuthProvider>
    </QueryClientProvider>
  );
}

export default App;
