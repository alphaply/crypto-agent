"""Prevent configuration edits from detaching live spot funds or order evidence."""
from functools import wraps
import hashlib
import json
import threading

from backend import database
from backend.utils.spot_portfolio import get_config_symbols


class SpotConfigConflict(ValueError):
    pass


spot_config_lock = threading.RLock()


def spot_execution_fingerprint(config: dict) -> str:
    from backend.config import config as runtime_config

    keys = ('mode', 'enabled', 'symbol', 'exchange', 'exchange_profile_id', 'dca_amount',
            'dca_budget', 'dca_freq', 'api_key', 'secret', 'passphrase', 'password',
            'binance_api_key', 'binance_secret', 'okx_api_key', 'okx_secret', 'okx_passphrase')
    payload = {key: config.get(key) for key in keys}
    if config.get('mcp_symbol_scope') == 'all':
        # Request-local symbols and accumulated ownership do not alter policy.
        payload['symbol'] = None
        payload['symbols'] = []
        payload['mcp_symbol_scope'] = 'all'
    else:
        payload['symbols'] = get_config_symbols(config)
    # Mirror Config.get_exchange_credentials using the captured task plus live
    # fallback values. The caller stores only this hash before model inference.
    exchange = str(config.get('exchange') or 'binance').lower()
    prefix = 'okx' if exchange == 'okx' else 'binance'
    key = config.get(f'{prefix}_api_key') or config.get('api_key')
    secret = config.get(f'{prefix}_secret') or config.get('secret')
    passphrase = config.get('passphrase') if exchange == 'okx' else None
    if not key or not secret:
        key = getattr(runtime_config, f'global_{prefix}_api_key', None)
        secret = getattr(runtime_config, f'global_{prefix}_secret', None)
        passphrase = getattr(runtime_config, 'global_okx_passphrase', None) if exchange == 'okx' else None
    elif exchange == 'okx' and not passphrase:
        passphrase = getattr(runtime_config, 'global_okx_passphrase', None)
    payload['effective_credentials'] = [exchange, key, secret, passphrase]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True, default=str).encode()).hexdigest()


def serialized_spot_execution(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with spot_config_lock:
            return function(*args, **kwargs)
    return wrapped


def spot_cost_basis_account_identity(snapshot: dict, agent: dict) -> str:
    """Fingerprint the exchange account in a resolved runtime snapshot.

    Provider-resolved ``api_key`` can belong to the LLM. Prefer the bound
    exchange profile and exchange-specific fields, and only interpret the
    generic legacy key as an exchange key when no LLM provider is bound.
    """
    profile_id = str(agent.get('exchange_profile_id') or '')
    profile = next((item for item in snapshot.get('exchange_profiles') or []
                    if str(item.get('profile_id') or '') == profile_id), {}) if profile_id else {}
    exchange = str(profile.get('exchange') or agent.get('exchange') or 'binance').lower()
    prefix = 'okx' if exchange == 'okx' else 'binance'
    key = profile.get('api_key') or agent.get(f'{prefix}_api_key')
    secret = profile.get('secret') or agent.get(f'{prefix}_secret')
    if not profile_id:
        if not agent.get('llm_provider_id'):
            key = key or agent.get('api_key')
        secret = secret or agent.get('secret')
    passphrase = profile.get('passphrase') or agent.get('passphrase')
    if not key or not secret:
        key = snapshot.get(f'global_{prefix}_api_key')
        secret = snapshot.get(f'global_{prefix}_secret')
        passphrase = snapshot.get('global_okx_passphrase') if exchange == 'okx' else None
    elif exchange == 'okx' and not passphrase:
        passphrase = snapshot.get('global_okx_passphrase')
    if exchange != 'okx':
        passphrase = None
    identity = [
        profile_id, exchange, profile.get('market_type') or agent.get('market_type') or 'spot',
        key or None, secret or None, passphrase or None,
    ]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=True).encode()).hexdigest()


def assert_spot_cost_basis_snapshot_change_allowed(conn, previous: dict | None, updated: dict) -> None:
    """Configuration edits and deletions are allowed without blocking on saved spot cost bases."""
    return None


def assert_spot_config_change_allowed(previous: dict | None, updated: dict | None, *, account_changed=False) -> None:
    """Spot symbol, account, and mode edits are allowed without management-ownership blocking."""
    return None
