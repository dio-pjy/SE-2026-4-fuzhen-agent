"""本地模拟数据与运行时状态（对应设计 M-DATA）。

所有业务数据来自 src/mock_data/*.json，均为虚构数据。
静态数据文件只读；预约、提醒、通知等运行时状态保存在内存中，重启后恢复初始状态。
"""
from __future__ import annotations

import copy
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable

from .parsing import time_from_hhmm


class DataStore:
    def __init__(self, data_dir: Path | str | None = None, now_fn: Callable[[], datetime] | None = None) -> None:
        base_dir = Path(__file__).resolve().parent
        self.data_dir = Path(data_dir) if data_dir else base_dir / "mock_data"
        self._now = now_fn or datetime.now
        self.hospitals: list[dict] = self._load("hospitals.json")["hospitals"]
        self.slots: list[dict] = self._load("slots.json")["slots"]
        self.profile: dict = self._load("user_profile.json")
        self.events: list[dict] = self._load("schedules.json")["events"]
        self.contacts: list[dict] = self._load("contacts.json")["contacts"]
        self.materials: list[dict] = self._load("materials.json")["materials"]
        travel = self._load("travel.json")
        self.travel_routes: list[dict] = travel["routes"]
        self.travel_buffers: dict[str, int] = travel["buffer_minutes"]
        self.appointments: dict[str, dict] = {}
        self.reminders: dict[str, dict] = {}
        self.notifications: dict[str, dict] = {}
        self._counters = {"A": 0, "R": 0, "N": 0}

    def _load(self, name: str) -> dict:
        return json.loads((self.data_dir / name).read_text(encoding="utf-8"))

    # ---------- 基础属性与编号 ----------
    @property
    def user_id(self) -> str:
        return self.profile["user_id"]

    @property
    def home_address(self) -> str:
        return self.profile["home_address"]

    @property
    def default_transport(self) -> str:
        return self.profile.get("default_transport", "公交")

    def next_id(self, prefix: str) -> str:
        self._counters[prefix] = self._counters.get(prefix, 0) + 1
        return f"{prefix}-{self._counters[prefix]:04d}"

    # ---------- 医院 / 科室匹配 ----------
    def get_hospital(self, hospital_id: str | None) -> dict | None:
        for hospital in self.hospitals:
            if hospital["id"] == hospital_id:
                return hospital
        return None

    def get_department(self, department_id: str | None) -> dict | None:
        for hospital in self.hospitals:
            for department in hospital["departments"]:
                if department["id"] == department_id:
                    return {
                        **department,
                        "hospital_id": hospital["id"],
                        "hospital_name": hospital["name"],
                    }
        return None

    def department_valid(self, hospital_id: str | None, department_id: str | None) -> bool:
        hospital = self.get_hospital(hospital_id)
        if not hospital or not department_id:
            return False
        return any(department["id"] == department_id for department in hospital["departments"])

    def find_hospitals(self, text: str) -> list[dict]:
        """按医院名称 / 别名在文本中匹配，返回所有匹配的医院（去重、按 id 排序）。"""
        normalized = (text or "").replace(" ", "")
        found: dict[str, dict] = {}
        for hospital in self.hospitals:
            keys = [hospital["name"], *hospital.get("aliases", [])]
            if any(key and key.replace(" ", "") in normalized for key in keys):
                found[hospital["id"]] = hospital
        return [found[key] for key in sorted(found)]

    def find_departments(self, text: str, hospital_id: str | None = None) -> list[dict]:
        """按科室名称 / 别名匹配；可限定在某家医院内。返回附带医院信息的科室。"""
        normalized = (text or "").replace(" ", "")
        found: dict[tuple[str, str], dict] = {}
        for hospital in self.hospitals:
            if hospital_id and hospital["id"] != hospital_id:
                continue
            for department in hospital["departments"]:
                keys = [department["name"], *department.get("aliases", [])]
                if any(key and key.replace(" ", "") in normalized for key in keys):
                    found[(hospital["id"], department["id"])] = {
                        **department,
                        "hospital_id": hospital["id"],
                        "hospital_name": hospital["name"],
                    }
        return [found[key] for key in sorted(found)]

    def hospital_names(self) -> list[str]:
        return [hospital["name"] for hospital in self.hospitals]

    def department_names(self, hospital_id: str | None = None) -> list[str]:
        names: list[str] = []
        for hospital in self.hospitals:
            if hospital_id and hospital["id"] != hospital_id:
                continue
            names.extend(department["name"] for department in hospital["departments"])
        return names

    # ---------- 时段 / 预约 ----------
    def _slot(self, slot_id: str) -> dict | None:
        for slot in self.slots:
            if slot["slot_id"] == slot_id:
                return slot
        return None

    def get_slot(self, slot_id: str) -> dict | None:
        slot = self._slot(slot_id)
        return copy.deepcopy(slot) if slot else None

    def query_slots(self, hospital_id: str, department_id: str, date_text: str) -> list[dict]:
        result = [
            copy.deepcopy(slot)
            for slot in self.slots
            if slot["hospital_id"] == hospital_id
            and slot["department_id"] == department_id
            and slot["date"] == date_text
            and slot["status"] == "available"
        ]
        result.sort(key=lambda item: item["time"])
        return result

    def create_appointment(self, slot_id: str) -> dict | None:
        slot = self._slot(slot_id)
        if not slot or slot["status"] != "available":
            return None
        slot["status"] = "booked"
        appointment = {
            "appointment_id": self.next_id("A"),
            "user_id": self.user_id,
            "slot_id": slot["slot_id"],
            "hospital_id": slot["hospital_id"],
            "department_id": slot["department_id"],
            "date": slot["date"],
            "time": slot["time"],
            "status": "CONFIRMED",
            "created_at": self._now().isoformat(timespec="seconds"),
        }
        self.appointments[appointment["appointment_id"]] = appointment
        return copy.deepcopy(appointment)

    def get_appointment(self, appointment_id: str) -> dict | None:
        appointment = self.appointments.get(appointment_id)
        return copy.deepcopy(appointment) if appointment else None

    def cancel_appointment(self, appointment_id: str) -> dict | None:
        appointment = self.appointments.get(appointment_id)
        if not appointment or appointment["status"] == "CANCELED":
            return None
        appointment["status"] = "CANCELED"
        slot = self._slot(appointment["slot_id"])
        if slot:
            slot["status"] = "available"
        for reminder in self.reminders.values():
            if reminder["appointment_id"] == appointment_id and reminder["status"] == "ACTIVE":
                reminder["status"] = "CANCELED"
        return copy.deepcopy(appointment)

    def modify_appointment(self, appointment_id: str, new_slot_id: str) -> dict | None:
        appointment = self.appointments.get(appointment_id)
        new_slot = self._slot(new_slot_id)
        if not appointment or appointment["status"] == "CANCELED":
            return None
        if not new_slot or new_slot["status"] != "available":
            return None
        old_slot = self._slot(appointment["slot_id"])
        if old_slot:
            old_slot["status"] = "available"
        new_slot["status"] = "booked"
        appointment.update(
            {
                "slot_id": new_slot["slot_id"],
                "hospital_id": new_slot["hospital_id"],
                "department_id": new_slot["department_id"],
                "date": new_slot["date"],
                "time": new_slot["time"],
                "status": "MODIFIED",
            }
        )
        for reminder in self.reminders.values():
            if reminder["appointment_id"] == appointment_id and reminder["status"] == "ACTIVE":
                reminder["status"] = "CANCELED"
        return copy.deepcopy(appointment)

    # ---------- 日程与冲突 ----------
    def query_events(self, user_id: str, date_text: str) -> list[dict]:
        if user_id != self.user_id:
            return []
        return [copy.deepcopy(event) for event in self.events if event["date"] == date_text]

    def conflict_for_slot(self, slot: dict) -> dict | None:
        """预约时段按 60 分钟估算，检查与已有日程的重叠。"""
        slot_date = date.fromisoformat(slot["date"])
        start = datetime.combine(slot_date, time_from_hhmm(slot["time"]))
        end = start + timedelta(minutes=60)
        for event in self.events:
            if event["date"] != slot["date"]:
                continue
            event_start = datetime.combine(slot_date, time_from_hhmm(event["start"]))
            event_end = datetime.combine(slot_date, time_from_hhmm(event["end"]))
            if start < event_end and event_start < end:
                return copy.deepcopy(event)
        return None

    def create_reminders(self, appointment_id: str, reminders: list[dict]) -> list[dict] | None:
        appointment = self.appointments.get(appointment_id)
        if not appointment or appointment["status"] == "CANCELED":
            return None
        created: list[dict] = []
        for item in reminders:
            reminder = {
                "reminder_id": self.next_id("R"),
                "user_id": self.user_id,
                "appointment_id": appointment_id,
                "type": item["type"],
                "title": item["title"],
                "trigger_time": item["trigger_time"],
                "status": "ACTIVE",
                "created_at": self._now().isoformat(timespec="seconds"),
            }
            self.reminders[reminder["reminder_id"]] = reminder
            created.append(copy.deepcopy(reminder))
        return created

    # ---------- 联系人 / 材料 / 出行 ----------
    def get_contact(self, contact_id: str | None) -> dict | None:
        for contact in self.contacts:
            if contact["contact_id"] == contact_id:
                return copy.deepcopy(contact)
        return None

    def find_contact_by_relation(self, text: str) -> dict | None:
        s = text or ""
        for contact in self.contacts:
            if contact.get("relation") and contact["relation"] in s:
                return copy.deepcopy(contact)
        if any(word in s for word in ("家属", "家人")):
            if len(self.contacts) == 1:
                return copy.deepcopy(self.contacts[0])
        return None

    def default_contact(self) -> dict | None:
        return copy.deepcopy(self.contacts[0]) if self.contacts else None

    def materials_for(self, hospital_id: str, department_id: str) -> list[str]:
        for item in self.materials:
            if item["hospital_id"] == hospital_id and item["department_id"] == department_id:
                return list(item["items"])
        return []

    def get_route(self, hospital_id: str, transport: str) -> dict | None:
        for route in self.travel_routes:
            if route["hospital_id"] == hospital_id and route["transport"] == transport:
                return copy.deepcopy(route)
        return None

    def get_buffer(self, transport: str) -> int | None:
        value = self.travel_buffers.get(transport)
        return int(value) if value is not None else None

    def resolve_origin(self, origin: str | None) -> str:
        if not origin or origin in {"home", "家", "住址", "家里"}:
            return self.home_address
        return origin

    def create_notification(self, contact_id: str, appointment_id: str, content: str) -> dict | None:
        contact = self.get_contact(contact_id)
        appointment = self.appointments.get(appointment_id)
        if not contact or not appointment or appointment["status"] == "CANCELED":
            return None
        notification = {
            "notification_id": self.next_id("N"),
            "contact_id": contact_id,
            "appointment_id": appointment_id,
            "content": content,
            "channel": contact.get("channel", "模拟站内信"),
            "status": "SENT",
            "sent_at": self._now().isoformat(timespec="seconds"),
        }
        self.notifications[notification["notification_id"]] = notification
        return copy.deepcopy(notification)

    # ---------- 其他辅助 ----------
    def max_slot_date(self) -> date | None:
        dates = [date.fromisoformat(slot["date"]) for slot in self.slots]
        return max(dates) if dates else None

    def snapshot_counts(self) -> dict[str, int]:
        return {
            "appointments": len(self.appointments),
            "reminders": len(self.reminders),
            "notifications": len(self.notifications),
        }
