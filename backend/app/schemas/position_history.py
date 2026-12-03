"""Authenticated, nullable history response contracts."""
from typing import Literal

from pydantic import BaseModel, Field


class PositionEvent(BaseModel):
    event_id: str
    kind: str
    timestamp: str | None = None
    trade_id: str | None = None
    order_id: str | None = None
    quantity: float | None = None
    price: float | None = None
    quantity_before: float | None = None
    quantity_after: float | None = None
    realized_pnl_before_fees: float | None = None
    realized_net_pnl: float | None = None
    fees: list[dict] = Field(default_factory=list)
    source: str
    reason: str | None = None
    issues: list[str] = Field(default_factory=list)
    is_fill: bool
    unattributed: bool = False


class PositionSummary(BaseModel):
    position_id: str
    config_id: str
    mode: str
    symbol: str
    side: str
    status: Literal['open', 'closed', 'unconfirmed']
    opened_at: str | None
    closed_at: str | None
    last_event_at: str | None
    holding_seconds: float | None
    entered_quantity: float | None
    remaining_quantity: float | None
    realized_pnl_before_fees: float | None
    realized_net_pnl: float | None
    avg_entry_price: float | None = None
    avg_exit_price: float | None = None
    remaining_cost: float | None = None
    currency: str
    fees_by_currency: dict[str, float]
    complete: bool
    issues: list[str]
    manual_override: bool = False
    manual_note: str | None = None
    override_type: Literal['edit', 'manual'] | None = None
    unattributed_trade_ids: list[str] = Field(default_factory=list)


class PositionDetail(PositionSummary):
    events: list[PositionEvent]


class PositionOverrideRequest(BaseModel):
    config_id: str
    override_type: Literal['edit', 'hidden'] = 'edit'
    symbol: str | None = None
    side: Literal['LONG', 'SHORT', 'SPOT'] | None = None
    status: Literal['open', 'closed', 'unconfirmed'] | None = None
    opened_at: str | None = None
    closed_at: str | None = None
    entered_quantity: float | None = None
    remaining_quantity: float | None = None
    realized_pnl_before_fees: float | None = None
    fees_by_currency: dict[str, float] | None = None
    realized_net_pnl: float | None = None
    avg_entry_price: float | None = None
    avg_exit_price: float | None = None
    remaining_cost: float | None = None
    currency: str | None = None
    note: str | None = None


class ManualPositionCreateRequest(BaseModel):
    config_id: str
    symbol: str
    side: Literal['LONG', 'SHORT', 'SPOT']
    status: Literal['open', 'closed', 'unconfirmed'] = 'closed'
    opened_at: str | None = None
    closed_at: str | None = None
    entered_quantity: float | None = None
    remaining_quantity: float | None = 0.0
    realized_pnl_before_fees: float | None = None
    fees_by_currency: dict[str, float] = Field(default_factory=dict)
    realized_net_pnl: float | None = None
    avg_entry_price: float | None = None
    avg_exit_price: float | None = None
    remaining_cost: float | None = None
    currency: str | None = None
    note: str | None = None


class PositionPage(BaseModel):
    success: bool = True
    items: list[PositionSummary]
    total: int
    page: int
    per_page: int
    symbols: list[str]
    as_of: str
    complete: bool
    errors: dict[str, str]


class PositionDetailResponse(BaseModel):
    success: bool = True
    position: PositionDetail
    as_of: str
