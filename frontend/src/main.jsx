/* eslint-disable react-refresh/only-export-components */
import React from 'react';
import ReactDOM from 'react-dom/client';
import { App as AntdApp, theme as antdTheme } from 'antd';
import AccessibleConfigProvider from './components/AccessibleConfigProvider';
import enUS from 'antd/locale/en_US';
import zhCN from 'antd/locale/zh_CN';
import { BrowserRouter } from 'react-router-dom';
import 'antd/dist/reset.css';
import App from './App';
import { PreferencesProvider } from './app/preferences';
import { usePreferences } from './app/usePreferences';
import './index.css';

function ConfiguredApp() {
  const { locale, isDark } = usePreferences();

  return (
    <AccessibleConfigProvider
      locale={locale === 'zh' ? zhCN : enUS}
      theme={{
        algorithm: isDark ? antdTheme.darkAlgorithm : antdTheme.defaultAlgorithm,
        token: {
          borderRadius: 8,
          colorPrimary: isDark ? '#3b82f6' : '#2563eb',
          colorBgLayout: isDark ? '#0b1019' : '#f5f7fa',
          colorBgContainer: isDark ? '#111827' : '#ffffff',
          colorBorderSecondary: isDark ? '#243247' : '#e2e8f0',
          fontFamily: 'var(--font-sans)',
          fontFamilyCode: 'var(--font-mono)',
        },
        components: {
          Card: {
            paddingLG: 16,
            headerHeightSM: 42,
          },
          Table: {
            cellPaddingBlockSM: 9,
            cellPaddingInlineSM: 10,
          },
          Switch: {
            handleWidth: 14,
            trackPadding: 2,
          },
        },
      }}
    >
      <AntdApp>
        <BrowserRouter>
          <App />
        </BrowserRouter>
      </AntdApp>
    </AccessibleConfigProvider>
  );
}

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <PreferencesProvider>
      <ConfiguredApp />
    </PreferencesProvider>
  </React.StrictMode>,
);
