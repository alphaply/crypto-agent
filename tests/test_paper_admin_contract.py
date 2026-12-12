"""Administrator access stays distinct from user-initiated reset."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.core.security import create_access_token
from backend.mcp import management, paper, store
from test_mcp_paper import create, ledger


def test_management_contract(ledger):
    app = FastAPI()
    app.include_router(management.router)
    prefix = '/api/mcp/paper/'
    with TestClient(app, headers={'Authorization': 'Bearer ' + create_access_token()}) as client:
        settings = paper.settings()
        settings['daily_interest_rate'] = 0.0125
        result = client.put(prefix + 'settings', json=settings)
        assert result.status_code == 200 and result.json()['settings'] == settings == paper.settings()
        for path in ('dashboard', 'accounts', 'statistics'):
            result = client.get(prefix + path)
            assert result.status_code == 200
            assert result.headers['cache-control'] == 'no-store'
        fields = ['active_accounts', 'restricted_accounts', 'bankrupt_accounts', 'interest_due_total']
        empty = client.get(prefix + 'statistics').json()['current']
        assert [empty[k] for k in fields] == [0, 0, 0, 0]
        assert client.get(prefix + 'statistics?period=invalid').status_code == 422
        assert client.get(prefix + 'accounts?limit=0').status_code == 400
        create(ledger[0])
        paper.admin_update('qqbot', '123456', paper.AccountUpdate(enabled=False))
        assert client.post(prefix + 'accounts/qqbot/123456/reset').status_code == 404
        with store.connection() as conn:
            conn.execute("UPDATE paper_statistics_accounts SET current_data=current_data-'projection_version'")
            conn.commit()
        data = client.get(prefix + 'statistics').json()
        assert data['status'] == 'processing' and all(data['current'][k] is None for k in fields)
