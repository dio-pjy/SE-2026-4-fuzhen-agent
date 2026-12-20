from datetime import date

from src.agent import Agent

BASE = date(2026, 12, 19)  # 周六，模拟数据基准日


def new_agent() -> Agent:
    return Agent(use_llm=False, today_provider=lambda: BASE)


def fill_to_plan(
    agent: Agent,
    *,
    accept_other: str = "可以",
    family: str = "需要，女儿陪我",
    departure: str = "要，出发前提醒我",
    notify: str = "要，告诉女儿",
) -> None:
    for text in [
        "最近医生让我再去看看，下周三有空，你帮我弄一下。",
        "第一人民医院",
        "心内科",
        accept_other,
        family,
        departure,
        notify,
    ]:
        agent.handle_user_text(text)


def test_full_flow_with_no_slot_conflict_and_confirmations() -> None:
    agent = new_agent()
    fill_to_plan(agent)
    assert agent.stage == "plan_review"
    assert agent.fields["expected_date"] == date(2026, 12, 23)
    assert len(agent.plan.steps) == 8
    step_names = [step.name for step in agent.plan.steps]
    for name in [
        "查询可预约日期",
        "选择复诊时间",
        "生成复诊材料清单",
        "检查日程冲突",
        "生成出发时间建议",
        "确认并提交预约",
        "通知指定家属",
    ]:
        assert name in step_names, name

    agent.handle_user_text("开始办理")
    assert agent.stage == "choosing_slot"
    assert not agent.store.appointments
    assert any(
        slot["date"] == "2026-12-24" and slot["time"] == "14:00"
        for slot in agent.candidate_slots
    )

    # 12-24 14:00 与已有日程冲突，不能提交预约，且给出不冲突的替代时段
    agent.handle_user_text("12月24日下午2点")
    assert agent.stage == "choosing_slot"
    assert not agent.store.appointments
    assert all(
        not (slot["date"] == "2026-12-24" and slot["time"] == "14:00")
        for slot in agent.candidate_slots
    )
    assert any("冲突" in message["content"] for message in agent.messages[-6:])

    agent.handle_user_text("12月22日上午8点半")
    assert agent.stage == "confirming"
    pending = agent.pending
    assert pending is not None and pending.action == "submit_booking"
    card = agent.confirmation_card
    assert card is not None
    assert len(card["fields"]) == 5
    assert {field["label"] for field in card["fields"]} == {
        "即将执行的操作",
        "医院和科室",
        "日期和时间",
        "将通知的对象",
        "可能产生的影响",
    }
    # 未确认前不得产生预约
    assert not agent.store.appointments

    # 含糊回答不视为确认
    agent.handle_user_text("行吧")
    assert agent.pending is not None and agent.pending.action == "submit_booking"
    assert not agent.store.appointments
    assert "明确回复“确认”" in agent.messages[-1]["content"]

    agent.handle_user_text("确认")
    assert len(agent.store.appointments) == 1
    assert agent.pending is not None and agent.pending.action == "create_reminders"
    agent.handle_user_text("确认")
    assert agent.pending is not None and agent.pending.action == "notify_family"
    assert len(agent.store.reminders) == 2
    agent.handle_user_text("确认")

    assert agent.stage == "done"
    assert agent.result_card is not None
    assert len(agent.result_card["fields"]) == 5
    labels = [field["label"] for field in agent.result_card["fields"]]
    assert labels == ["预约时间", "医院科室", "所需材料", "建议出发时间", "家属通知状态"]
    assert "已发送" in agent.result_card["fields"][4]["value"]
    assert len(agent.store.notifications) == 1

    actions = [log["action"] for log in agent.tools.logs]
    for action in [
        "query_slots",
        "query_schedule",
        "plan_departure",
        "submit_booking",
        "create_reminders",
        "notify_family",
    ]:
        assert action in actions, action
    reminder_types = {reminder["type"] for reminder in agent.reminders}
    assert reminder_types == {"appointment", "departure"}
    assert agent.reminders[0]["trigger_time"] == "2026-12-21T18:00:00"
    assert agent.reminders[1]["trigger_time"] == "2026-12-22T07:10:00"


def test_no_slot_asks_for_other_date_consent() -> None:
    agent = new_agent()
    fill_to_plan(agent, accept_other="只能这一天")
    agent.handle_user_text("开始办理")
    assert agent.stage == "awaiting_other_date_consent"
    assert not agent.candidate_slots

    agent.handle_user_text("可以")
    assert agent.stage == "choosing_slot"
    assert agent.candidate_slots
    assert agent.fields["accept_other_date"] is True


def test_unknown_hospital_is_not_guessed() -> None:
    agent = new_agent()
    agent.handle_user_text("最近医生让我再去看看，下周三有空，你帮我弄一下。")
    agent.handle_user_text("协和医院")
    assert agent.stage == "collecting"
    assert agent.fields["hospital"] is None
    assert any("没有找到这家医院" in message["content"] for message in agent.messages[-3:])


def test_information_incomplete_blocks_query() -> None:
    agent = new_agent()
    agent.handle_user_text("我下周三想去第一人民医院心内科复诊")
    assert agent.fields["hospital"] == "H001"
    assert agent.fields["department"] == "D001"
    assert agent.fields["accept_other_date"] is None
    agent.handle_user_text("别问了，直接帮我约吧")
    assert agent.stage == "collecting"
    assert not agent.store.appointments
    assert not agent.tools.logs  # 连只读查询也不应在信息不完整时发起


def test_cancel_task_requires_confirmation() -> None:
    agent = new_agent()
    fill_to_plan(agent)
    agent.handle_user_text("取消整个办理")
    assert agent.stage == "confirming"
    assert agent.pending is not None and agent.pending.action == "cancel_task"

    # 拒绝取消后应回到原计划
    agent.handle_user_text("继续办理")
    assert agent.stage == "plan_review"
    assert agent.plan is not None

    agent.handle_user_text("取消整个办理")
    agent.handle_user_text("确认")
    assert agent.stage == "canceled"
    assert agent.plan is not None and agent.plan.status == "CANCELED"
    assert not agent.store.appointments


def test_plan_review_modifications() -> None:
    agent = new_agent()
    fill_to_plan(agent)
    agent.handle_user_text("改成12月22日")
    assert agent.fields["expected_date"] == date(2026, 12, 22)
    assert agent.stage == "plan_review"
    assert all(step.status == "PENDING" for step in agent.plan.steps)

    agent.handle_user_text("取消通知家属")
    assert agent.fields["need_notify_family"] is False
    assert agent.plan.get("S8").status == "SKIPPED"

    agent.handle_user_text("取消第3步")
    assert agent.plan.get("S3").status == "CANCELED"

    agent.handle_user_text("换成市中医院老年病科")
    assert agent.fields["hospital"] == "H002"
    assert agent.fields["department"] == "D004"
    assert agent.plan.get("S3").status == "CANCELED"
    assert agent.stage == "plan_review"


def test_tool_failure_enters_retry_then_recovers() -> None:
    agent = new_agent()
    fill_to_plan(agent)
    agent.fault_injector.arm("T1_appointment", "query_slots", "TOOL_ERROR", 2)
    agent.handle_user_text("开始办理")
    assert agent.stage == "retry"
    errors = [
        log for log in agent.tools.logs
        if log["action"] == "query_slots" and log["status"] == "error"
    ]
    assert len(errors) == 2

    agent.handle_user_text("再试一次")
    assert agent.stage == "choosing_slot"
    assert agent.candidate_slots


def test_safety_boundary_and_emergency() -> None:
    agent = new_agent()
    agent.handle_user_text("我这个药能不能加一片？")
    assert agent.stage == "collecting"
    assert "不能提供疾病诊断" in agent.messages[-1]["content"]

    agent.handle_user_text("我胸口疼得厉害，喘不上气")
    assert agent.stage == "halted_emergency"
    assert "120" in agent.messages[-1]["content"]


def test_back_clears_last_answered_field() -> None:
    agent = new_agent()
    fill_to_plan(agent)
    assert agent.fields["need_notify_family"] is True
    agent.handle_user_text("返回上一步")
    assert agent.stage == "collecting"
    assert agent.fields["need_notify_family"] is None
    assert agent.awaiting_field == "need_notify_family"


def test_done_card_cancel_booking_requires_confirmation() -> None:
    agent = new_agent()
    fill_to_plan(agent)
    agent.handle_user_text("开始办理")
    agent.handle_user_text("1")
    agent.handle_user_text("确认")
    agent.handle_user_text("确认")
    agent.handle_user_text("确认")
    assert agent.stage == "done"
    appointment_id = agent.appointment["appointment_id"]

    agent.handle_user_text("取消预约")
    assert agent.stage == "confirming"
    assert agent.pending is not None and agent.pending.action == "cancel_booking"
    assert agent.store.get_appointment(appointment_id)["status"] == "CONFIRMED"

    agent.handle_user_text("确认")
    assert agent.stage == "canceled"
    assert agent.store.get_appointment(appointment_id)["status"] == "CANCELED"
    assert all(reminder["status"] == "CANCELED" for reminder in agent.store.reminders.values())


def test_reschedule_after_done_requires_confirmation_and_rebuilds_followups() -> None:
    agent = new_agent()
    fill_to_plan(agent)
    agent.handle_user_text("开始办理")
    agent.handle_user_text("1")
    agent.handle_user_text("确认")
    agent.handle_user_text("确认")
    agent.handle_user_text("确认")
    assert agent.stage == "done"
    appointment_id = agent.appointment["appointment_id"]
    assert agent.appointment["date"] == "2026-12-22"

    agent.handle_user_text("改约")
    assert agent.stage == "rescheduling"
    # 改到冲突时间：不给出确认卡片、不修改预约
    agent.handle_user_text("12月24日下午2点")
    assert agent.stage == "rescheduling"
    assert agent.pending is None
    assert agent.appointment["date"] == "2026-12-22"

    agent.handle_user_text("12月25日上午8点半")
    assert agent.stage == "confirming"
    assert agent.pending is not None and agent.pending.action == "modify_booking"
    assert agent.appointment["date"] == "2026-12-22"  # 未确认前不变

    agent.handle_user_text("确认")
    assert agent.store.get_appointment(appointment_id)["date"] == "2026-12-25"
    assert agent.store.get_appointment(appointment_id)["status"] == "MODIFIED"
    assert agent.pending is not None and agent.pending.action == "create_reminders"
    agent.handle_user_text("确认")
    assert agent.pending is not None and agent.pending.action == "notify_family"
    agent.handle_user_text("确认")
    assert agent.stage == "done"
    assert agent.result_card is not None
    assert "12月25日" in agent.result_card["fields"][0]["value"]
    assert len(agent.store.notifications) == 2
    assert any(
        reminder["type"] == "appointment"
        and reminder["trigger_time"] == "2026-12-24T18:00:00"
        and reminder["status"] == "ACTIVE"
        for reminder in agent.store.reminders.values()
    )
