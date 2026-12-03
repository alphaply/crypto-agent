from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from backend.utils.polymarket import PolymarketSettings
from backend.utils.run_schedule import RunScheduleRule, DcaSchedule
from backend.utils.management_policy import ManagementScope
from backend.app.schemas.news import NewsSettings, PricingSyncSettings
from backend.app.schemas.notifications import NotificationSettings


class LoginRequest(BaseModel):
    password: str


class SetupApplyRequest(BaseModel):
    admin_password: str
    jwt_secret: str
    config_master_key: str
    jwt_expire_hours: int = 8
    port: int = 7860
    timezone: str = "Asia/Shanghai"
    run_scheduler_in_web: bool = True


class TemporaryChatRuntimeRequest(BaseModel):
    exchange_profile_id: str
    market_type: Literal["spot", "swap"] = "spot"
    symbol: str
    llm_provider_id: str
    temperature: float | None = None
    global_requirement: str | None = None
    system_prompt_role: Literal["system", "user"] | None = None
    read_only: bool = True


class CreateSessionRequest(BaseModel):
    mode: Literal["task", "temporary"] = "task"
    config_id: str | None = None
    title: str | None = None
    runtime: TemporaryChatRuntimeRequest | None = None


class ForkSessionRequest(BaseModel):
    message_index: int = Field(ge=0)
    content: str = Field(min_length=1, max_length=12000)


class ChatStreamRequest(BaseModel):
    message: str | None = Field(default=None, max_length=12000)
    approval: bool | None = None
    retry: bool = False
    replace_last: bool = False


class BulkDeleteSessionsRequest(BaseModel):
    ids: list[str] = Field(default_factory=list)


class ShortMemoryKey(BaseModel):
    config_id: str
    bucket_start: str


class DeleteShortMemoriesRequest(BaseModel):
    symbol: str | None = None
    config_id: str | None = None
    bucket_start_from: str | None = None
    bucket_start_to: str | None = None
    buckets: list[ShortMemoryKey] = Field(default_factory=list)


class SecretUpdate(BaseModel):
    value: str | None = None
    clear: bool = False


class GlobalSecretsPayload(BaseModel):
    global_blockbeats_api_key: SecretUpdate = Field(default_factory=SecretUpdate)
    global_binance_api_key: SecretUpdate = Field(default_factory=SecretUpdate)
    global_binance_secret: SecretUpdate = Field(default_factory=SecretUpdate)
    global_okx_api_key: SecretUpdate = Field(default_factory=SecretUpdate)
    global_okx_secret: SecretUpdate = Field(default_factory=SecretUpdate)
    global_okx_passphrase: SecretUpdate = Field(default_factory=SecretUpdate)
    langchain_api_key: SecretUpdate = Field(default_factory=SecretUpdate)
    global_summarizer_api_key: SecretUpdate = Field(default_factory=SecretUpdate)
    notify_serverchan_sendkey: SecretUpdate = Field(default_factory=SecretUpdate)
    notify_pushplus_token: SecretUpdate = Field(default_factory=SecretUpdate)
    notify_webhook_url: SecretUpdate = Field(default_factory=SecretUpdate)
    notify_webhook_secret: SecretUpdate = Field(default_factory=SecretUpdate)


class ConfigGlobalPayload(BaseModel):
    news: NewsSettings = Field(default_factory=NewsSettings)
    pricing_sync: PricingSyncSettings = Field(default_factory=PricingSyncSettings)
    polymarket: PolymarketSettings = Field(default_factory=PolymarketSettings)
    notifications: NotificationSettings = Field(default_factory=NotificationSettings)
    leverage: int = 20
    enable_scheduler: bool = True
    trading_mode: str = "REAL"
    langchain_tracing: bool = False
    langchain_project: str = "crypto-agent"
    llm_timeout_seconds: float = 120.0
    llm_max_retries: int = 2
    global_summarizer_model: str = ""
    global_summarizer_api_base: str = ""
    market_timeframes: list[str] = Field(default_factory=lambda: ["15m", "1h", "4h", "1d", "1w"])
    secrets: GlobalSecretsPayload = Field(default_factory=GlobalSecretsPayload)


class AgentSecretsPayload(BaseModel):
    api_key: SecretUpdate = Field(default_factory=SecretUpdate)
    secret: SecretUpdate = Field(default_factory=SecretUpdate)
    passphrase: SecretUpdate = Field(default_factory=SecretUpdate)
    binance_api_key: SecretUpdate = Field(default_factory=SecretUpdate)
    binance_secret: SecretUpdate = Field(default_factory=SecretUpdate)
    okx_api_key: SecretUpdate = Field(default_factory=SecretUpdate)
    okx_secret: SecretUpdate = Field(default_factory=SecretUpdate)
    summarizer_api_key: SecretUpdate = Field(default_factory=SecretUpdate)


class LlmProviderSecretsPayload(BaseModel):
    api_key: SecretUpdate = Field(default_factory=SecretUpdate)


class ExchangeProfileSecretsPayload(BaseModel):
    api_key: SecretUpdate = Field(default_factory=SecretUpdate)
    secret: SecretUpdate = Field(default_factory=SecretUpdate)
    passphrase: SecretUpdate = Field(default_factory=SecretUpdate)


class AgentSummarizerPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str | None = None
    api_base: str | None = None
    temperature: float | None = None
    strategy_prompt_file: str | None = None
    short_memory_prompt_file: str | None = None
    strategy_prompt: str | None = None
    short_memory_prompt: str | None = None


class ConfigAgentPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    config_id: str
    title: str | None = None
    symbol: str = ""
    symbols: list[str] | None = None
    enabled: bool = True
    notify_on_fill: bool | None = None
    mode: str = "STRATEGY"
    exit_mode: Literal["attached_required", "attached_optional", "independent_exits"] | None = None
    position_management_policy: Literal['strict_owned', 'exclusive_scope', 'visible_first_claim'] | None = None
    management_scopes: list[ManagementScope] | None = Field(default=None, max_length=30)
    model: str = ""
    api_base: str | None = None
    temperature: float | None = None
    prompt_file: str | None = None
    run_interval: int | None = None
    run_schedule: list[RunScheduleRule] = Field(default_factory=list, max_length=20)
    leverage: int | None = None
    market_timeframes: list[str] | None = None
    market_profile: Literal["legacy", "hourly", "spot"] | None = None
    dca_schedule: DcaSchedule | None = None
    exchange: str | None = None
    market_type: str | None = None
    dca_amount: float | None = None
    dca_budget: float | None = None
    dca_freq: str | None = None
    dca_time: str | None = None
    dca_weekday: int | None = None
    initial_cost: float | None = None
    initial_qty: float | None = None
    extra_body: dict = Field(default_factory=dict)
    system_prompt_role: Literal["system", "user"] | None = None
    llm_provider_id: str | None = None
    fallback_llm_provider_ids: list[str] = Field(default_factory=list)
    fallback_models: list[dict[str, Any]] = Field(default_factory=list)
    summarizer_provider_id: str | None = None
    exchange_profile_id: str | None = None
    summarizer: AgentSummarizerPayload = Field(default_factory=AgentSummarizerPayload)
    secrets: AgentSecretsPayload = Field(default_factory=AgentSecretsPayload)

    @model_validator(mode="after")
    def require_market_target(self):
        if self.mode.upper() != "SPOT_DCA" and not self.symbol.strip():
            raise ValueError("symbol is required for non-spot tasks")
        return self


class LlmProviderPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    provider_id: str
    name: str
    model: str
    api_base: str | None = None
    temperature: float | None = None
    role: str = "llm"
    extra_body: dict = Field(default_factory=dict)
    compatibility_mode: Literal["auto", "openai", "anthropic", "deepseek"] = "auto"
    thinking_enabled: bool | None = None
    reasoning_effort: str | None = None
    system_prompt_role: Literal["system", "user"] = "system"
    api_protocol: Literal["chat", "decisions"] = "chat"
    decisions_api: Literal["bai", "typesafe"] = "bai"
    models_dev_provider_id: str = ""
    models_dev_model_id: str = ""
    pricing_mode: Literal["manual", "models_dev"] = "manual"
    input_price_per_m: float | None = Field(None, ge=0)
    output_price_per_m: float | None = Field(None, ge=0)
    cache_read_price_per_m: float | None = Field(None, ge=0)
    cache_write_price_per_m: float | None = Field(None, ge=0)
    pricing_currency: str | None = "USD"
    secrets: LlmProviderSecretsPayload = Field(default_factory=LlmProviderSecretsPayload)


class ExchangeProfilePayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    profile_id: str
    name: str
    exchange: str
    market_type: str | None = "swap"
    physical_account_id: str | None = Field(default=None, max_length=200)
    secrets: ExchangeProfileSecretsPayload = Field(default_factory=ExchangeProfileSecretsPayload)


class SaveConfigRequest(BaseModel):
    globals: ConfigGlobalPayload
    agents: list[ConfigAgentPayload] = Field(default_factory=list)
    llm_providers: list[LlmProviderPayload] = Field(default_factory=list)
    exchange_profiles: list[ExchangeProfilePayload] = Field(default_factory=list)


class FullImportRequest(BaseModel):
    data: dict
    write_env: bool = False


class PromptSaveRequest(BaseModel):
    name: str
    content: str = ""


class PromptDeleteRequest(BaseModel):
    name: str


class PricingSaveRequest(BaseModel):
    model: str
    input_price: float = 0
    output_price: float = 0
    currency: str = "USD"


class PricingDeleteRequest(BaseModel):
    model: str


class GenerateDailySummaryRequest(BaseModel):
    config_id: str
    date: str


class GenerateShortMemoryRequest(BaseModel):
    config_id: str
    bucket_start: str | None = None


class UpdateShortMemoryRequest(BaseModel):
    config_id: str
    bucket_start: str
    market_summary: str = ""
    position_summary: str | None = None


class UpdateDailySummaryRequest(BaseModel):
    date: str
    config_id: str
    summary: str


class DeleteDailySummaryRequest(BaseModel):
    date: str
    config_id: str


class CleanHistoryRequest(BaseModel):
    symbol: str


class UpdatePositionProtectionRequest(BaseModel):
    config_id: str
    symbol: str
    side: Literal["LONG", "SHORT"]
    stop_loss: float | None = Field(None, gt=0, allow_inf_nan=False)
    take_profit: float | None = Field(None, gt=0, allow_inf_nan=False)
    clear_stop_loss: bool = False
    clear_take_profit: bool = False
    expected_revision: int | None = Field(None, ge=0)


class NotificationTestRequest(BaseModel):
    channel: Literal["serverchan", "pushplus", "webhook", "all"] = "all"
    notifications: NotificationSettings | None = None
    secrets: dict[str, SecretUpdate | str] | None = None

