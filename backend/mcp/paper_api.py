"""QQBot polling endpoints using paper bearer keys rather than administrator JWTs."""
from .paper_invocation import invoke

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import paper_competition
from .auth import AuthorizationProvider
from .resilience import run
from .settings import settings

bearer = HTTPBearer(auto_error=False)
router = APIRouter(prefix='/api/paper', tags=['paper-bot'])


async def paper_caller(response: Response, credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    response.headers['Cache-Control'] = 'no-store'
    if not credentials:
        raise HTTPException(401, 'Paper bearer key required')
    from .server import active_public_url
    provider = AuthorizationProvider(active_public_url() or settings()['public_url'])
    token = await provider.verify_token(credentials.credentials)
    if token is None or (token.claims or {}).get('key_type') != 'paper':
        raise HTTPException(401, 'Valid paper bearer key required')
    return {'id': token.client_id, 'key_type': 'paper', 'paper_namespace': token.claims.get('paper_namespace'),
            'scopes': token.scopes, 'profile_ids': []}


@router.get('/events')
async def scan_events(after_id: int = 0, limit: int = 100, user_id: str | None = None, caller: dict = Depends(paper_caller)):
    try:
        return await invoke(paper_competition.scan, after_id, limit, user_id, http_caller=caller,
                            tool_name='paper_events_http', user_id=user_id)
    except (ValueError, PermissionError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/leaderboard')
async def leaderboard(limit: int = 20, metric: str = 'return_pct', caller: dict = Depends(paper_caller)):
    try:
        return await invoke(paper_competition.leaderboard, limit, metric, http_caller=caller,
                            tool_name='paper_leaderboard_http')
    except (ValueError, PermissionError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/operations/{user_id}/{operation_id}/audit')
async def operation_audit(user_id: str, operation_id: str, offset: int = 0, length: int = 16384,
                          version: str | None = None, view: str = 'original', encoding: str = 'base64-utf8', caller: dict = Depends(paper_caller)):
    """Passive account-scoped raw evidence pages, never a model tool or a write."""
    def read():
        from . import paper, paper_storage, store
        namespace = paper.require(caller)
        paper.identity(user_id)
        with store.connection(recovery=True) as conn:
            return paper_storage.audit_chunk(conn, namespace, user_id, operation_id,
                                             offset=offset, length=length, version=version, view=view, encoding=encoding)
    try:
        return await run('read', read, label='paper_audit_http')
    except (ValueError, PermissionError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/ledger/{user_id}/{record_type}/{record_id}/audit')
async def ledger_audit(user_id: str, record_type: str, record_id: str, offset: int = 0, length: int = 16384,
                       version: str | None = None, encoding: str = 'base64-utf8', caller: dict = Depends(paper_caller)):
    def read():
        from . import paper, paper_storage, store
        namespace = paper.require(caller)
        paper.identity(user_id)
        with store.connection(recovery=True) as conn:
            return paper_storage.raw_audit_chunk(conn, namespace, user_id, record_type, record_id,
                                                 offset=offset, length=length, version=version, encoding=encoding)
    try:
        return await run('read', read, label='paper_ledger_audit_http')
    except (ValueError, PermissionError) as exc:
        raise HTTPException(400, str(exc)) from exc
