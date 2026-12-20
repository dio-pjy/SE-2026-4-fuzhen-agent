"""模拟工具层（对应设计 M-TOOL，含 T1–T4）。

统一请求 / 响应信封：
  {"ok": bool, "trace_id": str, "error_code": str | None, "message": str, "data": dict}
写操作必须携带有效 confirmation_id；失败自动重试 1 次（仅 TOOL_ERROR / TOOL_TIMEOUT）。
每次调用（含重试）都会记录到 self.logs，供演示面板与测试使用。
"""
from __future__ import annotations

import os
from collections import deque
from datetime import date, datetime, time, timedelta
from typing import Any, Callable

from .confirmation import ConfirmationManager
from .data_store import DataStore
from .parsing import time_from_hhmm

RETRYABLE_CODES = {"TOOL_ERROR", "TOOL_TIMEOUT"}
WRITE_ACTIONS = {
    "submit_booking",
    "modify_booking",
    "cancel_booking",
    "create_reminders",
    "notify_family",
}


class ToolFailure(Exception):
    def __init__(self, code: str, message: str, data: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data or {}


class FaultInjector:
    """演示 / 测试用故障注入：按 (tool, action) 顺序弹出错误码。"""

    def __init__(self) -> None:
        self._queues: dict[tuple[str, str], deque[str]] = {}

    @classmethod
    def from_env(cls) -> "FaultInjector":
        injector = cls()
        spec = os.getenv("MOCK_FAULT", "").strip()
        if spec:
            for part in spec.split(";"):
                fields = part.strip().split(":")
                if len(fields) >= 3:
                    count = 1
                    if len(fields) >= 4 and fields[3].isdigit():
                        count = max(1, int(fields[3]))
                    injector.arm(fields[0], fields[1], fields[2], count)
        return injector

    def arm(self, tool: str, action: str, error_code: str = "TOOL_ERROR", count: int = 1) -> None:
        key = (tool, action)
        self._queues.setdefault(key, deque()).extend([error_code] * max(1, count))

    def checkout(self, tool: str, action: str) -> str | None:
        queue = self._queues.get((tool, action))
        if not queue:
            return None
        return queue.popleft()

    def clear(self) -> None:
        self._queues.clear()

    def pending_count(self, tool: str | None = None, action: str | None = None) -> int:
        if tool is None:
            return sum(len(queue) for queue in self._queues.values())
        return len(self._queues.get((tool, action or ""), ()))


def _ok(data: dict, message: str = "") -> dict:
    return {"ok": True, "error_code": None, "message": message, "data": data}


def _err(code: str, message: str, data: dict | None = None) -> dict:
    return {"ok": False, "error_code": code, "message": message, "data": data or {}}


class ToolRouter:
    def __init__(
        self,
        store: DataStore,
        confirmations: ConfirmationManager,
        injector: FaultInjector | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store
        self.confirmations = confirmations
        self.injector = injector or FaultInjector()
        self._now = now_fn or datetime.now
        self.logs: list[dict] = []
        self._trace_seq = 0

    def _next_trace_id(self) -> str:
        self._trace_seq += 1
        return f"T-{self._trace_seq:04d}"

    def _log(
        self,
        *,
        trace_id: str,
        tool: str,
        action: str,
        params: dict,
        confirmation_id: str | None,
        response: dict,
        attempt: int,
    ) -> None:
        self.logs.append(
            {
                "trace_id": trace_id,
                "timestamp": self._now().isoformat(timespec="seconds"),
                "tool": tool,
                "action": action,
                "params": params,
                "confirmation_id": confirmation_id,
                "response": response,
                "status": "ok" if response.get("ok") else "error",
                "error_code": response.get("error_code"),
                "attempt": attempt,
            }
        )

    @staticmethod
    def _guard_params(params: dict, required: list[str]) -> None:
        missing = [key for key in required if params.get(key) in (None, "")]
        if missing:
            raise ToolFailure("INVALID_PARAM", f"缺少必要参数：{', '.join(missing)}")

    # ---------- 对外统一入口 ----------
    def call(
        self,
        tool: str,
        action: str,
        params: dict | None = None,
        confirmation_id: str | None = None,
    ) -> dict:
        params = params or {}
        if action in WRITE_ACTIONS:
            if not self.confirmations.validate(confirmation_id, action, params):
                trace_id = self._next_trace_id()
                response = _err(
                    "NOT_CONFIRMED",
                    "该操作需要先获得您的明确确认，未执行任何写操作",
                )
                response["trace_id"] = trace_id
                self._log(
                    trace_id=trace_id, tool=tool, action=action, params=params,
                    confirmation_id=confirmation_id, response=response, attempt=1,
                )
                return response

        final_response: dict | None = None
        for attempt in (1, 2):
            trace_id = self._next_trace_id()
            injected = self.injector.checkout(tool, action)
            if injected:
                response = _err(injected, self._fault_message(injected))
            else:
                try:
                    response = self._dispatch(tool, action, params)
                except ToolFailure as exc:
                    response = _err(exc.code, exc.message, exc.data)
                except Exception as exc:  # 防御性兜底：工具内部异常不直接抛给界面
                    response = _err("TOOL_ERROR", f"工具内部错误：{exc}")
            response["trace_id"] = trace_id
            self._log(
                trace_id=trace_id, tool=tool, action=action, params=params,
                confirmation_id=confirmation_id, response=response, attempt=attempt,
            )
            final_response = response
            if response["ok"]:
                break
            if response["error_code"] in RETRYABLE_CODES and attempt == 1:
                continue
            break
        assert final_response is not None
        return final_response

    @staticmethod
    def _fault_message(code: str) -> str:
        mapping = {
            "TOOL_ERROR": "工具内部出错（模拟）",
            "TOOL_TIMEOUT": "工具调用超时（模拟）",
            "BOOKING_FAILED": "预约提交失败（模拟）",
            "NO_SLOT": "暂无可预约时段（模拟）",
        }
        return mapping.get(code, f"工具调用失败（{code}）")

    def _dispatch(self, tool: str, action: str, params: dict) -> dict:
        handlers: dict[tuple[str, str], Callable[[dict], dict]] = {
            ("T1_appointment", "query_slots"): self._t1_query_slots,
            ("T1_appointment", "submit_booking"): self._t1_submit_booking,
            ("T1_appointment", "modify_booking"): self._t1_modify_booking,
            ("T1_appointment", "cancel_booking"): self._t1_cancel_booking,
            ("T2_schedule", "query_schedule"): self._t2_query_schedule,
            ("T2_schedule", "create_reminders"): self._t2_create_reminders,
            ("T3_travel", "plan_departure"): self._t3_plan_departure,
            ("T4_notify", "notify_family"): self._t4_notify_family,
        }
        handler = handlers.get((tool, action))
        if handler is None:
            raise ToolFailure("INVALID_PARAM", f"不支持的工具操作：{tool}.{action}")
        return handler(params)

    # ---------- T1 预约工具 ----------
    def _t1_query_slots(self, params: dict) -> dict:
        self._guard_params(params, ["hospital_id", "department_id", "date"])
        hospital = self.store.get_hospital(params["hospital_id"])
        department = self.store.get_department(params["department_id"])
        if not hospital or not department:
            raise ToolFailure("NOT_FOUND", "医院或科室不存在")
        if department["hospital_id"] != hospital["id"]:
            raise ToolFailure("INVALID_PARAM", "科室不属于该医院")
        try:
            date.fromisoformat(params["date"])
        except ValueError as exc:
            raise ToolFailure("INVALID_PARAM", "日期格式应为 YYYY-MM-DD") from exc
        slots = self.store.query_slots(hospital["id"], department["id"], params["date"])
        if not slots:
            return _err("NO_SLOT", f"{params['date']} 暂无可预约时段", data={"slots": []})
        return _ok({"slots": slots}, f"共找到 {len(slots)} 个可预约时段")

    def _t1_submit_booking(self, params: dict) -> dict:
        self._guard_params(params, ["slot_id"])
        appointment = self.store.create_appointment(params["slot_id"])
        if not appointment:
            raise ToolFailure("BOOKING_FAILED", "预约提交失败：号源不存在或已被占用")
        return _ok(appointment, "预约成功（模拟）")

    def _t1_modify_booking(self, params: dict) -> dict:
        self._guard_params(params, ["appointment_id", "new_slot_id"])
        appointment = self.store.modify_appointment(params["appointment_id"], params["new_slot_id"])
        if not appointment:
            raise ToolFailure("BOOKING_FAILED", "改约失败：原预约或新号源不可用")
        return _ok(appointment, "改约成功（模拟）")

    def _t1_cancel_booking(self, params: dict) -> dict:
        self._guard_params(params, ["appointment_id"])
        appointment = self.store.cancel_appointment(params["appointment_id"])
        if not appointment:
            raise ToolFailure("NOT_FOUND", "预约不存在或已取消")
        return _ok(
            {"appointment_id": appointment["appointment_id"], "status": "CANCELED"},
            "预约已取消（模拟），关联提醒已同步取消",
        )

    # ---------- T2 日程工具 ----------
    def _t2_query_schedule(self, params: dict) -> dict:
        self._guard_params(params, ["user_id", "date"])
        try:
            date.fromisoformat(params["date"])
        except ValueError as exc:
            raise ToolFailure("INVALID_PARAM", "日期格式应为 YYYY-MM-DD") from exc
        events = self.store.query_events(params["user_id"], params["date"])
        return _ok({"events": events}, "已查询日程（模拟）")

    def _t2_create_reminders(self, params: dict) -> dict:
        self._guard_params(params, ["user_id", "appointment_id", "reminders"])
        if params["user_id"] != self.store.user_id:
            raise ToolFailure("NOT_FOUND", "用户不存在")
        appointment = self.store.get_appointment(params["appointment_id"])
        if not appointment:
            raise ToolFailure("NOT_FOUND", "预约不存在")
        reminders = params["reminders"]
        if not isinstance(reminders, list) or not reminders:
            raise ToolFailure("INVALID_PARAM", "提醒列表不能为空")
        for item in reminders:
            if item.get("type") not in {"appointment", "departure"}:
                raise ToolFailure("INVALID_PARAM", "提醒类型必须为 appointment 或 departure")
            if not item.get("title"):
                raise ToolFailure("INVALID_PARAM", "提醒标题不能为空")
            try:
                datetime.fromisoformat(item["trigger_time"])
            except (KeyError, ValueError) as exc:
                raise ToolFailure("INVALID_PARAM", "提醒时间格式不正确") from exc
        created = self.store.create_reminders(params["appointment_id"], reminders)
        if not created:
            raise ToolFailure("TOOL_ERROR", "提醒创建失败")
        return _ok({"reminders": created}, "提醒创建成功（模拟）")

    # ---------- T3 出行工具 ----------
    def _t3_plan_departure(self, params: dict) -> dict:
        self._guard_params(params, ["origin", "hospital_id", "appointment_time", "transport"])
        hospital = self.store.get_hospital(params["hospital_id"])
        if not hospital:
            raise ToolFailure("NOT_FOUND", "医院不存在")
        try:
            appointment_dt = datetime.fromisoformat(params["appointment_time"])
        except ValueError as exc:
            raise ToolFailure("INVALID_PARAM", "预约时间格式不正确") from exc
        route = self.store.get_route(hospital["id"], params["transport"])
        buffer = self.store.get_buffer(params["transport"])
        if not route or buffer is None:
            raise ToolFailure("INVALID_PARAM", f"暂不支持“{params['transport']}”的出行规划")
        depart_dt = appointment_dt - timedelta(minutes=route["duration_min"] + buffer)
        origin_address = self.store.resolve_origin(params["origin"])
        explanation = (
            f"预约 {appointment_dt.strftime('%H:%M')}，{params['transport']}预计 {route['duration_min']} 分钟，"
            f"预留 {buffer} 分钟缓冲，建议 {depart_dt.strftime('%H:%M')} 出发"
        )
        return _ok(
            {
                "origin_address": origin_address,
                "distance_km": route["distance_km"],
                "transport": params["transport"],
                "estimated_minutes": route["duration_min"],
                "buffer_minutes": buffer,
                "depart_time": depart_dt.isoformat(timespec="seconds"),
                "explanation": explanation,
            },
            "已生成出行建议（模拟）",
        )

    # ---------- T4 家属通知工具 ----------
    def _t4_notify_family(self, params: dict) -> dict:
        self._guard_params(params, ["contact_id", "appointment_id", "content"])
        contact = self.store.get_contact(params["contact_id"])
        appointment = self.store.get_appointment(params["appointment_id"])
        if not contact:
            raise ToolFailure("NOT_FOUND", "通知对象不存在")
        if not appointment or appointment["status"] == "CANCELED":
            raise ToolFailure("NOT_FOUND", "预约不存在或已取消，不能发送通知")
        notification = self.store.create_notification(
            params["contact_id"], params["appointment_id"], params["content"]
        )
        if not notification:
            raise ToolFailure("TOOL_ERROR", "通知发送失败（模拟）")
        return _ok(
            {
                "notification_id": notification["notification_id"],
                "status": notification["status"],
                "channel": notification["channel"],
                "sent_at": notification["sent_at"],
            },
            "通知已发送（模拟站内信）",
        )
