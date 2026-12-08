"""Order fill notification settings schemas."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


class NotificationSettings(BaseModel):
    enabled: bool = False
    serverchan_enabled: bool = False
    pushplus_enabled: bool = False
    pushplus_topic: str = Field(default="", max_length=120)
    pushplus_template: Literal["html", "markdown"] = "html"
    webhook_enabled: bool = False
    webhook_headers: dict[str, str] = Field(default_factory=dict)
    notify_real: bool = True
    notify_spot: bool = True
    notify_mock: bool = False
    notify_llm_error: bool = True


def default_notification_settings() -> dict:
    return NotificationSettings().model_dump()
