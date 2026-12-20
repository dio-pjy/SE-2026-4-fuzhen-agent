"""DeepSeek 适配层（OpenAI 兼容接口）。

设计约束：大模型只负责“理解口语 + 生成自然语言”，不直接执行关键操作；
关键操作由编排层的状态机与确认机制控制。调用失败时由编排层降级到规则引擎。
"""
from __future__ import annotations

from typing import Iterable

from .config import settings


def is_llm_configured() -> bool:
    return settings.llm_enabled


def chat(
    messages: Iterable[dict],
    *,
    temperature: float = 0.2,
    max_tokens: int = 800,
    timeout: float = 20.0,
) -> str:
    """调用 DeepSeek，返回纯文本。未配置密钥或调用失败时抛出异常。"""
    if not settings.llm_enabled:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY，请使用规则引擎兜底")

    from openai import OpenAI

    client = OpenAI(
        api_key=settings.api_key,
        base_url=settings.base_url,
        timeout=timeout,
    )
    response = client.chat.completions.create(
        model=settings.model,
        messages=list(messages),
        temperature=temperature,
        max_tokens=max_tokens,
    )
    content = response.choices[0].message.content
    return content or ""
