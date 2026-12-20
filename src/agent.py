"""对话编排与状态机（对应设计 M-DLG，并协调 M-NLU / M-SLOT / M-PLAN / M-CONFIRM 等模块）。

核心原则：
- 7 项必问信息未齐全时不查询、不预约、不生成结果；
- 关键写操作必须经确认卡片与一次性确认令牌；
- 异常不终止对话，而是说明原因并提供可选方案；
- 大模型只用于理解口语，关键流程由本状态机与规则控制。
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from typing import Any

from .config import settings
from .confirmation import ConfirmationManager, PendingAction
from .data_store import DataStore
from .nlu import BOOL_FIELDS, NLU, NLUResult
from .parsing import (
    cn_to_int,
    compact,
    format_date_cn,
    format_datetime_cn,
    format_slot_label,
    parse_choice,
    parse_date,
    parse_time,
    parse_yes_no,
    time_from_hhmm,
)
from .planner import Plan, build_plan
from .safety import (
    BOUNDARY_MESSAGE,
    EMERGENCY_MESSAGE,
    HUMAN_HELP_MESSAGE,
    SafetyGuard,
)
from .tools import FaultInjector, RETRYABLE_CODES, ToolRouter

FIELD_ORDER = [
    "hospital",
    "department",
    "expected_date",
    "accept_other_date",
    "need_family_accompany",
    "need_departure_reminder",
    "need_notify_family",
]

FIELD_LABELS = {
    "hospital": "就诊医院",
    "department": "就诊科室",
    "expected_date": "期望日期",
    "accept_other_date": "是否接受其他日期",
    "need_family_accompany": "是否需要家属陪同",
    "need_departure_reminder": "是否需要出行提醒",
    "need_notify_family": "是否需要通知家属",
    "transport": "交通方式",
}

FIELD_QUESTIONS = {
    "hospital": "请问您要去哪家医院复诊？比如“第一人民医院”或“市中医院”。",
    "department": "请问您要挂哪个科室？比如“心内科”或“老年病科”。",
    "expected_date": "请问您希望哪一天去复诊？可以说“12月23日”或“下周三”。",
    "accept_other_date": "如果这一天没有号，您能接受其他日期吗？可以回答“可以”，或“只能这一天”。",
    "need_family_accompany": "复诊时需要家人陪您一起去吗？",
    "need_departure_reminder": "需要我在出发前提醒您吗？",
    "need_notify_family": "需要我把复诊时间通知家人吗？",
}

_CRITICAL_STEPS = {"S1", "S2", "S4", "S6"}
_EXPECTED_STEP_NAMES = {
    "S1": "查询可预约日期",
    "S2": "选择复诊时间",
    "S3": "生成复诊材料清单",
    "S4": "检查日程冲突",
    "S5": "生成出发时间建议",
    "S6": "确认并提交预约",
    "S7": "创建复诊提醒",
    "S8": "通知指定家属",
}

_EXPLICIT_START_WORDS = {
    "开始",
    "开始吧",
    "开始办理",
    "按这个办",
    "按这个计划办",
    "就按这个",
    "就按这个办",
    "执行",
    "执行计划",
    "办理吧",
    "开始执行",
    "按这个计划",
    "按这个计划办吧",
    "先按这个计划",
    "先按这个计划办吧",
    "按这个来",
}
_GENERIC_START_WORDS = {"好", "好的", "好吧", "可以", "行", "没问题", "嗯", "对", "是的"}


class Agent:
    def __init__(
        self,
        store: DataStore | None = None,
        *,
        use_llm: bool | None = None,
        today_provider=None,
        fault_injector: FaultInjector | None = None,
    ) -> None:
        self.store = store or DataStore()
        self.use_llm = settings.llm_enabled if use_llm is None else use_llm
        self._today_provider = today_provider or date.today
        self.today = self._today_provider()
        self.confirmations = ConfirmationManager()
        self.fault_injector = fault_injector or FaultInjector.from_env()
        self.tools = ToolRouter(self.store, self.confirmations, self.fault_injector)
        self.safety = SafetyGuard()
        self.nlu = NLU(self.store, use_llm=self.use_llm)

        self.stage = "collecting"
        self.messages: list[dict] = []
        self.fields: dict[str, Any] = {key: None for key in FIELD_ORDER}
        self.awaiting_field: str | None = None
        self.answer_history: list[str] = []
        self.family_contact: str | None = None
        self.transport: str = self.store.default_transport
        self.skip_steps: set[str] = set()

        self.plan: Plan | None = None
        self.plan_seq = 0
        self.selected_slot: dict | None = None
        self.candidate_slots: list[dict] = []
        self.materials: list[str] = []
        self.travel: dict | None = None
        self.appointment: dict | None = None
        self.reminders: list[dict] = []
        self.notification: dict | None = None
        self.result_card: dict | None = None

        self.pending_id: str | None = None
        self.resume_stage_after_cancel: str | None = None
        self.retry_context: dict | None = None
        self.other_date_context: dict | None = None
        self.reschedule_date: date | None = None
        self.reschedule_new_slot: dict | None = None

        self._say(
            "您好！我是复诊办理助手。本演示中的预约、提醒和通知均为本地模拟，"
            "不提供疾病诊断或用药建议。请告诉我您想怎么安排复诊，我会一次只问一个问题。"
        )

    # ------------------------------------------------------------------ 基础属性
    @property
    def pending(self) -> PendingAction | None:
        pending = self.confirmations.get_pending(self.pending_id)
        if pending and pending.status == "pending":
            return pending
        return None

    @property
    def confirmation_card(self) -> dict | None:
        pending = self.pending
        if not pending:
            return None
        display = dict(pending.display)
        display["pending_id"] = pending.pending_id
        display.setdefault("title", "确认卡片")
        display.setdefault("confirm_label", "确认")
        display.setdefault("reject_label", "返回修改")
        display.setdefault("fields", [])
        return display

    @property
    def plan_rows(self) -> list[dict]:
        return self.plan.rows() if self.plan else []

    # ------------------------------------------------------------------ 消息与工具
    def _say(self, text: str) -> None:
        self.messages.append({"role": "assistant", "content": text})

    def _new_messages(self, start: int) -> list[str]:
        return [
            item["content"]
            for item in self.messages[start:]
            if item["role"] == "assistant"
        ]

    def _extract(self, text: str, awaiting_field: str | None = None) -> NLUResult:
        return self.nlu.parse(
            text,
            base_date=self.today,
            awaiting_field=awaiting_field,
            fields=self.fields,
        )

    def _missing_fields(self) -> list[str]:
        return [field for field in FIELD_ORDER if self.fields.get(field) is None]

    def _all_fields_complete(self) -> bool:
        return not self._missing_fields()

    def _ask_field(self, field: str) -> None:
        self.awaiting_field = field
        self._say(FIELD_QUESTIONS[field])

    def _ask_next_field(self) -> None:
        missing = self._missing_fields()
        if missing:
            self._ask_field(missing[0])
        else:
            self._finalize_collection()

    def _set_field(self, field: str, value: Any) -> bool:
        if self.fields.get(field) == value:
            return False
        self.fields[field] = value
        if field in self.answer_history:
            self.answer_history.remove(field)
        self.answer_history.append(field)
        return True

    def _clear_field(self, field: str) -> None:
        while field in self.answer_history:
            self.answer_history.remove(field)
        self.fields[field] = None

    def _hospital_name(self, hospital_id: str | None = None) -> str:
        hospital = self.store.get_hospital(hospital_id or self.fields.get("hospital"))
        return hospital["name"] if hospital else "（未确定医院）"

    def _department_name(self, department_id: str | None = None) -> str:
        department = self.store.get_department(department_id or self.fields.get("department"))
        return department["name"] if department else "（未确定科室）"

    @staticmethod
    def _contact_label(contact: dict) -> str:
        name = contact.get("name", "家属").replace("（模拟）", "")
        return f"{name}（{contact.get('relation', '家属')}，模拟）"

    def _slot_datetime(self, slot: dict) -> datetime:
        return datetime.combine(
            date.fromisoformat(slot["date"]),
            time_from_hhmm(slot["time"]),
        )

    @staticmethod
    def _conflict_from_events(events: list[dict], slot: dict) -> dict | None:
        slot_date = date.fromisoformat(slot["date"])
        start = datetime.combine(slot_date, time_from_hhmm(slot["time"]))
        end = start + timedelta(minutes=60)
        for event in events:
            event_start = datetime.combine(slot_date, time_from_hhmm(event["start"]))
            event_end = datetime.combine(slot_date, time_from_hhmm(event["end"]))
            if start < event_end and event_start < end:
                return event
        return None

    # ------------------------------------------------------------------ 对外入口
    def handle_user_text(self, text: str) -> list[str]:
        text = (text or "").strip()
        if not text:
            return []
        self.messages.append({"role": "user", "content": text})
        start = len(self.messages)
        self.today = self._today_provider()

        safety = self.safety.check(text)
        if safety.category == "emergency":
            self._halt_for_emergency()
            return self._new_messages(start)

        if safety.category == "boundary":
            self._say(BOUNDARY_MESSAGE)
            if self._is_human_help(text):
                self._say(HUMAN_HELP_MESSAGE)
            return self._new_messages(start)

        if self._is_human_help(text):
            self.request_human_help()
            return self._new_messages(start)

        if self.stage in {"done", "canceled", "halted_emergency"}:
            self._handle_end_state(text)
            return self._new_messages(start)

        if self._is_small_talk(text):
            if self.stage == "confirming":
                self._say("您好！当前还有一个待确认的操作，请您确认或返回修改。")
            elif self.stage == "collecting" and self.awaiting_field:
                self._say("您好！我们继续。")
                self._ask_field(self.awaiting_field)
            else:
                self._say("您好！请继续告诉我您的复诊安排。")
            return self._new_messages(start)

        if self.stage == "confirming":
            self._handle_confirming_text(text)
            return self._new_messages(start)

        if self._is_cancel_task(text):
            self._request_cancel_task()
            return self._new_messages(start)

        if self._is_back_command(text):
            self._handle_back()
            return self._new_messages(start)

        if self.stage == "collecting":
            self._handle_collecting(text)
        elif self.stage == "plan_review":
            self._handle_plan_review(text)
        elif self.stage == "choosing_slot":
            self._handle_choosing_slot(text)
        elif self.stage == "awaiting_other_date_consent":
            self._handle_other_date_consent(text)
        elif self.stage == "retry":
            self._handle_retry_text(text)
        elif self.stage == "rescheduling":
            self._handle_rescheduling(text)
        else:
            self._say("当前状态无法处理。请点击“开始新的办理”重新开始。")
        return self._new_messages(start)

    def start_plan(self) -> list[str]:
        start = len(self.messages)
        if self.stage != "plan_review":
            self._say("当前不能开始办理。请先完成信息填写，或查看当前提示。")
            return self._new_messages(start)
        self._start_plan()
        return self._new_messages(start)

    def select_slot(self, slot_id: str) -> list[str]:
        start = len(self.messages)
        if self.stage != "choosing_slot":
            self._say("当前不是选择时段的步骤。")
            return self._new_messages(start)
        slot = next(
            (item for item in self.candidate_slots if item["slot_id"] == slot_id),
            None,
        )
        if not slot:
            self._say("这个时段已经不在当前选项里了，请重新选择。")
            return self._new_messages(start)
        self.selected_slot = slot
        self._process_selected_slot()
        return self._new_messages(start)

    def approve_confirmation(self, pending_id: str | None = None) -> list[str]:
        start = len(self.messages)
        pending = self._resolve_pending(pending_id)
        if pending is None:
            self._say("当前没有待确认的操作。")
            return self._new_messages(start)
        token = self.confirmations.approve(pending.pending_id)
        if token is None:
            self.pending_id = None
            self._say("这个确认已经处理或失效了，请重新查看当前提示。")
            return self._new_messages(start)
        self.pending_id = None
        action = pending.action
        if action == "cancel_task":
            self._finalize_task_canceled("好的，本次办理已取消。")
        elif action == "cancel_booking":
            response = self.tools.call(
                "T1_appointment", "cancel_booking", pending.params, confirmation_id=token
            )
            if response["ok"]:
                self.appointment = self.store.get_appointment(pending.params["appointment_id"])
                self._finalize_task_canceled("已取消预约，并同步取消关联提醒（模拟）。")
            else:
                self._handle_write_failure("cancel_booking", response, "取消预约")
        elif action == "modify_booking":
            response = self.tools.call(
                "T1_appointment", "modify_booking", pending.params, confirmation_id=token
            )
            if response["ok"]:
                self.appointment = response["data"]
                self.fields["expected_date"] = date.fromisoformat(self.appointment["date"])
                if self.reschedule_new_slot:
                    self.selected_slot = self.reschedule_new_slot
                self.reminders = []
                self.notification = None
                self.reschedule_new_slot = None
                self.reschedule_date = None
                self.candidate_slots = []
                self._say(
                    f"预约已修改（模拟）：新的预约时间为 {self._appointment_label()}，"
                    f"预约编号：{self.appointment['appointment_id']}。原提醒已取消，接下来重新确认提醒。"
                )
                self._after_modify_refresh()
            else:
                self._handle_write_failure("modify_booking", response, "修改预约")
        elif action == "submit_booking":
            response = self.tools.call(
                "T1_appointment", "submit_booking", pending.params, confirmation_id=token
            )
            if response["ok"]:
                self.appointment = response["data"]
                self.plan.set_status("S6", "DONE")
                self._say(self._appointment_success_message())
                self._continue_after_booking()
            else:
                self.plan.set_status("S6", "FAILED")
                self._handle_write_failure("submit_booking", response, "提交预约")
        elif action == "create_reminders":
            response = self.tools.call(
                "T2_schedule", "create_reminders", pending.params, confirmation_id=token
            )
            if response["ok"]:
                self.reminders = response["data"].get("reminders", [])
                self.plan.set_status("S7", "DONE")
                self._say(self._reminder_success_message())
                self._continue_after_reminders()
            else:
                self.plan.set_status("S7", "FAILED")
                self._handle_write_failure("create_reminders", response, "创建提醒")
        elif action == "notify_family":
            response = self.tools.call(
                "T4_notify", "notify_family", pending.params, confirmation_id=token
            )
            if response["ok"]:
                data = dict(response["data"])
                data["contact_id"] = pending.params["contact_id"]
                data["content"] = pending.params["content"]
                self.notification = data
                self.plan.set_status("S8", "DONE")
                contact = self.store.get_contact(pending.params["contact_id"])
                name = self._contact_label(contact) if contact else "模拟家属"
                self._say(f"已向{name}发送复诊通知（模拟站内信）。")
                self._complete()
            else:
                self.plan.set_status("S8", "FAILED")
                self._handle_write_failure("notify_family", response, "发送通知")
        else:
            self._say("暂不支持这种确认操作。")
        return self._new_messages(start)

    def reject_confirmation(self, pending_id: str | None = None) -> list[str]:
        start = len(self.messages)
        pending = self._resolve_pending(pending_id)
        if pending is None:
            self._say("当前没有待确认的操作。")
            return self._new_messages(start)
        self.confirmations.reject(pending.pending_id)
        self.pending_id = None
        action = pending.action
        if action == "cancel_task":
            self.stage = self.resume_stage_after_cancel or "plan_review"
            self._say("好的，不取消，我们继续办理。")
        elif action == "modify_booking":
            self.stage = "done"
            self.candidate_slots = []
            self.reschedule_date = None
            self.reschedule_new_slot = None
            self._say("好的，保留原预约。")
        elif action == "cancel_booking":
            self.stage = self.resume_stage_after_cancel or "done"
            self._say("好的，保留当前预约。")
        elif action == "submit_booking":
            self.plan.set_status("S6", "PENDING")
            self._reset_steps_from("S2")
            self.selected_slot = None
            self.materials = []
            self.travel = None
            self.stage = "choosing_slot"
            self._say("好的，不提交预约。请您重新选择时段，或说“取消整个办理”。")
            if not self.candidate_slots:
                self._say("当前没有可选的时段，请说“开始办理”重新查询。")
        elif action == "create_reminders":
            self.plan.set_status("S7", "CANCELED")
            self._say("好的，不创建提醒。")
            self._continue_after_reminders()
        elif action == "notify_family":
            self.plan.set_status("S8", "CANCELED")
            self._say("好的，不发送通知。")
            self._complete()
        else:
            self._say("已取消该操作。")
        return self._new_messages(start)

    def go_back(self) -> list[str]:
        start = len(self.messages)
        self._handle_back()
        return self._new_messages(start)

    def request_cancel_task(self) -> list[str]:
        start = len(self.messages)
        if self.stage in {"done", "canceled", "halted_emergency"}:
            self._handle_end_state("取消整个办理")
            return self._new_messages(start)
        if self.stage == "confirming":
            self._say("当前有一个待确认的操作。请先点击“返回修改”，再取消整次办理。")
            return self._new_messages(start)
        self._request_cancel_task()
        return self._new_messages(start)

    def request_human_help(self) -> list[str]:
        start = len(self.messages)
        if self.stage == "halted_emergency":
            self._say("请优先处理紧急情况，立即拨打 120 或前往急诊。")
        else:
            self._say(HUMAN_HELP_MESSAGE)
        return self._new_messages(start)

    # ------------------------------------------------------------------ 需求收集
    def _handle_collecting(self, text: str) -> None:
        result = self._extract(text, awaiting_field=self.awaiting_field)
        if (
            not self.awaiting_field
            and not result.updates
            and not result.errors
            and not result.ambiguous
            and result.intent == "other"
        ):
            self._say(
                "我主要帮您办理复诊预约、提醒和通知。请告诉我您的复诊安排，"
                "例如“我下周三想去第一人民医院心内科复诊”。"
            )
            return
        changed, notes = self._apply_extraction(result)
        for note in notes:
            self._say(note)
        if "expected_date" in changed:
            self._say(
                f"好的，日期按 {format_date_cn(self.fields['expected_date'], with_year=True)} 记录。"
            )
        if not self._all_fields_complete():
            self._ask_next_field()
            return
        self._finalize_collection()

    def _finalize_collection(self) -> None:
        if not self.store.get_hospital(self.fields.get("hospital")):
            self._clear_field("hospital")
        if not self.store.department_valid(
            self.fields.get("hospital"), self.fields.get("department")
        ):
            self._clear_field("department")
        expected = self.fields.get("expected_date")
        if expected is None or expected < self.today:
            self._clear_field("expected_date")
        missing = self._missing_fields()
        if missing:
            self.stage = "collecting"
            self.plan = None
            self._ask_field(missing[0])
            return
        if self.fields["need_notify_family"] and not self.family_contact:
            contact = self.store.default_contact()
            if contact:
                self.family_contact = contact["contact_id"]
        self.awaiting_field = None
        self.stage = "plan_review"
        self._rebuild_plan()
        self._say(self._collection_summary())

    def _collection_summary(self) -> str:
        date_text = format_date_cn(self.fields["expected_date"], with_year=True)
        contact = self._resolve_notify_contact() if self.fields["need_notify_family"] else None
        notify_text = (
            f"需要（通知对象：{self._contact_label(contact)}）"
            if contact
            else ("需要" if self.fields["need_notify_family"] else "不需要")
        )
        lines = [
            "已记录您的复诊信息：",
            f"- 就诊医院：{self._hospital_name()}",
            f"- 就诊科室：{self._department_name()}",
            f"- 期望日期：{date_text}",
            f"- 可以接受其他日期：{'可以' if self.fields['accept_other_date'] else '只接受这一天'}",
            f"- 需要家属陪同：{'需要' if self.fields['need_family_accompany'] else '不需要'}",
            f"- 需要出发提醒：{'需要' if self.fields['need_departure_reminder'] else '不需要'}",
            f"- 通知家属：{notify_text}",
            "接下来为您生成 8 步办理计划（见下方）。您可以回复“开始办理”；"
            "也可以直接告诉我修改内容，例如“改成12月22日”“换成市中医院老年病科”“取消通知家属”。",
        ]
        return "\n".join(lines)

    # ------------------------------------------------------------------ 需求理解结果应用
    def _apply_extraction(self, result: NLUResult) -> tuple[list[str], list[str]]:
        notes: list[str] = []
        changed: list[str] = []
        updates = dict(result.updates)

        if "hospital" in updates and not self.store.get_hospital(updates["hospital"]):
            updates.pop("hospital")
        if "hospital" in updates:
            if self._set_field("hospital", updates["hospital"]):
                changed.append("hospital")

        if "department" in updates:
            department_id = updates["department"]
            hospital_id = self.fields.get("hospital")
            department = self.store.get_department(department_id)
            if not hospital_id and department:
                hospital_id = department["hospital_id"]
                if self._set_field("hospital", hospital_id):
                    changed.append("hospital")
            if hospital_id and self.store.department_valid(hospital_id, department_id):
                if self._set_field("department", department_id):
                    changed.append("department")
            elif department:
                options = "、".join(self.store.department_names(hospital_id))
                notes.append(f"当前医院没有“{department['name']}”这个科室。可选科室有：{options}。")

        if "hospital" in changed:
            department_id = self.fields.get("department")
            if department_id and not self.store.department_valid(
                self.fields["hospital"], department_id
            ):
                old = self.store.get_department(department_id)
                old_name = old["name"] if old else "之前选的科室"
                self._clear_field("department")
                options = "、".join(self.store.department_names(self.fields["hospital"]))
                notes.append(f"新医院没有“{old_name}”，请重新选择科室。可选科室有：{options}。")

        if "expected_date" in updates:
            value = updates["expected_date"]
            if isinstance(value, str):
                try:
                    value = date.fromisoformat(value)
                except ValueError:
                    value = None
            if isinstance(value, date) and value >= self.today:
                if self._set_field("expected_date", value):
                    changed.append("expected_date")
            elif isinstance(value, date):
                notes.append("您说的日期已经过去了，请换一个今天或以后的日期。")

        for field in BOOL_FIELDS:
            if field in updates and updates[field] is not None:
                if self._set_field(field, bool(updates[field])):
                    changed.append(field)

        if result.family_relation:
            contact = self.store.find_contact_by_relation(result.family_relation)
            if contact and self.family_contact != contact["contact_id"]:
                self.family_contact = contact["contact_id"]
        if result.transport and result.transport != self.transport:
            self.transport = result.transport
            changed.append("transport")

        if "hospital" in result.errors:
            notes.append(
                "我没有找到这家医院。目前可以办理的医院有："
                + "、".join(self.store.hospital_names())
                + "。"
            )
        if "hospital" in result.ambiguous:
            notes.append("您说的是哪一家医院？可选：" + "、".join(result.ambiguous["hospital"]) + "。")
        if "department" in result.errors:
            hospital_id = self.fields.get("hospital")
            options = "、".join(self.store.department_names(hospital_id))
            prefix = f"{self._hospital_name(hospital_id)}目前有：" if hospital_id else "目前有："
            notes.append(f"我没有找到这个科室。{prefix}{options}。")
        if "department" in result.ambiguous:
            notes.append("您说的是哪个科室？可选：" + "、".join(result.ambiguous["department"]) + "。")
        if "expected_date" in result.errors:
            notes.append("您说的日期已经过去了，请换一个今天或以后的日期。")
        return changed, notes

    def _format_changes(self, changed: list[str]) -> str:
        parts: list[str] = []
        for key in changed:
            if key == "hospital":
                parts.append(f"{FIELD_LABELS['hospital']}：{self._hospital_name()}")
            elif key == "department":
                parts.append(f"{FIELD_LABELS['department']}：{self._department_name()}")
            elif key == "expected_date":
                parts.append(
                    f"{FIELD_LABELS['expected_date']}：{format_date_cn(self.fields['expected_date'], with_year=True)}"
                )
            elif key == "transport":
                parts.append(f"{FIELD_LABELS['transport']}：{self.transport}")
            elif key in FIELD_LABELS:
                parts.append(f"{FIELD_LABELS[key]}：{'是' if self.fields.get(key) else '否'}")
        return "；".join(parts)

    # ------------------------------------------------------------------ 计划阶段
    def _rebuild_plan(self) -> None:
        self.plan_seq += 1
        self.plan = build_plan(
            f"P-{self.plan_seq:04d}",
            need_departure_reminder=bool(self.fields.get("need_departure_reminder")),
            need_notify_family=bool(self.fields.get("need_notify_family")),
            canceled_steps=self.skip_steps,
        )
        self.plan.status = "PLANNED"
        self.selected_slot = None
        self.candidate_slots = []
        self.materials = []
        self.travel = None
        self.reschedule_date = None
        self.reschedule_new_slot = None

    def _start_plan(self) -> None:
        if not self.plan or not self._all_fields_complete():
            self._say("信息还没有齐全，暂时不能开始办理。")
            return
        self.plan.status = "EXECUTING"
        self.awaiting_field = None
        self._step_query_initial()

    def _handle_plan_review(self, text: str) -> None:
        if self._is_explicit_start(text) or self._is_generic_start(text):
            self._start_plan()
            return

        result = self._extract(text, awaiting_field=None)
        changed, notes = self._apply_extraction(result)
        task_changed, task_notes = self._apply_task_adjustments(text)

        if changed or task_changed:
            if not self._all_fields_complete():
                self.plan = None
                self.stage = "collecting"
                if notes:
                    self._say("\n".join(notes))
                if task_notes:
                    self._say("\n".join(task_notes))
                self._ask_next_field()
                return
            self._rebuild_plan()
            lines: list[str] = []
            if changed:
                lines.append("已更新：" + self._format_changes(changed) + "。")
            lines.extend(task_notes)
            lines.extend(notes)
            lines.append("办理计划已重新生成，请查看下方计划。回复“开始办理”即可开始；如需继续修改，请直接告诉我。")
            self._say("\n".join(lines))
            return

        if notes:
            self._say("\n".join(notes))
            return
        if task_notes:
            self._say("\n".join(task_notes))
            return
        self._say(
            "我没有完全听明白。您可以回复“开始办理”，或告诉我要修改的内容，"
            "例如“改成12月22日”“换成市中医院老年病科”“取消通知家属”。"
        )

    def _apply_task_adjustments(self, text: str) -> tuple[bool, list[str]]:
        """处理计划中的任务调整（取消可选步骤 / 关闭通知 / 关闭出发提醒等）。"""
        s = text or ""
        changed = False
        notes: list[str] = []
        steps_to_skip: set[str] = set()

        def step_name(step_id: str) -> str:
            if self.plan is not None:
                step = self.plan.get(step_id)
                if step is not None:
                    return step.name
            return _EXPECTED_STEP_NAMES.get(step_id, step_id)

        # 取消第 N 步 / 取消 S3
        match = re.search(
            r"(?:取消|不要|去掉|删除|跳过)\s*(?:第)?\s*([1-8一二三四五六七八])\s*步", s
        )
        if not match:
            match = re.search(r"(?:取消|不要|去掉|删除|跳过)\s*(?:S|s)([1-8])", s)
        if match:
            raw = match.group(1)
            number = int(raw) if raw.isdigit() else cn_to_int(raw)
            if number:
                step_id = f"S{number}"
                if step_id in _CRITICAL_STEPS:
                    notes.append(
                        f"“{step_name(step_id)}”是完成复诊办理的关键步骤，不能单独取消。"
                        "如果要放弃本次办理，请说“取消整个办理”。"
                    )
                elif step_id in {"S3", "S5", "S7"}:
                    steps_to_skip.add(step_id)
                elif step_id == "S8":
                    if self.fields.get("need_notify_family"):
                        self._set_field("need_notify_family", False)
                        changed = True
                        notes.append("已改为不通知家属，“通知指定家属”这一步将跳过。")
                    else:
                        notes.append("已经设置为不通知家属。")

        # 取消可选步骤（关键词）
        if re.search(r"(取消|不要|不需要|不用|去掉|跳过).{0,6}(材料清单|准备材料)", s):
            steps_to_skip.add("S3")
        if re.search(r"(取消|不要|不需要|不用|去掉|跳过).{0,6}(出行建议|出发时间建议|出发建议)", s):
            steps_to_skip.add("S5")
        if re.search(r"(取消|不要|不需要|不用|去掉|跳过).{0,6}复诊提醒", s):
            steps_to_skip.add("S7")

        # 取消出行提醒：这是字段偏好，不取消整个提醒步骤
        if re.search(r"(取消|不要|不需要|不用|去掉|不)(?:要|再要)?(?:出行|出发)(?:前)?提醒", s):
            if self.fields.get("need_departure_reminder"):
                self._set_field("need_departure_reminder", False)
                changed = True
                notes.append("已改为不需要出发提醒，计划中只保留复诊提醒。")
            else:
                notes.append("已经设置为不需要出发提醒。")
        # 取消全部提醒
        elif re.search(r"(取消|不要|不需要|不用|去掉|跳过).{0,4}提醒", s):
            steps_to_skip.add("S7")

        # 通知家属
        if re.search(
            r"(取消|去掉|跳过)(?:再)?(?:通知|告诉).{0,4}(?:家属|家人|女儿|儿子|老伴)",
            s,
        ):
            if self.fields.get("need_notify_family") is not False:
                self._set_field("need_notify_family", False)
                changed = True
                notes.append("已改为不通知家属，计划中的“通知指定家属”将跳过。")
            else:
                notes.append("已经设置为不通知家属。")

        for step_id in sorted(steps_to_skip):
            if step_id not in self.skip_steps:
                self.skip_steps.add(step_id)
                changed = True
                notes.append(f"已取消“{step_name(step_id)}”这一步。")
            else:
                notes.append(f"“{step_name(step_id)}”已经取消了。")

        return changed, notes

    def _handle_change_during_flow(
        self,
        changed_fields: list[str],
        task_changed: bool,
        notes: list[str],
    ) -> None:
        if not self._all_fields_complete():
            self.plan = None
            self.stage = "collecting"
            self.candidate_slots = []
            self.selected_slot = None
            self.materials = []
            self.travel = None
            if notes:
                self._say("\n".join(notes))
            self._ask_next_field()
            return
        self._rebuild_plan()
        self.stage = "plan_review"
        lines: list[str] = []
        if changed_fields:
            lines.append("已更新：" + self._format_changes(changed_fields) + "。")
        lines.extend(notes)
        lines.append("已按新信息重新生成办理计划，请查看。确认后回复“开始办理”。")
        self._say("\n".join(lines))

    # ------------------------------------------------------------------ 时段查询与选择
    def _step_query_initial(self) -> None:
        if not self.plan:
            return
        self.plan.status = "EXECUTING"
        self.plan.set_status("S1", "IN_PROGRESS")
        slot_date = self.fields["expected_date"].isoformat()
        response = self.tools.call(
            "T1_appointment",
            "query_slots",
            {
                "hospital_id": self.fields["hospital"],
                "department_id": self.fields["department"],
                "date": slot_date,
            },
        )
        if not response["ok"]:
            if response.get("error_code") == "NO_SLOT":
                self.plan.set_status("S1", "DONE")
                self._handle_no_slot_initial()
                return
            self.plan.set_status("S1", "FAILED")
            self._enter_retry("query_initial", response, "查询号源")
            return
        self.plan.set_status("S1", "DONE")
        slots = response["data"].get("slots", [])
        if slots:
            self._present_slot_options(
                slots,
                f"{format_date_cn(self.fields['expected_date'], with_year=True)} 有以下可预约时段：",
            )
        else:
            self._handle_no_slot_initial()

    def _handle_no_slot_initial(self) -> None:
        date_text = format_date_cn(self.fields["expected_date"], with_year=True)
        self._say(f"{date_text} 暂时没有可预约时段。")
        if self.fields["accept_other_date"]:
            self._say("您之前说可以接受其他日期，我帮您看看附近几天。")
            self._offer_no_slot_alternatives()
        else:
            self._say(
                "您之前说只接受这一天。您能改看其他日期吗？"
                "如果愿意，请说“可以”；不愿意的话，可以说“取消整个办理”。"
            )
            self.stage = "awaiting_other_date_consent"
            self.other_date_context = {"reason": "no_slot"}

    def _scan_alternatives(
        self,
        *,
        include_expected: bool,
        filter_conflicts: bool,
        exclude_slot_id: str | None,
    ) -> tuple[list[dict], bool]:
        base_date = self.fields["expected_date"]
        dates = [base_date + timedelta(days=offset) for offset in range(-3, 4)]
        if not include_expected:
            dates = [item for item in dates if item != base_date]
        candidates: list[dict] = []
        seen: set[str] = set()
        had_error = False
        for current_date in dates:
            if current_date < self.today:
                continue
            response = self.tools.call(
                "T1_appointment",
                "query_slots",
                {
                    "hospital_id": self.fields["hospital"],
                    "department_id": self.fields["department"],
                    "date": current_date.isoformat(),
                },
            )
            if not response["ok"]:
                if response.get("error_code") != "NO_SLOT":
                    had_error = True
                continue
            for slot in response["data"].get("slots", []):
                if slot["slot_id"] in seen or slot["slot_id"] == exclude_slot_id:
                    continue
                if filter_conflicts and self.store.conflict_for_slot(slot):
                    continue
                seen.add(slot["slot_id"])
                candidates.append(slot)
        candidates.sort(key=lambda item: (item["date"], item["time"]))
        return candidates, had_error

    def _offer_no_slot_alternatives(self) -> None:
        candidates, had_error = self._scan_alternatives(
            include_expected=False, filter_conflicts=False, exclude_slot_id=None
        )
        if candidates:
            self._present_slot_options(
                candidates, "我帮您找到以下其他可预约时段："
            )
            return
        if had_error:
            self._enter_retry("scan_no_slot", None, "查询其他日期")
            return
        self._say(
            "附近几天也没有可预约时段。您可以换个日期或医院，或者取消这次办理。"
        )
        self._rebuild_plan()
        self.stage = "plan_review"

    def _present_slot_options(self, slots: list[dict], lead: str) -> None:
        unique: dict[str, dict] = {}
        for slot in slots:
            unique.setdefault(slot["slot_id"], slot)
        ordered = sorted(unique.values(), key=lambda item: (item["date"], item["time"]))
        self.candidate_slots = ordered[:4]
        self.selected_slot = None
        self.other_date_context = None
        lines = [lead, "请选择一个时段（回复序号，或说出日期和时间）："]
        for index, slot in enumerate(self.candidate_slots, start=1):
            lines.append(f"{index}. {format_slot_label(slot)}")
        self._say("\n".join(lines))
        self.stage = "choosing_slot"

    def _handle_choosing_slot(self, text: str) -> None:
        if not self.candidate_slots:
            self._say("当前没有可选的时段。请点击“开始办理”重新查询，或说“取消整个办理”。")
            return

        # 先检查是否明确提到另一家医院 / 另一个科室
        quick_updates: dict[str, Any] = {}
        hospitals = self.store.find_hospitals(text)
        if len(hospitals) == 1 and hospitals[0]["id"] != self.fields.get("hospital"):
            quick_updates["hospital"] = hospitals[0]["id"]
        hospital_id = quick_updates.get("hospital") or self.fields.get("hospital")
        departments = self.store.find_departments(text, hospital_id=hospital_id)
        if len(departments) == 1 and departments[0]["id"] != self.fields.get("department"):
            quick_updates["department"] = departments[0]["id"]
        if quick_updates:
            changed, notes = self._apply_extraction(NLUResult(updates=quick_updates))
            if changed:
                self._handle_change_during_flow(changed, False, notes)
                return

        index = parse_choice(text, len(self.candidate_slots))
        if index is not None:
            self.selected_slot = self.candidate_slots[index]
            self._process_selected_slot()
            return

        wanted_date = parse_date(text, self.today)
        wanted_time = parse_time(text)
        if wanted_date is not None or wanted_time is not None:
            if wanted_date is not None and wanted_date < self.today:
                self._say("您说的日期已经过去了，请换一个日期。")
                return
            matches = [
                slot
                for slot in self.candidate_slots
                if (wanted_date is None or slot["date"] == wanted_date.isoformat())
                and (wanted_time is None or slot["time"] == wanted_time.strftime("%H:%M"))
            ]
            if len(matches) == 1:
                self.selected_slot = matches[0]
                self._process_selected_slot()
                return
            if len(matches) > 1:
                if wanted_date is not None and wanted_time is None:
                    self.candidate_slots = matches
                    options = "、".join(slot["time"] for slot in matches)
                    self._say(
                        f"{format_date_cn(wanted_date)}有多个时段：{options}。请再具体说一个时间。"
                    )
                else:
                    self._say("有多个时段符合，请说出完整的日期和时间。")
                return
            # 没有匹配项
            if wanted_date is not None:
                date_matches = [
                    slot for slot in self.candidate_slots if slot["date"] == wanted_date.isoformat()
                ]
                if date_matches:
                    self.candidate_slots = date_matches
                    options = "、".join(slot["time"] for slot in date_matches)
                    self._say(
                        f"{format_date_cn(wanted_date)}在这个时间没有可预约时段，可选的只有：{options}。"
                    )
                    return
                if wanted_date != self.fields.get("expected_date"):
                    self._set_field("expected_date", wanted_date)
                    self._handle_change_during_flow(["expected_date"], False, [])
                    return
                self._say(
                    f"{format_date_cn(wanted_date)}暂时没有可预约时段。"
                    "您可以换一个日期，或从上面的时段中选一个。"
                )
                return
            self._say("这个时间没有可预约的时段。请从上面的时段中选一个。")
            return

        result = self._extract(text, awaiting_field=None)
        changed, notes = self._apply_extraction(result)
        task_changed, task_notes = self._apply_task_adjustments(text)
        if changed or task_changed:
            self._handle_change_during_flow(changed, task_changed, notes + task_notes)
            return
        if notes or task_notes:
            self._say("\n".join(notes + task_notes))
            return
        self._say(
            "我没有听清楚您选的是哪一个。请回复序号，或说出日期和时间，例如“12月22日上午8点半”。"
        )

    def _process_selected_slot(self) -> None:
        if not self.plan or not self.selected_slot:
            self._say("当前没有选定的时段，请重新选择。")
            return
        self.plan.status = "EXECUTING"
        self.plan.set_status("S2", "IN_PROGRESS")
        self._step_conflict_check()

    def _step_conflict_check(self) -> None:
        if not self.plan or not self.selected_slot:
            self._say("当前没有选定的时段，请重新选择。")
            return
        slot = self.selected_slot
        self.plan.status = "EXECUTING"
        self.plan.set_status("S4", "IN_PROGRESS")
        response = self.tools.call(
            "T2_schedule",
            "query_schedule",
            {"user_id": self.store.user_id, "date": slot["date"]},
        )
        if not response["ok"]:
            self.plan.set_status("S4", "FAILED")
            self._enter_retry("conflict_check", response, "查询日程")
            return
        conflict = self._conflict_from_events(response["data"].get("events", []), slot)
        if conflict:
            self.plan.set_status("S4", "FAILED")
            self._say(
                f"{format_slot_label(slot)} 与您已有的安排冲突："
                f"“{conflict['title']}”（{conflict['start']}–{conflict['end']}）。"
            )
            conflicted_slot_id = slot["slot_id"]
            self.selected_slot = None
            self._offer_conflict_alternatives(conflicted_slot_id)
            return
        self.plan.set_status("S4", "DONE")
        self._step_materials_and_travel()

    def _offer_conflict_alternatives(self, exclude_slot_id: str) -> None:
        candidates, had_error = self._scan_alternatives(
            include_expected=True,
            filter_conflicts=True,
            exclude_slot_id=exclude_slot_id,
        )
        if candidates:
            self._present_slot_options(candidates, "我帮您找了几个不冲突的时段：")
            return
        if had_error:
            self._enter_retry(
                "scan_conflict",
                None,
                "查询其他时段",
                context={"exclude_slot_id": exclude_slot_id},
            )
            return
        if self.fields["accept_other_date"]:
            self._say("附近几天也没有其他不冲突的时段。您可以换个日期或医院，或者取消这次办理。")
            self._rebuild_plan()
            self.stage = "plan_review"
        else:
            self._say(
                "这一天没有其他不冲突的时段。您能接受其他日期吗？"
                "如果愿意，请说“可以”；不愿意的话，可以说“取消整个办理”。"
            )
            self.stage = "awaiting_other_date_consent"
            self.other_date_context = {
                "reason": "conflict",
                "exclude_slot_id": exclude_slot_id,
            }

    def _handle_other_date_consent(self, text: str) -> None:
        result = self._extract(text, awaiting_field="accept_other_date")
        changed, notes = self._apply_extraction(result)
        if any(key in changed for key in ("hospital", "department", "expected_date")):
            self._handle_change_during_flow(changed, False, notes)
            return
        value = parse_yes_no(text, "accept_other_date")
        if value is True:
            if not self.fields["accept_other_date"]:
                self._set_field("accept_other_date", True)
            self._say("好的，我帮您看看其他日期。")
            context = self.other_date_context or {"reason": "no_slot"}
            self.other_date_context = None
            if context.get("reason") == "conflict":
                self._offer_conflict_alternatives(context.get("exclude_slot_id", ""))
            else:
                self._step_query_initial()
            return
        if value is False:
            if notes:
                self._say("\n".join(notes))
            self._say(
                "好的，我不会查找其他日期。您可以告诉我新的日期或医院，"
                "或者说“取消整个办理”。"
            )
            return
        if notes:
            self._say("\n".join(notes))
        self._say("请告诉我：可以换其他日期吗？可以回答“可以”或“不行”。")

    def _step_materials_and_travel(self) -> None:
        if not self.plan or not self.selected_slot:
            self._say("当前没有选定的时段，请重新选择。")
            return
        slot = self.selected_slot
        self.plan.set_status("S2", "DONE")

        step3 = self.plan.get("S3")
        if step3 and step3.status not in {"CANCELED", "SKIPPED"}:
            if step3.status != "DONE":
                self.materials = self.store.materials_for(
                    self.fields["hospital"], self.fields["department"]
                )
                self.plan.set_status("S3", "DONE")
                if self.materials:
                    self._say("复诊材料清单：" + "、".join(self.materials) + "。")
                else:
                    self._say("暂时没有找到该科室的材料清单，请以医院实际要求为准。")
        else:
            self.materials = []

        step5 = self.plan.get("S5")
        if step5 and step5.status not in {"CANCELED", "SKIPPED"}:
            if step5.status != "DONE":
                self.plan.set_status("S5", "IN_PROGRESS")
                response = self.tools.call(
                    "T3_travel",
                    "plan_departure",
                    {
                        "origin": "home",
                        "hospital_id": self.fields["hospital"],
                        "appointment_time": self._slot_datetime(slot).isoformat(timespec="seconds"),
                        "transport": self.transport,
                    },
                )
                if not response["ok"]:
                    self.plan.set_status("S5", "FAILED")
                    self._enter_retry("travel", response, "出行规划")
                    return
                self.travel = response["data"]
                self.plan.set_status("S5", "DONE")
                self._say(self._travel_message())
        else:
            self.travel = None

        self._present_booking_confirmation()

    def _travel_message(self) -> str:
        if not self.travel:
            return "暂时没有出行建议。"
        depart = datetime.fromisoformat(self.travel["depart_time"])
        return (
            f"出行建议：从{self.travel['origin_address']}出发，"
            f"{self.transport}约 {self.travel['distance_km']} 公里，"
            f"预计 {self.travel['estimated_minutes']} 分钟，"
            f"预留 {self.travel['buffer_minutes']} 分钟缓冲，"
            f"建议 {format_datetime_cn(depart)} 出发。"
        )

    # ------------------------------------------------------------------ 确认与执行
    def _resolve_notify_contact(self) -> dict | None:
        if self.family_contact:
            contact = self.store.get_contact(self.family_contact)
            if contact:
                return contact
        return self.store.default_contact()

    def _notify_target_text(self) -> str:
        if not self.fields.get("need_notify_family"):
            return "无"
        contact = self._resolve_notify_contact()
        if not contact:
            return "无可用模拟联系人"
        return self._contact_label(contact)

    def _make_display(
        self,
        *,
        operation: str,
        impact: str,
        confirm_label: str,
        reject_label: str,
        notify_text: str | None = None,
        date_time_text: str | None = None,
    ) -> dict:
        if date_time_text:
            when = date_time_text
        elif self.selected_slot:
            when = format_slot_label(self.selected_slot)
        elif self.appointment:
            when = self._appointment_label()
        elif self.fields.get("expected_date"):
            when = format_date_cn(self.fields["expected_date"], with_year=True)
        else:
            when = "未确定"
        notify = notify_text if notify_text is not None else self._notify_target_text()
        display = {
            "title": "确认卡片",
            "fields": [
                {"label": "即将执行的操作", "value": operation},
                {
                    "label": "医院和科室",
                    "value": f"{self._hospital_name()} {self._department_name()}",
                },
                {"label": "日期和时间", "value": when},
                {"label": "将通知的对象", "value": notify},
                {"label": "可能产生的影响", "value": impact},
            ],
            "confirm_label": confirm_label,
            "reject_label": reject_label,
        }
        return display

    def _create_pending(
        self,
        *,
        scope: str,
        tool: str | None,
        action: str,
        params: dict,
        display: dict,
        purpose: str,
    ) -> None:
        if self.pending_id:
            self.confirmations.cancel_pending(self.pending_id)
            self.pending_id = None
        pending = self.confirmations.create_pending(
            scope=scope,
            tool=tool,
            action=action,
            params=params,
            display=display,
            purpose=purpose,
        )
        self.pending_id = pending.pending_id
        self.stage = "confirming"

    def _present_booking_confirmation(self) -> None:
        if not self.selected_slot:
            self._say("当前没有选定的时段，请重新选择。")
            return
        display = self._make_display(
            operation="提交复诊预约",
            impact="提交后将占用该号源；如需改约或取消，需要重新确认。",
            confirm_label="确认提交预约",
            reject_label="返回修改",
        )
        self._create_pending(
            scope="submit_booking",
            tool="T1_appointment",
            action="submit_booking",
            params={"slot_id": self.selected_slot["slot_id"]},
            display=display,
            purpose="submit_booking",
        )
        self.plan.set_status("S6", "IN_PROGRESS")
        self._say("提交预约前，请您核对下面的确认卡片。确认后我才会提交。")

    def _build_reminder_plan(self) -> list[dict]:
        if not self.appointment:
            return []
        appointment = self.appointment
        appointment_date = date.fromisoformat(appointment["date"])
        appointment_time = time.fromisoformat(appointment["time"])
        hospital = self.store.get_hospital(appointment["hospital_id"])
        department = self.store.get_department(appointment["department_id"])
        hospital_name = hospital["name"] if hospital else "医院"
        department_name = department["name"] if department else "科室"
        reminders: list[dict] = []
        appointment_trigger = datetime.combine(
            appointment_date - timedelta(days=1), time(18, 0)
        )
        reminders.append(
            {
                "type": "appointment",
                "title": f"复诊提醒：{hospital_name} {department_name}",
                "trigger_time": appointment_trigger.isoformat(timespec="seconds"),
            }
        )
        step5 = self.plan.get("S5") if self.plan else None
        if (
            self.fields.get("need_departure_reminder")
            and self.travel
            and step5 is not None
            and step5.status == "DONE"
        ):
            depart_dt = datetime.fromisoformat(self.travel["depart_time"])
            departure_trigger = depart_dt - timedelta(minutes=30)
            reminders.append(
                {
                    "type": "departure",
                    "title": f"出发提醒：{hospital_name} {department_name}",
                    "trigger_time": departure_trigger.isoformat(timespec="seconds"),
                }
            )
        return reminders

    def _reminder_impact_text(self, reminders: list[dict]) -> str:
        parts: list[str] = []
        for item in reminders:
            trigger = datetime.fromisoformat(item["trigger_time"])
            label = "复诊提醒" if item["type"] == "appointment" else "出发提醒"
            parts.append(f"{label}（{format_datetime_cn(trigger)}）")
        return "将创建以下提醒：" + "；".join(parts) + "。"

    def _present_reminders_confirmation(self) -> None:
        if not self.appointment:
            self._continue_after_reminders()
            return
        reminders = self._build_reminder_plan()
        if not reminders:
            self._continue_after_reminders()
            return
        display = self._make_display(
            operation="创建日程提醒",
            impact=self._reminder_impact_text(reminders),
            confirm_label="确认创建提醒",
            reject_label="返回修改",
        )
        params = {
            "user_id": self.store.user_id,
            "appointment_id": self.appointment["appointment_id"],
            "reminders": reminders,
        }
        self._create_pending(
            scope="create_reminders",
            tool="T2_schedule",
            action="create_reminders",
            params=params,
            display=display,
            purpose="create_reminders",
        )
        self.plan.set_status("S7", "IN_PROGRESS")
        self._say("预约成功后，下一步是创建复诊提醒和出发提醒。请您确认。")

    def _continue_after_booking(self) -> None:
        step7 = self.plan.get("S7") if self.plan else None
        if step7 is None or step7.status in {"CANCELED", "SKIPPED"}:
            self._continue_after_reminders()
            return
        self._present_reminders_confirmation()

    def _continue_after_reminders(self) -> None:
        step8 = self.plan.get("S8") if self.plan else None
        if (
            not self.fields.get("need_notify_family")
            or step8 is None
            or step8.status in {"CANCELED", "SKIPPED"}
        ):
            self._complete()
            return
        self._present_notify_confirmation()

    def _present_notify_confirmation(self) -> None:
        if not self.appointment:
            self._complete()
            return
        contact = self._resolve_notify_contact()
        if not contact:
            self.plan.set_status("S8", "CANCELED")
            self._say("没有可用的模拟家属联系人，已跳过通知。")
            self._complete()
            return
        appointment = self.appointment
        hospital = self.store.get_hospital(appointment["hospital_id"])
        department = self.store.get_department(appointment["department_id"])
        hospital_name = hospital["name"] if hospital else "医院"
        department_name = department["name"] if department else "科室"
        content = (
            f"复诊时间：{self._appointment_label()}；"
            f"医院科室：{hospital_name} {department_name}；"
            f"需要您陪同：{'是' if self.fields['need_family_accompany'] else '否'}。"
        )
        display = self._make_display(
            operation="向家属发送复诊通知",
            impact="通过模拟站内信发送，不发送真实短信或即时消息；对方可看到复诊时间、医院科室和陪同需求。",
            confirm_label="确认发送通知",
            reject_label="返回修改",
            notify_text=self._contact_label(contact),
        )
        params = {
            "contact_id": contact["contact_id"],
            "appointment_id": appointment["appointment_id"],
            "content": content,
        }
        self._create_pending(
            scope="notify_family",
            tool="T4_notify",
            action="notify_family",
            params=params,
            display=display,
            purpose="notify_family",
        )
        self.family_contact = contact["contact_id"]
        self.plan.set_status("S8", "IN_PROGRESS")
        self._say("最后一步是通知家属，请您确认。")

    # ------------------------------------------------------------------ 改约
    def _begin_reschedule(self, text: str) -> None:
        if not self.appointment or self.appointment.get("status") == "CANCELED":
            self._say("当前没有可以修改的预约。")
            return
        self.stage = "rescheduling"
        self.candidate_slots = []
        self.reschedule_date = None
        self.reschedule_new_slot = None
        self._handle_rescheduling(text)

    def _query_reschedule_date(self, wanted_date: date) -> bool:
        appointment = self.appointment
        if not appointment:
            self._say("当前没有可以修改的预约。")
            return False
        self.reschedule_date = wanted_date
        self.candidate_slots = []
        response = self.tools.call(
            "T1_appointment",
            "query_slots",
            {
                "hospital_id": appointment["hospital_id"],
                "department_id": appointment["department_id"],
                "date": wanted_date.isoformat(),
            },
        )
        if not response["ok"]:
            if response.get("error_code") == "NO_SLOT":
                self._say(
                    f"{format_date_cn(wanted_date, with_year=True)} 没有其他可预约时段，请换一个日期。"
                )
                self.reschedule_date = None
                return False
            self._enter_retry(
                "reschedule_query",
                response,
                "查询号源",
                context={"date": wanted_date.isoformat()},
            )
            return False
        slots = [
            slot
            for slot in response["data"].get("slots", [])
            if slot["slot_id"] != appointment["slot_id"]
        ]
        if not slots:
            self._say(
                f"{format_date_cn(wanted_date, with_year=True)} 没有其他可预约时段，请换一个日期。"
            )
            self.reschedule_date = None
            return False
        self.candidate_slots = slots
        return True

    def _show_reschedule_options(self) -> None:
        if not self.candidate_slots:
            return
        labels = "、".join(
            format_slot_label(slot) for slot in self.candidate_slots[:4]
        )
        date_text = (
            format_date_cn(self.reschedule_date, with_year=True)
            if self.reschedule_date
            else ""
        )
        self._say(
            f"{date_text} 有以下可预约时段：{labels}。请说时间或点击按钮选择；"
            "如果不想改，请说“不改了”。"
        )

    def _handle_rescheduling(self, text: str) -> None:
        if self._is_cancel_appointment(text):
            self._request_cancel_booking()
            return
        s = compact(text)
        if s in {
            "不改了", "不修改了", "保留原预约", "保留预约", "取消改约",
            "算了不改了", "不改约了",
        }:
            self.stage = "done"
            self.candidate_slots = []
            self.reschedule_date = None
            self.reschedule_new_slot = None
            self._say("好的，保留原预约。")
            return
        appointment = self.appointment
        if not appointment or appointment.get("status") == "CANCELED":
            self.stage = "done"
            self._say("当前没有可以修改的预约。")
            return

        wanted_date = parse_date(text, self.today)
        wanted_time = parse_time(text)
        if wanted_date is not None:
            if wanted_date < self.today:
                self._say("您说的日期已经过去了，请换一个日期。")
                return
            if wanted_date != self.reschedule_date:
                if not self._query_reschedule_date(wanted_date):
                    return

        index = parse_choice(text, len(self.candidate_slots))
        if index is not None:
            self._accept_reschedule_slot(self.candidate_slots[index])
            return

        if wanted_time is not None:
            if not self.reschedule_date:
                self._say("请问您想改到哪一天？")
                return
            if not self.candidate_slots:
                self._say("请告诉我新的日期，我会为您查询可预约时段。")
                return
            matches = [
                slot
                for slot in self.candidate_slots
                if slot["time"] == wanted_time.strftime("%H:%M")
            ]
            if len(matches) == 1:
                self._accept_reschedule_slot(matches[0])
                return
            if not matches:
                options = "、".join(slot["time"] for slot in self.candidate_slots[:4])
                self._say(
                    f"这个时间没有可预约时段。"
                    f"{format_date_cn(self.reschedule_date)}可选：{options}。"
                    "请说时间或点击按钮选择。"
                )
                return

        if self.candidate_slots:
            self._show_reschedule_options()
            return
        if self.reschedule_date is None:
            self._say(
                "请问您想把复诊预约改到哪一天、几点？例如“12月22日上午8点半”。"
                "如果不想改，请说“不改了”。"
            )
        else:
            self._say("请告诉我您想改到几点，例如“8点半”或“下午2点”。")

    def select_reschedule_slot(self, slot_id: str) -> list[str]:
        start = len(self.messages)
        if self.stage != "rescheduling":
            self._say("当前不是修改预约的步骤。")
            return self._new_messages(start)
        slot = next(
            (item for item in self.candidate_slots if item["slot_id"] == slot_id),
            None,
        )
        if not slot:
            self._say("这个时段已经不在当前选项里了，请重新选择。")
            return self._new_messages(start)
        self._accept_reschedule_slot(slot)
        return self._new_messages(start)

    def _accept_reschedule_slot(self, slot: dict) -> None:
        appointment = self.appointment
        if not appointment:
            self._say("当前没有可以修改的预约。")
            return
        if slot["slot_id"] == appointment["slot_id"]:
            self._say("这就是当前的预约时间，请选择其他时段。")
            return
        response = self.tools.call(
            "T2_schedule",
            "query_schedule",
            {"user_id": self.store.user_id, "date": slot["date"]},
        )
        if not response["ok"]:
            self._enter_retry(
                "reschedule_conflict",
                response,
                "查询日程",
                context={"slot_id": slot["slot_id"]},
            )
            return
        conflict = self._conflict_from_events(
            response["data"].get("events", []), slot
        )
        if conflict:
            self._say(
                f"{format_slot_label(slot)} 与您已有的安排冲突："
                f"“{conflict['title']}”（{conflict['start']}–{conflict['end']}）。"
                "请换一个时间。"
            )
            self.candidate_slots = [
                item for item in self.candidate_slots if item["slot_id"] != slot["slot_id"]
            ]
            return
        self.reschedule_new_slot = slot
        self._present_modify_confirmation()

    def _present_modify_confirmation(self) -> None:
        if not self.appointment or not self.reschedule_new_slot:
            self._say("当前没有选定的新时段。")
            return
        old_label = self._appointment_label()
        new_slot = self.reschedule_new_slot
        new_label = format_slot_label(new_slot)
        display = self._make_display(
            operation="修改复诊预约",
            impact=(
                f"预约时间将从 {old_label} 改为 {new_label}；"
                "原复诊提醒与出发提醒将取消，随后会请您确认创建新提醒；"
                "已发送的家属通知不会自动撤回。"
            ),
            confirm_label="确认修改预约",
            reject_label="保留原预约",
            notify_text="无（不会自动发送新通知）",
            date_time_text=new_label,
        )
        self._create_pending(
            scope="modify_booking",
            tool="T1_appointment",
            action="modify_booking",
            params={
                "appointment_id": self.appointment["appointment_id"],
                "new_slot_id": new_slot["slot_id"],
            },
            display=display,
            purpose="modify_booking",
        )
        self._say(f"修改预约前，请您确认：预约时间将从 {old_label} 改为 {new_label}。")

    def _after_modify_refresh(self) -> None:
        if not self.plan or not self.appointment or not self.selected_slot:
            self._complete()
            return
        self.plan.status = "EXECUTING"
        self.plan.set_status("S2", "DONE")
        self.plan.set_status("S4", "DONE")
        self.plan.set_status("S6", "DONE")
        step5 = self.plan.get("S5")
        if step5 and step5.status not in {"CANCELED", "SKIPPED"}:
            self.plan.set_status("S5", "IN_PROGRESS")
            response = self.tools.call(
                "T3_travel",
                "plan_departure",
                {
                    "origin": "home",
                    "hospital_id": self.appointment["hospital_id"],
                    "appointment_time": self._slot_datetime(self.selected_slot).isoformat(
                        timespec="seconds"
                    ),
                    "transport": self.transport,
                },
            )
            if not response["ok"]:
                self.plan.set_status("S5", "FAILED")
                self._enter_retry("travel_after_modify", response, "出行规划")
                return
            self.travel = response["data"]
            self.plan.set_status("S5", "DONE")
            self._say(self._travel_message())
        else:
            self.travel = None
        if "S7" in self.skip_steps:
            self.plan.set_status("S7", "CANCELED")
        else:
            self.plan.set_status("S7", "PENDING")
        if self.fields.get("need_notify_family"):
            self.plan.set_status("S8", "PENDING")
        else:
            self.plan.set_status("S8", "SKIPPED")
        self._continue_after_booking()

    # ------------------------------------------------------------------ 结果与取消
    def _appointment_label(self) -> str:
        if self.selected_slot and self.appointment and self.selected_slot["slot_id"] == self.appointment.get("slot_id"):
            return format_slot_label(self.selected_slot)
        if self.appointment:
            value = date.fromisoformat(self.appointment["date"])
            return f"{format_date_cn(value, with_year=True)} {self.appointment['time']}"
        return "未确定"

    def _appointment_success_message(self) -> str:
        hospital = self.store.get_hospital(self.appointment["hospital_id"])
        department = self.store.get_department(self.appointment["department_id"])
        return (
            f"预约已提交成功（模拟）：{self._appointment_label()}，"
            f"{hospital['name'] if hospital else '医院'} {department['name'] if department else '科室'}。"
            f"预约编号：{self.appointment['appointment_id']}。"
        )

    def _reminder_success_message(self) -> str:
        if not self.reminders:
            return "提醒创建完成（模拟）。"
        parts: list[str] = []
        for reminder in self.reminders:
            trigger = datetime.fromisoformat(reminder["trigger_time"])
            label = "复诊提醒" if reminder["type"] == "appointment" else "出发提醒"
            parts.append(f"{label} {format_datetime_cn(trigger)}")
        return "已创建提醒（模拟）：" + "；".join(parts) + "。"

    def _complete(self) -> None:
        if self.plan:
            self.plan.status = "DONE"
        self.stage = "done"
        self.pending_id = None
        self.awaiting_field = None
        self.retry_context = None
        self.other_date_context = None
        self.reschedule_date = None
        self.reschedule_new_slot = None
        self.result_card = {"title": "事项卡片", "fields": self._build_card_fields()}
        self._say("办理完成。请查看下面的事项卡片。")

    def _build_card_fields(self) -> list[dict]:
        if self.appointment:
            hospital = self.store.get_hospital(self.appointment["hospital_id"])
            department = self.store.get_department(self.appointment["department_id"])
            hospital_text = f"{hospital['name'] if hospital else '医院'} {department['name'] if department else '科室'}"
        else:
            hospital_text = f"{self._hospital_name()} {self._department_name()}"

        if self.materials:
            materials_text = "、".join(self.materials)
        elif self.plan and (self.plan.get("S3") is None or self.plan.get("S3").status in {"CANCELED", "SKIPPED"}):
            materials_text = "已取消生成"
        else:
            materials_text = "未生成"

        if self.travel:
            depart = datetime.fromisoformat(self.travel["depart_time"])
            travel_text = f"{format_datetime_cn(depart)} 出发"
        elif self.plan and self.plan.get("S5") and self.plan.get("S5").status in {"CANCELED", "SKIPPED"}:
            travel_text = "已取消建议"
        else:
            travel_text = "未生成"

        if not self.fields.get("need_notify_family"):
            notify_text = "不需要通知"
        elif self.notification:
            contact = self.store.get_contact(self.notification.get("contact_id"))
            if contact:
                plain_name = contact.get("name", "家属").replace("（模拟）", "")
                notify_text = f"已发送（{plain_name}，{contact.get('relation', '家属')}，模拟站内信）"
            else:
                notify_text = "已发送（模拟站内信）"
        elif self.plan and self.plan.get("S8") and self.plan.get("S8").status == "CANCELED":
            notify_text = "未发送（已取消）"
        else:
            notify_text = "未发送"

        return [
            {"label": "预约时间", "value": self._appointment_label()},
            {"label": "医院科室", "value": hospital_text},
            {"label": "所需材料", "value": materials_text},
            {"label": "建议出发时间", "value": travel_text},
            {"label": "家属通知状态", "value": notify_text},
        ]

    def _finalize_task_canceled(self, message: str) -> None:
        if self.plan:
            self.plan.status = "CANCELED"
        self.stage = "canceled"
        self.pending_id = None
        self.awaiting_field = None
        self.retry_context = None
        self.other_date_context = None
        self.candidate_slots = []
        self.selected_slot = None
        self.reschedule_date = None
        self.reschedule_new_slot = None
        self.result_card = None
        self._say(message + "如需重新办理，请点击“开始新的办理”。")

    def _request_cancel_task(self) -> None:
        if self.appointment and self.appointment.get("status") != "CANCELED":
            self._request_cancel_booking()
            return
        self.resume_stage_after_cancel = self.stage
        display = self._make_display(
            operation="取消本次办理",
            impact="当前尚未提交预约、提醒或通知，取消后不会执行任何操作。",
            confirm_label="确认取消办理",
            reject_label="继续办理",
            notify_text="无",
        )
        self._create_pending(
            scope="cancel_task",
            tool=None,
            action="cancel_task",
            params={},
            display=display,
            purpose="cancel_task",
        )
        self._say("取消本次办理前，请您确认。")

    def _request_cancel_booking(self) -> None:
        if not self.appointment or self.appointment.get("status") == "CANCELED":
            self._say("当前没有可以取消的预约。")
            return
        self.resume_stage_after_cancel = self.stage
        display = self._make_display(
            operation="取消已提交的复诊预约",
            impact="取消预约后将同步取消复诊提醒和出发提醒；已发送的家属通知会保留记录。如需重新预约，需要重新办理。",
            confirm_label="确认取消预约",
            reject_label="保留预约",
            notify_text="无（不会发送新通知）",
        )
        self._create_pending(
            scope="cancel_booking",
            tool="T1_appointment",
            action="cancel_booking",
            params={"appointment_id": self.appointment["appointment_id"]},
            display=display,
            purpose="cancel_booking",
        )
        self._say("取消预约前，请您确认。")

    # ------------------------------------------------------------------ 确认文本处理
    def _resolve_pending(self, pending_id: str | None) -> PendingAction | None:
        target = pending_id or self.pending_id
        pending = self.confirmations.get_pending(target)
        if not pending or pending.status != "pending":
            return None
        if self.pending_id != pending.pending_id:
            return None
        return pending

    def _confirmation_decision(self, pending: PendingAction, text: str) -> str | None:
        s = compact(text)
        if not s:
            return None
        action = pending.action
        confirm_label = compact(pending.display.get("confirm_label", ""))
        reject_label = compact(pending.display.get("reject_label", ""))
        if action in {"cancel_task", "cancel_booking"}:
            approve = {
                "确认", "确定", "同意", "我确认", "确认取消", "确认取消预约",
                "确认取消办理", "确认取消整个办理", "取消整个办理",
            } | ({confirm_label} if confirm_label else set())
            reject = {
                "不取消", "继续", "继续办理", "保留", "保留预约", "返回",
                "返回修改", "算了不取消", "还是不要取消",
            } | ({reject_label} if reject_label else set())
            if s in approve:
                return "approve"
            if s in reject:
                return "reject"
            return None

        approve_map = {
            "submit_booking": {"确认提交预约", "确认提交", "提交预约"},
            "create_reminders": {"确认创建提醒", "确认创建", "确认创建复诊提醒", "创建提醒"},
            "notify_family": {"确认发送通知", "确认发送", "确认通知", "发送通知"},
        }
        generic_approve = {"确认", "确定", "同意", "我确认"}
        generic_reject = {
            "取消", "不", "不确认", "拒绝", "返回", "返回修改", "不提交",
            "不发送", "不创建", "不用了", "不了",
        }
        approve = generic_approve | approve_map.get(action, set())
        reject = generic_reject
        if confirm_label:
            approve.add(confirm_label)
        if reject_label:
            reject.add(reject_label)
        if s in approve:
            return "approve"
        if s in reject:
            return "reject"
        return None

    def _handle_confirming_text(self, text: str) -> None:
        pending = self.pending
        if not pending:
            self._say("当前没有待确认的操作。")
            return
        strong_whole_task_cancel = bool(
            re.search(
                r"(整个|全部|这次|本次).{0,3}(办理|任务|流程)|"
                r"取消(?:整个|全部|这次|本次)?办理|停止办理|不办了|不要办了|退出办理",
                compact(text),
            )
        )
        if strong_whole_task_cancel and pending.action not in {"cancel_task", "cancel_booking"}:
            self._say(
                "当前有一个待确认的操作。为避免误操作，请先点击“返回修改”取消这个操作，"
                "再说“取消整个办理”。"
            )
            return
        decision = self._confirmation_decision(pending, text)
        if decision == "approve":
            self.approve_confirmation(pending.pending_id)
        elif decision == "reject":
            self.reject_confirmation(pending.pending_id)
        else:
            self._say(
                "为了安全，请点击确认按钮，或明确回复“确认”；如果您不想执行，请点击返回修改。"
                "含糊的回答不会被当作确认。"
            )

    # ------------------------------------------------------------------ 重试与错误处理
    def _enter_retry(
        self,
        kind: str,
        response: dict | None,
        label: str,
        context: dict | None = None,
    ) -> None:
        self.stage = "retry"
        self.retry_context = {"kind": kind, **(context or {})}
        if response:
            code = response.get("error_code")
            message = response.get("message", "")
            text = f"{label}没有成功（{code}：{message}）。系统已经自动重试过一次。"
        else:
            text = f"{label}没有成功。系统已经自动重试过一次。"
        if kind in {"submit_booking", "create_reminders", "notify_family"}:
            text += "再次尝试时需要您重新确认。"
        text += "您可以回复“再试一次”，或说“人工帮助”；要放弃本次办理请说“取消整个办理”。"
        self._say(text)

    def _handle_write_failure(self, kind: str, response: dict, label: str) -> None:
        code = response.get("error_code")
        message = response.get("message", "")
        if kind == "cancel_booking":
            self.stage = self.resume_stage_after_cancel or ("done" if self.appointment else "plan_review")
            self._say(f"{label}没有成功（{code}：{message}）。请稍后再试，或请求人工帮助。")
            return
        if kind == "modify_booking":
            self.stage = "done"
            self.candidate_slots = []
            self.reschedule_date = None
            self.reschedule_new_slot = None
            self._say(
                f"{label}没有成功（{code}：{message}）。原预约保持不变；"
                "如需重试，请再说“改约”，或请求人工帮助。"
            )
            return
        self._enter_retry(kind, response, label)

    def _handle_retry_text(self, text: str) -> None:
        if re.search(r"(再试|重试|再试一次|试一次)", text):
            context = self.retry_context or {}
            kind = context.get("kind")
            self.retry_context = None
            if kind == "query_initial":
                self._step_query_initial()
            elif kind == "conflict_check":
                self._step_conflict_check()
            elif kind == "travel":
                self._step_materials_and_travel()
            elif kind == "submit_booking":
                self._present_booking_confirmation()
            elif kind == "create_reminders":
                self._present_reminders_confirmation()
            elif kind == "notify_family":
                self._present_notify_confirmation()
            elif kind == "scan_no_slot":
                self._offer_no_slot_alternatives()
            elif kind == "scan_conflict":
                self._offer_conflict_alternatives(context.get("exclude_slot_id", ""))
            elif kind == "reschedule_query":
                try:
                    wanted = date.fromisoformat(context.get("date", ""))
                except ValueError:
                    self._say("请重新告诉我您想改到的日期。")
                    return
                if self._query_reschedule_date(wanted):
                    self._show_reschedule_options()
            elif kind == "reschedule_conflict":
                slot = next(
                    (
                        item
                        for item in self.candidate_slots
                        if item["slot_id"] == context.get("slot_id")
                    ),
                    None,
                )
                if slot:
                    self._accept_reschedule_slot(slot)
                else:
                    self._say("这个时段已经不可用了，请重新选择改约时间。")
            elif kind == "travel_after_modify":
                self._after_modify_refresh()
            else:
                self._say("当前没有可以重试的操作。")
            return
        if re.search(r"(稍后|等一会|等会|先不|先不试|晚点)", text):
            self._say("好的，您可以稍后回复“再试一次”，或说“取消整个办理”。")
            return
        self._say("您可以回复“再试一次”，或说“人工帮助”/“取消整个办理”。")

    # ------------------------------------------------------------------ 返回 / 取消 / 结束状态
    def _handle_back(self) -> None:
        if self.stage == "confirming":
            pending = self.pending
            if pending:
                self.reject_confirmation(pending.pending_id)
            else:
                self._say("当前没有待确认的操作。")
            return
        if self.stage in {"done", "canceled", "halted_emergency"}:
            self._say("当前没有可以返回的步骤。如需重新办理，请点击“开始新的办理”。")
            return
        if self.stage in {"collecting", "plan_review"}:
            if not self.answer_history:
                self._say("现在还没有可以返回的内容。")
                return
            field = self.answer_history[-1]
            self._clear_field(field)
            if field == "hospital":
                self._clear_field("department")
            self.plan = None
            self.stage = "collecting"
            self.awaiting_field = None
            self.candidate_slots = []
            self.selected_slot = None
            self.materials = []
            self.travel = None
            self._say("好的，我们返回上一步，请您重新回答。")
            self._ask_next_field()
            return
        if self.stage == "choosing_slot":
            self._rebuild_plan()
            self.stage = "plan_review"
            self._say("好的，已返回计划。确认后回复“开始办理”，也可以直接告诉我要修改的内容。")
            return
        if self.stage == "awaiting_other_date_consent":
            self._rebuild_plan()
            self.stage = "plan_review"
            self.other_date_context = None
            self._say("好的，已返回计划。您可以修改日期或医院，确认后回复“开始办理”。")
            return
        if self.stage == "retry":
            if self.appointment:
                self._say("预约已经提交，不能返回到之前的步骤。请回复“再试一次”或“取消整个办理”。")
                return
            self._rebuild_plan()
            self.stage = "plan_review"
            self.retry_context = None
            self._say("好的，已返回计划。您可以重新确认或修改信息。")
            return
        if self.stage == "rescheduling":
            self.stage = "done"
            self.candidate_slots = []
            self.reschedule_date = None
            self.reschedule_new_slot = None
            self._say("好的，已保留原预约。")
            return
        self._say("当前没有可以返回的步骤。")

    def _handle_end_state(self, text: str) -> None:
        if self.stage == "done":
            if self._is_cancel_appointment(text) or self._is_cancel_task(text):
                self._request_cancel_booking()
                return
            if re.search(r"(改|换|变更).{0,2}(医院|科室|医生)|换一家", text):
                self._say(
                    "更换医院、科室或医生需要先取消当前预约，再重新办理。"
                    "您可以说“取消预约”，我会先请您确认。"
                )
                return
            if re.search(
                r"(改约|修改预约|重新预约|重新安排|换时间|换日期|改时间|改日期|修改时间|改到|换到)",
                text,
            ):
                self._begin_reschedule(text)
                return
            self._say(
                "本次办理已经完成。如需再次办理，请点击“开始新的办理”。"
                "如果要取消已提交的预约，请说“取消预约”。"
            )
            return
        if self.stage == "canceled":
            self._say("本次办理已取消。如需重新办理，请点击“开始新的办理”。")
            return
        if self.stage == "halted_emergency":
            self._say(
                "请优先处理紧急情况：立即拨打 120 或前往最近医院急诊。"
                "如需重新办理复诊事务，请点击“开始新的办理”。"
            )

    def _halt_for_emergency(self) -> None:
        self.confirmations.cancel_all_pending()
        self.pending_id = None
        self.retry_context = None
        self.other_date_context = None
        self.stage = "halted_emergency"
        self._say(EMERGENCY_MESSAGE)

    # ------------------------------------------------------------------ 文本判定
    @staticmethod
    def _is_human_help(text: str) -> bool:
        s = compact(text)
        return bool(re.search(r"(人工|工作人员|客服|求助)", s))

    @staticmethod
    def _is_small_talk(text: str) -> bool:
        return compact(text) in {
            "你好", "您好", "你好啊", "您好啊", "在吗", "嗨", "hello", "hi",
            "早上好", "上午好", "下午好", "晚上好",
        }

    @staticmethod
    def _is_explicit_start(text: str) -> bool:
        return compact(text) in _EXPLICIT_START_WORDS

    @staticmethod
    def _is_generic_start(text: str) -> bool:
        return compact(text) in _GENERIC_START_WORDS

    @staticmethod
    def _is_back_command(text: str) -> bool:
        return compact(text) in {"返回", "返回上一步", "上一步", "退回", "返回修改"}

    @staticmethod
    def _is_cancel_task(text: str) -> bool:
        s = compact(text)
        if s in {"取消", "算了", "不办了", "不要办了", "不弄了", "不做了"}:
            return True
        return bool(
            re.search(
                r"(取消|终止|停止).{0,4}(整个|全部|这次|本次|当前)?.{0,2}(办理|任务|流程)|"
                r"(整个|全部|这次|本次)(办理|任务|流程).{0,4}(取消|不要|不办)|"
                r"(不办了|不要办了|不想办了|算了不办|退出办理|退出整个)",
                s,
            )
        )

    @staticmethod
    def _is_cancel_appointment(text: str) -> bool:
        s = compact(text)
        return bool(
            re.search(
                r"(取消|撤销|退).{0,2}(预约|挂号|复诊预约)|退号",
                s,
            )
        )

    def _reset_steps_from(self, start_step_id: str) -> None:
        if not self.plan:
            return
        start_number = int(start_step_id[1:])
        for step in self.plan.steps:
            if int(step.step_id[1:]) >= start_number and step.status not in {"CANCELED", "SKIPPED"}:
                step.status = "PENDING"
