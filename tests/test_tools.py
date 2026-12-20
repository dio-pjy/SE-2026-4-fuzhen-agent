from src.confirmation import ConfirmationManager
from src.data_store import DataStore
from src.tools import ToolRouter


def _router() -> tuple[DataStore, ConfirmationManager, ToolRouter]:
    store = DataStore()
    confirmations = ConfirmationManager()
    return store, confirmations, ToolRouter(store, confirmations)


def test_write_action_requires_confirmation_and_token_is_one_time() -> None:
    store, confirmations, tools = _router()
    slots = store.query_slots("H001", "D001", "2026-12-22")
    slot_id = slots[0]["slot_id"]

    rejected = tools.call("T1_appointment", "submit_booking", {"slot_id": slot_id})
    assert rejected["ok"] is False
    assert rejected["error_code"] == "NOT_CONFIRMED"
    assert not store.appointments

    pending = confirmations.create_pending(
        scope="submit_booking",
        tool="T1_appointment",
        action="submit_booking",
        params={"slot_id": slot_id},
        display={},
    )
    token = confirmations.approve(pending.pending_id)
    assert token

    booked = tools.call(
        "T1_appointment", "submit_booking", {"slot_id": slot_id}, confirmation_id=token
    )
    assert booked["ok"] is True
    assert booked["data"]["status"] == "CONFIRMED"
    assert len(store.appointments) == 1

    reused = tools.call(
        "T1_appointment", "submit_booking", {"slot_id": slot_id}, confirmation_id=token
    )
    assert reused["ok"] is False
    assert reused["error_code"] == "NOT_CONFIRMED"


def test_travel_plan_calculation() -> None:
    _, _, tools = _router()
    response = tools.call(
        "T3_travel",
        "plan_departure",
        {
            "origin": "home",
            "hospital_id": "H001",
            "appointment_time": "2026-12-22T08:30:00",
            "transport": "公交",
        },
    )
    assert response["ok"] is True
    assert response["data"]["depart_time"] == "2026-12-22T07:40:00"
    assert response["data"]["estimated_minutes"] == 30
    assert response["data"]["buffer_minutes"] == 20


def test_tool_failure_is_retried_once_and_logged() -> None:
    store, _, tools = _router()
    tools.injector.arm("T1_appointment", "query_slots", "TOOL_ERROR", 1)
    response = tools.call(
        "T1_appointment",
        "query_slots",
        {"hospital_id": "H001", "department_id": "D001", "date": "2026-12-22"},
    )
    assert response["ok"] is True
    attempts = [
        log
        for log in tools.logs
        if log["tool"] == "T1_appointment" and log["action"] == "query_slots"
    ]
    assert [item["attempt"] for item in attempts] == [1, 2]
    assert attempts[0]["status"] == "error"
    assert attempts[1]["status"] == "ok"


def test_no_slot_error_code() -> None:
    _, _, tools = _router()
    response = tools.call(
        "T1_appointment",
        "query_slots",
        {"hospital_id": "H001", "department_id": "D001", "date": "2026-12-23"},
    )
    assert response["ok"] is False
    assert response["error_code"] == "NO_SLOT"
    assert response["data"]["slots"] == []
