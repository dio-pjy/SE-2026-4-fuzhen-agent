"""最小冒烟测试：校验模拟数据结构与引用关系（无需外部服务）。"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOCK = ROOT / "src" / "mock_data"


def _load(name: str) -> dict:
    return json.loads((MOCK / name).read_text(encoding="utf-8"))


def test_hospitals_structure() -> None:
    data = _load("hospitals.json")
    assert data["hospitals"]
    for hospital in data["hospitals"]:
        assert hospital["id"] and hospital["name"]
        assert hospital["departments"]
        for department in hospital["departments"]:
            assert department["id"] and department["name"]


def test_slots_reference_known_hospital_and_department() -> None:
    hospitals = _load("hospitals.json")["hospitals"]
    valid = {
        (hospital["id"], department["id"])
        for hospital in hospitals
        for department in hospital["departments"]
    }
    slots = _load("slots.json")["slots"]
    assert slots
    for slot in slots:
        assert (slot["hospital_id"], slot["department_id"]) in valid
        assert slot["status"] in {"available", "full"}


def test_schedule_events_have_valid_time_range() -> None:
    events = _load("schedules.json")["events"]
    for event in events:
        assert event["start"] < event["end"]


def test_user_profile_and_travel_routes() -> None:
    profile = _load("user_profile.json")
    assert profile["user_id"] == "U001"
    assert profile["home_address"]
    assert profile["default_transport"]

    travel = _load("travel.json")
    assert travel["routes"]
    for route in travel["routes"]:
        assert route["transport"] in travel["buffer_minutes"]
        assert route["duration_min"] > 0
