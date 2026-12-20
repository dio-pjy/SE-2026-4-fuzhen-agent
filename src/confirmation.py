"""确认管理（对应设计 M-CONFIRM）。

关键操作必须先 create_pending，经用户明确确认后 approve 签发一次性令牌；
工具层 validate 校验令牌与操作 / 参数是否一致，只有校验通过才执行写操作。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable


def _canonical_params(params: dict) -> str:
    return json.dumps(params, ensure_ascii=False, sort_keys=True, default=str)


def _params_hash(params: dict) -> str:
    return hashlib.sha256(_canonical_params(params).encode("utf-8")).hexdigest()


@dataclass
class PendingAction:
    pending_id: str
    scope: str
    tool: str | None
    action: str
    params: dict
    display: dict
    purpose: str = ""
    status: str = "pending"  # pending / approved / rejected / canceled
    created_at: datetime = field(default_factory=datetime.now)


@dataclass
class ConfirmationToken:
    token_id: str
    pending_id: str
    scope: str
    params_hash: str
    used: bool = False
    used_at: datetime | None = None
    created_at: datetime = field(default_factory=datetime.now)


class ConfirmationManager:
    def __init__(self, now_fn: Callable[[], datetime] | None = None) -> None:
        self._now = now_fn or datetime.now
        self._pending: dict[str, PendingAction] = {}
        self._tokens: dict[str, ConfirmationToken] = {}
        self._pending_seq = 0
        self._token_seq = 0

    def create_pending(
        self,
        *,
        scope: str,
        tool: str | None,
        action: str,
        params: dict,
        display: dict,
        purpose: str = "",
    ) -> PendingAction:
        self._pending_seq += 1
        pending = PendingAction(
            pending_id=f"CF-{self._pending_seq:04d}",
            scope=scope,
            tool=tool,
            action=action,
            params=params,
            display=display,
            purpose=purpose,
            created_at=self._now(),
        )
        self._pending[pending.pending_id] = pending
        return pending

    def get_pending(self, pending_id: str | None) -> PendingAction | None:
        if not pending_id:
            return None
        return self._pending.get(pending_id)

    def approve(self, pending_id: str) -> str | None:
        pending = self._pending.get(pending_id)
        if not pending or pending.status != "pending":
            return None
        pending.status = "approved"
        self._token_seq += 1
        token = ConfirmationToken(
            token_id=f"CT-{self._token_seq:04d}",
            pending_id=pending.pending_id,
            scope=pending.scope,
            params_hash=_params_hash(pending.params),
            created_at=self._now(),
        )
        self._tokens[token.token_id] = token
        return token.token_id

    def reject(self, pending_id: str) -> bool:
        pending = self._pending.get(pending_id)
        if not pending or pending.status != "pending":
            return False
        pending.status = "rejected"
        return True

    def validate(self, token_id: str | None, scope: str, params: dict) -> bool:
        if not token_id:
            return False
        token = self._tokens.get(token_id)
        if not token or token.used:
            return False
        if token.scope != scope:
            return False
        if token.params_hash != _params_hash(params):
            return False
        token.used = True
        token.used_at = self._now()
        return True

    def cancel_pending(self, pending_id: str | None) -> None:
        pending = self.get_pending(pending_id)
        if pending and pending.status == "pending":
            pending.status = "canceled"

    def cancel_all_pending(self) -> None:
        for pending in self._pending.values():
            if pending.status == "pending":
                pending.status = "canceled"

    def pending_actions(self) -> list[PendingAction]:
        return [pending for pending in self._pending.values() if pending.status == "pending"]

    def issued_token_count(self) -> int:
        return len(self._tokens)
