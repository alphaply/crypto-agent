"""One gateway for canonical and compatible Paper calls."""

import inspect
import time

from . import paper, service
from .paper_lifecycle import StateError, fields
from .resilience import run


def scoped(view, caller):
    data = fields(view)
    if data and 'trade' not in caller.get('scopes', ()):
        data['allowed_actions'] = []
    return data


async def invoke(fn, *args, write=False, tool_name=None, user_id=None, http_caller=None, **kwargs):
    caller = http_caller if http_caller is not None else service.principal()
    started = time.monotonic()
    ns = caller.get('paper_namespace') if caller.get('key_type') == 'paper' else None
    name = tool_name or fn.__name__

    def execute():
        result = fn(caller, *args, **kwargs)
        if http_caller is not None or not ns or write or name in ('get_trading_context', 'get_paper_leaderboard'):
            return result
        if isinstance(result, list):
            result = {'result': result}
        if 'account_status' in result:
            result.update(scoped(result, caller))
        elif user_id is not None:
            result.update(scoped(paper.get_account(caller, user_id), caller))
        return result

    error = None
    try:
        result = await run('execute' if write else 'read', execute, label=fn.__name__)
        if isinstance(result, dict) and result.get('status') in ('failed', 'rejected'):
            error = result.get('error') or result['status']
        return result
    except StateError as exc:
        error = str(exc)
        if http_caller is not None or not ns:
            raise
        bound = inspect.signature(fn).bind_partial(caller, *args, **kwargs)
        return {'paper': True, 'operation_id': bound.arguments.get('operation_id'), **exc.data}
    except Exception as exc:
        error = str(exc)
        raise
    finally:
        if ns:
            from .paper_analytics import record_call

            record_call(
                ns,
                caller.get('id'),
                name,
                'error' if error else 'ok',
                user_id=user_id,
                duration_ms=(time.monotonic() - started) * 1000,
                error=error,
            )
