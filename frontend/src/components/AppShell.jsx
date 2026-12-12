import React, { useState } from 'react';
import {
  AppstoreOutlined,
  BarChartOutlined,
  CommentOutlined,
  GlobalOutlined,
  HistoryOutlined,
  LockOutlined,
  LoginOutlined,
  LogoutOutlined,
  MenuFoldOutlined,
  MenuOutlined,
  MenuUnfoldOutlined,
  MoonOutlined,
  MoreOutlined,
  ReloadOutlined,
  RobotOutlined,
  SettingOutlined,
  SunOutlined,
} from '@ant-design/icons';
import { Button, Drawer, Grid, Popover, Tooltip } from 'antd';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { usePreferences } from '../app/usePreferences';

const SIDEBAR_PIN_KEY = 'crypto-agent-sidebar-pin';

const NAV_GROUPS = [
  {
    id: 'workspace',
    zh: '交易工作台',
    en: 'Workspace',
    items: [
      { key: '/', zh: '总览', en: 'Overview', icon: <AppstoreOutlined /> },
      { key: '/agents', zh: 'Agent', en: 'Agents', icon: <RobotOutlined /> },
      { key: '/chat', zh: '任务聊天', en: 'Task Chat', icon: <CommentOutlined />, protected: true },
      { key: '/history', zh: '运行历史', en: 'History', icon: <HistoryOutlined /> },
      { key: '/usage', zh: '用量统计', en: 'Usage', icon: <BarChartOutlined /> },
    ],
  },
  {
    id: 'admin',
    zh: '后台管理',
    en: 'Administration',
    items: [
      { key: '/settings', zh: '系统设置', en: 'Settings', icon: <SettingOutlined />, protected: true },
    ],
  },
];

const ALL_NAV_ITEMS = NAV_GROUPS.flatMap((group) => group.items);

function readSidebarPin() {
  if (typeof window === 'undefined') return null;
  const saved = window.localStorage.getItem(SIDEBAR_PIN_KEY);
  return saved === 'rail' || saved === 'expanded' ? saved : null;
}

function BrandMark() {
  return (
    <span className="workspace-brand-mark" aria-hidden="true">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none">
        <rect x="4" y="10" width="3.2" height="9" rx="1.6" fill="currentColor" opacity="0.65" />
        <rect x="10.4" y="5" width="3.2" height="14" rx="1.6" fill="currentColor" />
        <rect x="16.8" y="8" width="3.2" height="11" rx="1.6" fill="currentColor" opacity="0.85" />
        <circle cx="12" cy="3.2" r="1.4" fill="currentColor" />
      </svg>
    </span>
  );
}

function PreferenceControls({ compact = false }) {
  const { locale, setLocale, theme, setTheme, t } = usePreferences();
  const isDark = theme === 'dark';

  return (
    <div className={`workspace-pref-group${compact ? ' is-compact' : ''}`}>
      <Tooltip title={t('switchLanguage')}>
        <Button
          size="small"
          icon={<GlobalOutlined />}
          onClick={() => setLocale(locale === 'zh' ? 'en' : 'zh')}
          aria-label={t('switchLanguage')}
        >
          {locale === 'zh' ? '中' : 'EN'}
        </Button>
      </Tooltip>
      <Tooltip title={t('switchTheme')}>
        <Button
          size="small"
          icon={isDark ? <SunOutlined /> : <MoonOutlined />}
          onClick={() => setTheme(isDark ? 'light' : 'dark')}
          aria-label={t('switchTheme')}
        />
      </Tooltip>
    </div>
  );
}

export default function AppShell({ authenticated, onLogout }) {
  const navigate = useNavigate();
  const location = useLocation();
  const { locale, t } = usePreferences();
  const screens = Grid.useBreakpoint();
  const [drawerPath, setDrawerPath] = useState(null);
  const [sidebarPin, setSidebarPin] = useState(readSidebarPin);

  const pathname = location.pathname;
  const drawerOpen = drawerPath === pathname;
  const setDrawerOpen = (open) => setDrawerPath(open ? pathname : null);
  const activeItem =
    ALL_NAV_ITEMS.find((item) => item.key === pathname) ||
    ALL_NAV_ITEMS.find((item) => item.key !== '/' && pathname.startsWith(item.key)) ||
    ALL_NAV_ITEMS[0];

  const defaultRail = pathname === '/agents' || pathname === '/chat';
  const collapsed = sidebarPin ? sidebarPin === 'rail' : defaultRail;

  const handleToggleSidebar = () => {
    const nextCollapsed = !collapsed;
    const nextPin = nextCollapsed ? 'rail' : 'expanded';
    setSidebarPin(nextPin);
    if (typeof window !== 'undefined') {
      window.localStorage.setItem(SIDEBAR_PIN_KEY, nextPin);
    }
  };

  const handleNavClick = (key) => {
    setDrawerOpen(false);
    navigate(key);
  };

  const renderNavItems = (isRail) => (
    <nav className="app-sidebar__nav" aria-label={locale === 'zh' ? '主导航' : 'Main navigation'}>
      {NAV_GROUPS.map((group) => (
        <div key={group.id} className="app-nav-group">
          <div className="app-nav-group__label">{locale === 'zh' ? group.zh : group.en}</div>
          {group.items.map((item) => {
            const active = activeItem.key === item.key;
            const label = locale === 'zh' ? item.zh : item.en;
            const showLock = item.protected && !authenticated;
            const btn = (
              <button
                type="button"
                key={item.key}
                className={`app-nav-item${active ? ' is-active' : ''}`}
                aria-current={active ? 'page' : undefined}
                aria-label={label}
                onClick={() => handleNavClick(item.key)}
              >
                <span className="app-nav-item__icon">{item.icon}</span>
                {!isRail ? <span className="app-nav-item__label">{label}</span> : null}
                {!isRail && showLock ? (
                  <LockOutlined className="app-nav-item__lock" aria-hidden="true" />
                ) : null}
              </button>
            );
            return isRail ? (
              <Tooltip key={item.key} title={label} placement="right">
                {btn}
              </Tooltip>
            ) : (
              btn
            );
          })}
        </div>
      ))}
    </nav>
  );

  const authAction = authenticated ? (
    <Button
      type="text"
      size="small"
      icon={<LogoutOutlined />}
      onClick={onLogout}
    >
      {t('logout')}
    </Button>
  ) : pathname !== '/settings' && pathname !== '/chat' ? (
    <Button
      type="text"
      size="small"
      icon={<LoginOutlined />}
      onClick={() => navigate('/settings')}
    >
      {t('login')}
    </Button>
  ) : null;

  const dashboardRefresh =
    pathname === '/' ? (
      <Tooltip title={t('refresh')}>
        <Button
          size="small"
          icon={<ReloadOutlined />}
          aria-label={t('refresh')}
          onClick={() => window.dispatchEvent(new Event('crypto-agent-dashboard-refresh'))}
        />
      </Tooltip>
    ) : null;

  const currentTitle = locale === 'zh' ? activeItem.zh : activeItem.en;

  return (
    <div className={`app-shell${collapsed ? ' is-rail' : ''}`}>
      {screens.lg ? (
        <aside className={`app-sidebar${collapsed ? ' is-rail' : ''}`}>
          <button
            type="button"
            className="app-sidebar__brand"
            onClick={() => handleNavClick('/')}
            aria-label="Crypto Agent"
          >
            <BrandMark />
            {!collapsed ? (
              <div className="app-sidebar__brand-copy">
                <strong>Crypto Agent</strong>
                <small>{locale === 'zh' ? 'AI 交易工作台' : 'AI Trading Desk'}</small>
              </div>
            ) : null}
          </button>

          {renderNavItems(collapsed)}

          <div className="app-sidebar__footer">
            <Tooltip
              title={
                collapsed
                  ? locale === 'zh'
                    ? '展开侧栏'
                    : 'Expand sidebar'
                  : locale === 'zh'
                    ? '收起侧栏'
                    : 'Collapse sidebar'
              }
              placement="right"
            >
              <button
                type="button"
                className="app-sidebar__toggle"
                onClick={handleToggleSidebar}
                aria-expanded={!collapsed}
                aria-label={
                  collapsed
                    ? locale === 'zh'
                      ? '展开侧栏'
                      : 'Expand sidebar'
                    : locale === 'zh'
                      ? '收起侧栏'
                      : 'Collapse sidebar'
                }
              >
                {collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
                {!collapsed ? <span>{locale === 'zh' ? '收起侧栏' : 'Collapse'}</span> : null}
              </button>
            </Tooltip>
          </div>
        </aside>
      ) : null}

      <header className="app-topbar">
        <div className="app-topbar__left">
          {!screens.lg ? (
            <Button
              size="small"
              icon={<MenuOutlined />}
              aria-label={locale === 'zh' ? '打开导航' : 'Open navigation'}
              onClick={() => setDrawerOpen(true)}
            />
          ) : null}
          <span className="app-topbar__icon" aria-hidden="true">
            {activeItem.icon}
          </span>
          <span className="app-topbar__title">{currentTitle}</span>
        </div>

        <div className="app-topbar__right">
          {dashboardRefresh}
          {screens.md ? (
            <>
              {dashboardRefresh ? <span className="app-topbar__divider" aria-hidden="true" /> : null}
              <PreferenceControls />
              {authAction ? <span className="app-topbar__divider" aria-hidden="true" /> : null}
              {authAction}
            </>
          ) : (
            <Popover
              trigger="click"
              placement="bottomRight"
              content={
                <div className="workspace-mobile-actions">
                  <div className="workspace-mobile-section">
                    <span className="workspace-mobile-label">
                      {locale === 'zh' ? '偏好设置' : 'Preferences'}
                    </span>
                    <PreferenceControls compact />
                  </div>
                  {authAction ? <div className="workspace-mobile-section">{authAction}</div> : null}
                </div>
              }
            >
              <Button
                size="small"
                icon={<MoreOutlined />}
                aria-label={locale === 'zh' ? '更多操作' : 'More actions'}
              />
            </Popover>
          )}
        </div>
      </header>

      <main className="page-wrap">
        <Outlet />
      </main>

      <Drawer
        placement="left"
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        size={260}
        className="workspace-drawer"
        title={
          <div className="workspace-drawer-brand">
            <BrandMark />
            <div>
              <strong>Crypto Agent</strong>
              <small>{locale === 'zh' ? 'AI 交易工作台' : 'AI Trading Desk'}</small>
            </div>
          </div>
        }
      >
        <div className="workspace-drawer-body">{renderNavItems(false)}</div>
      </Drawer>
    </div>
  );
}
