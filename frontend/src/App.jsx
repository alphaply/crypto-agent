import React, { Suspense, lazy, useEffect, useState, useSyncExternalStore } from 'react';
import { Spin } from 'antd';
import { Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { usePreferences } from './app/usePreferences';
import AppShell from './components/AppShell';
import AuthGate from './components/AuthGate';
import GlobalLoader from './components/GlobalLoader';
import { api, setApiToken } from './lib/api';
import { readAuthToken, subscribeAuthToken } from './lib/authSession';

const DashboardPage = lazy(() => import('./pages/DashboardPage'));
const AgentsPage = lazy(() => import('./pages/AgentsPage'));
const PublicUsagePage = lazy(() => import('./pages/PublicPage'));
const HistoryPage = lazy(() => import('./pages/HistoryPage'));
const ChatPage = lazy(() => import('./pages/ChatPage'));
const AdminPage = lazy(() => import('./pages/AdminPage'));
const SetupPage = lazy(() => import('./pages/SetupPage'));

function SuspenseFallback() {
  return (
    <div className="panel-card loading-card">
      <Spin />
    </div>
  );
}

function RedirectPreserveQuery({ to }) {
  const location = useLocation();
  return <Navigate to={`${to}${location.search || ''}`} replace />;
}

function LazyPage({ children }) {
  return <Suspense fallback={<SuspenseFallback />}>{children}</Suspense>;
}

export default function App() {
  const navigate = useNavigate();
  const { locale } = usePreferences();
  const token = useSyncExternalStore(subscribeAuthToken, readAuthToken);
  const [bootstrapping, setBootstrapping] = useState(true);
  const [setupStatus, setSetupStatus] = useState(null);
  const [setupLoading, setSetupLoading] = useState(true);

  useEffect(() => {
    let mounted = true;
    async function loadSetupStatus() {
      try {
        const response = await api.get('/setup/status');
        if (mounted) setSetupStatus(response.data);
      } catch {
        if (mounted) setSetupStatus({ required: false });
      } finally {
        if (mounted) setSetupLoading(false);
      }
    }
    loadSetupStatus();
    return () => {
      mounted = false;
    };
  }, []);

  useEffect(() => {
    let mounted = true;
    async function bootstrap() {
      if (!token) {
        setBootstrapping(false);
        return;
      }
      try {
        await api.get('/auth/me');
      } catch (err) {
        if (mounted && err.response?.status === 401 && readAuthToken() === token) {
          setApiToken('');
        }
      } finally {
        if (mounted) {
          setBootstrapping(false);
        }
      }
    }
    bootstrap();
    return () => {
      mounted = false;
    };
  }, [token]);

  const handleLogin = async (password) => {
    const response = await api.post('/auth/login', { password });
    setApiToken(response.data.token);
  };

  const handleLogout = () => {
    setApiToken('');
    navigate('/');
  };

  if (setupLoading) {
    return (
      <div className="page-wrap">
        <SuspenseFallback />
      </div>
    );
  }

  if (setupStatus?.required) {
    return (
      <LazyPage>
        <SetupPage status={setupStatus} onComplete={(next) => setSetupStatus((prev) => ({ ...prev, ...next }))} />
      </LazyPage>
    );
  }

  const authenticated = Boolean(token);

  return (
    <>
      <GlobalLoader />
      <Routes>
        <Route path="/public" element={<Navigate to="/" replace />} />
        <Route path="/console" element={<Navigate to="/settings" replace />} />
        <Route path="/console/agents" element={<RedirectPreserveQuery to="/agents" />} />
        <Route path="/console/chat" element={<RedirectPreserveQuery to="/chat" />} />
        <Route path="/console/history" element={<RedirectPreserveQuery to="/history" />} />
        <Route path="/console/config" element={<RedirectPreserveQuery to="/settings" />} />

        <Route element={<AppShell authenticated={authenticated} onLogout={handleLogout} />}>
          <Route
            path="/"
            element={
              <LazyPage>
                <DashboardPage />
              </LazyPage>
            }
          />
          <Route
            path="/agents"
            element={
              <LazyPage>
                <AgentsPage authenticated={authenticated} />
              </LazyPage>
            }
          />
          <Route
            path="/chat"
            element={
              <AuthGate
                inline
                authenticated={authenticated}
                loading={bootstrapping}
                onLogin={handleLogin}
                moduleName={locale === 'zh' ? '任务聊天' : 'Task Chat'}
              >
                <LazyPage>
                  <ChatPage token={token} />
                </LazyPage>
              </AuthGate>
            }
          />
          <Route
            path="/history"
            element={
              <LazyPage>
                <HistoryPage />
              </LazyPage>
            }
          />
          <Route
            path="/usage"
            element={
              <LazyPage>
                <PublicUsagePage />
              </LazyPage>
            }
          />
          <Route
            path="/settings"
            element={
              <AuthGate
                inline
                authenticated={authenticated}
                loading={bootstrapping}
                onLogin={handleLogin}
                moduleName={locale === 'zh' ? '系统设置' : 'Settings'}
              >
                <LazyPage>
                  <AdminPage />
                </LazyPage>
              </AuthGate>
            }
          />
        </Route>

        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </>
  );
}
