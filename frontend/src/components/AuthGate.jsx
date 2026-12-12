import React, { useMemo, useState } from 'react';
import { LockOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Form, Input, Skeleton, Typography } from 'antd';
import { usePreferences } from '../app/usePreferences';

const { Title, Paragraph } = Typography;

export default function AuthGate({
  authenticated,
  loading,
  onLogin,
  inline = false,
  moduleName = '',
  children,
}) {
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const { locale, t } = usePreferences();

  const formInitialValues = useMemo(() => ({ password: '' }), []);

  const handleSubmit = async (values) => {
    setSubmitting(true);
    setError('');
    try {
      await onLogin(values.password);
    } catch (err) {
      setError(err.message || 'Login failed');
    } finally {
      setSubmitting(false);
    }
  };

  const screenClass = inline ? 'login-screen login-screen--inline' : 'login-screen';

  if (loading) {
    return (
      <div className={screenClass}>
        <Card className="panel-card login-panel">
          <Skeleton active paragraph={{ rows: 4 }} />
        </Card>
      </div>
    );
  }

  if (authenticated) {
    return children;
  }

  const description = moduleName
    ? locale === 'zh'
      ? `需要管理员登录以访问「${moduleName}」。`
      : `Sign in as administrator to access ${moduleName}.`
    : t('loginDescription');

  return (
    <div className={screenClass}>
      <Card className="panel-card login-panel">
        <Title level={4} style={{ marginTop: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
          <LockOutlined style={{ color: 'var(--accent)' }} />
          <span>{moduleName || t('consoleHeadline')}</span>
        </Title>
        <Paragraph type="secondary" style={{ marginBottom: 16 }}>
          {description}
        </Paragraph>
        {error ? <Alert style={{ marginBottom: 14 }} type="error" title={error} showIcon /> : null}
        <Form layout="vertical" initialValues={formInitialValues} onFinish={handleSubmit}>
          <Form.Item label={t('password')} name="password" rules={[{ required: true, message: t('password') }]}>
            <Input.Password placeholder={t('adminPassword')} autoFocus />
          </Form.Item>
          <Button type="primary" htmlType="submit" block loading={submitting}>
            {t('login')}
          </Button>
        </Form>
      </Card>
    </div>
  );
}
