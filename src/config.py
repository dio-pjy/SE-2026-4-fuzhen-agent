"""应用配置：只从环境变量 / .env 读取，禁止把密钥写入代码或提交仓库。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    api_key: str = os.getenv("DEEPSEEK_API_KEY", "").strip()
    base_url: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip()
    model: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip()
    demo_mode: str = os.getenv("APP_DEMO_MODE", "local").strip()

    @property
    def llm_enabled(self) -> bool:
        return bool(self.api_key)


settings = Settings()
