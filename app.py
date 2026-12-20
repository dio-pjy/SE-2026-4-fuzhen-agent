"""复诊事项协同办理智能体 —— Streamlit 演示入口。

本地启动：streamlit run app.py
"""
from __future__ import annotations

import html
import json
from datetime import date

import streamlit as st

from src.agent import Agent
from src.config import settings
from src.parsing import format_slot_label

st.set_page_config(
    page_title="复诊事项协同办理",
    page_icon="🏥",
    layout="centered",
    initial_sidebar_state="collapsed",
)

# 适老化基础样式：大字号、高对比度、足够大的点击区域（详见 NFR-02）
st.markdown(
    """
    <style>
    html, body, [class*="css"] { font-size: 20px; }
    [data-testid="stChatMessageContent"] { font-size: 21px; }
    .stChatInput textarea { font-size: 20px; }
    .stButton > button { font-size: 20px; min-height: 3.2rem; }
    .card-field { font-size: 24px; line-height: 1.65; margin: 0.45rem 0; }
    .plan-row { font-size: 20px; line-height: 1.8; margin: 0.2rem 0; }
    </style>
    """,
    unsafe_allow_html=True,
)

STAGE_TITLES = {
    "collecting": "正在了解您的复诊需求",
    "plan_review": "请查看并确认办理计划",
    "choosing_slot": "请选择复诊时间",
    "confirming": "请确认下面的操作",
    "retry": "上一步没有成功，请选择",
    "awaiting_other_date_consent": "是否接受其他日期",
    "rescheduling": "请选择新的复诊时间",
    "done": "办理完成",
    "canceled": "本次办理已取消",
    "halted_emergency": "请优先处理紧急情况",
}

PLAN_STATUS = {
    "PENDING": "待办",
    "IN_PROGRESS": "进行中",
    "DONE": "已完成",
    "CANCELED": "已取消",
    "SKIPPED": "不需要（跳过）",
    "FAILED": "未完成",
}

FAULT_OPTIONS = {
    "预约查询（T1 query_slots）": ("T1_appointment", "query_slots", "TOOL_ERROR"),
    "提交预约（T1 submit_booking）": ("T1_appointment", "submit_booking", "BOOKING_FAILED"),
    "日程查询（T2 query_schedule）": ("T2_schedule", "query_schedule", "TOOL_TIMEOUT"),
    "创建提醒（T2 create_reminders）": ("T2_schedule", "create_reminders", "TOOL_ERROR"),
    "出行规划（T3 plan_departure）": ("T3_travel", "plan_departure", "TOOL_TIMEOUT"),
    "家属通知（T4 notify_family）": ("T4_notify", "notify_family", "TOOL_ERROR"),
}


def reset_agent() -> None:
    st.session_state.agent = Agent()
    st.rerun()


if "agent" not in st.session_state:
    st.session_state.agent = Agent()

agent: Agent = st.session_state.agent


def fields_html(fields: list[dict]) -> str:
    return "".join(
        f'<div class="card-field"><b>{html.escape(str(field.get("label", "")))}：</b>'
        f'{html.escape(str(field.get("value", "")))}</div>'
        for field in fields
    )


def render_tool_logs() -> None:
    with st.expander("演示用：工具调用记录", expanded=False):
        logs = list(reversed(agent.tools.logs))[-40:]
        if not logs:
            st.write("暂无调用记录。")
            return
        st.caption(
            f"共记录 {len(agent.tools.logs)} 次调用（含每次重试）；待触发故障："
            f"{agent.fault_injector.pending_count()} 次"
        )
        for log in logs:
            status = "成功" if log["status"] == "ok" else f"失败（{log['error_code']}）"
            st.markdown(
                f"**{log['trace_id']} · {log['tool']}.{log['action']} · {status} · 第 {log['attempt']} 次**"
            )
            caption = log["timestamp"]
            if log.get("confirmation_id"):
                caption += f" · confirmation_id={log['confirmation_id']}"
            st.caption(caption)
            st.code(
                json.dumps(
                    {"params": log["params"], "response": log["response"]},
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                ),
                language="json",
            )
            st.divider()


# --------------------------------------------------------------------- 侧栏
with st.sidebar:
    st.header("复诊办理助手")
    if st.button("开始新的办理", use_container_width=True, key="sidebar_new_session"):
        reset_agent()
    if settings.llm_enabled:
        st.caption(f"大模型：DeepSeek（{settings.model}）")
    else:
        st.caption("大模型：未配置，使用本地规则模式")
        st.caption("在 .env 中设置 DEEPSEEK_API_KEY 后可启用 DeepSeek 口语理解。")
    max_slot_date = agent.store.max_slot_date()
    if max_slot_date and max_slot_date < date.today():
        st.warning("模拟号源日期已经过期。请更新 src/mock_data/*.json 中的日期后再演示。")

    with st.expander("快捷操作", expanded=False):
        if st.button("返回上一步", use_container_width=True, key="sidebar_back"):
            agent.go_back()
            st.rerun()
        if st.button("取消本次办理", use_container_width=True, key="sidebar_cancel"):
            agent.request_cancel_task()
            st.rerun()
        if st.button("人工帮助", use_container_width=True, key="sidebar_help"):
            agent.request_human_help()
            st.rerun()

    with st.expander("语音（模拟）", expanded=False):
        with st.form("voice_form", clear_on_submit=True):
            voice_text = st.text_input(
                "请输入模拟语音内容",
                placeholder="例如：我下周三想去第一人民医院心内科复诊",
            )
            voice_submitted = st.form_submit_button("发送模拟语音")
        if voice_submitted and voice_text.strip():
            agent.handle_user_text(voice_text.strip())
            st.rerun()

    with st.expander("故障注入（演示）", expanded=False):
        st.caption("仅用于演示工具调用失败与自动重试；连续失败 2 次会在重试后仍失败。")
        choice = st.selectbox("注入对象", list(FAULT_OPTIONS), key="fault_choice")
        count = st.number_input(
            "连续失败次数",
            min_value=1,
            max_value=2,
            value=2,
            step=1,
            key="fault_count",
        )
        if st.button("注入故障", use_container_width=True, key="fault_arm"):
            tool, action, code = FAULT_OPTIONS[choice]
            agent.fault_injector.arm(tool, action, code, int(count))
            st.rerun()
        if st.button("清除故障注入", use_container_width=True, key="fault_clear"):
            agent.fault_injector.clear()
            st.rerun()
        st.caption(f"当前待触发的故障次数：{agent.fault_injector.pending_count()}")


# --------------------------------------------------------------------- 主区域
st.title("复诊事项协同办理")
st.caption("软件工程学实验 · 第 4 组 · 本地演示原型")
st.subheader(STAGE_TITLES.get(agent.stage, "复诊办理"))
st.info(
    "本系统只办理复诊预约、提醒和通知等事务；预约、日程、出行、通知均为本地模拟。"
    "系统不提供疾病诊断、用药建议或检查结果解读。"
)

for message in agent.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

if agent.plan is not None and agent.stage in {
    "plan_review",
    "choosing_slot",
    "confirming",
    "retry",
    "awaiting_other_date_consent",
}:
    with st.expander("办理计划（共 8 步）", expanded=(agent.stage == "plan_review")):
        for step in agent.plan.steps:
            status = PLAN_STATUS.get(step.status, step.status)
            st.markdown(
                f'<div class="plan-row"><b>{step.step_id}　{html.escape(step.name)}</b>　{status}</div>',
                unsafe_allow_html=True,
            )

if agent.stage == "plan_review":
    if st.button("开始办理", type="primary", use_container_width=True, key="start_plan_button"):
        agent.start_plan()
        st.rerun()

if agent.stage in {"choosing_slot", "rescheduling"} and agent.candidate_slots:
    st.markdown(
        "### 请选择复诊时间" if agent.stage == "choosing_slot" else "### 请选择新的复诊时间"
    )
    for slot in agent.candidate_slots[:4]:
        if st.button(
            format_slot_label(slot),
            use_container_width=True,
            key=f"slot_button_{slot['slot_id']}",
        ):
            if agent.stage == "choosing_slot":
                agent.select_slot(slot["slot_id"])
            else:
                agent.select_reschedule_slot(slot["slot_id"])
            st.rerun()

if agent.stage == "confirming" and agent.confirmation_card:
    card = agent.confirmation_card
    st.markdown("### 请确认以下操作")
    with st.container(border=True):
        st.markdown(fields_html(card["fields"]), unsafe_allow_html=True)
    left, right = st.columns(2)
    with left:
        if st.button(
            card["confirm_label"],
            type="primary",
            use_container_width=True,
            key=f"confirm_button_{card['pending_id']}",
        ):
            agent.approve_confirmation(card["pending_id"])
            st.rerun()
    with right:
        if st.button(
            card["reject_label"],
            use_container_width=True,
            key=f"reject_button_{card['pending_id']}",
        ):
            agent.reject_confirmation(card["pending_id"])
            st.rerun()

if agent.stage == "retry":
    left, right = st.columns(2)
    with left:
        if st.button("再试一次", type="primary", use_container_width=True, key="retry_button"):
            agent.handle_user_text("再试一次")
            st.rerun()
    with right:
        if st.button("人工帮助", use_container_width=True, key="retry_help_button"):
            agent.request_human_help()
            st.rerun()

if agent.stage == "awaiting_other_date_consent":
    left, right = st.columns(2)
    with left:
        if st.button("可以换其他日期", type="primary", use_container_width=True, key="consent_yes"):
            agent.handle_user_text("可以")
            st.rerun()
    with right:
        if st.button("只按原来的日期", use_container_width=True, key="consent_no"):
            agent.handle_user_text("不行")
            st.rerun()

if agent.stage == "done" and agent.result_card:
    st.markdown("### 事项卡片")
    with st.container(border=True):
        st.markdown(fields_html(agent.result_card["fields"]), unsafe_allow_html=True)
    if agent.appointment and agent.appointment.get("status") != "CANCELED":
        left, middle, right = st.columns(3)
        with left:
            if st.button(
                "开始新的办理", type="primary", use_container_width=True, key="done_new_session"
            ):
                reset_agent()
        with middle:
            if st.button("修改预约", use_container_width=True, key="done_modify_booking"):
                agent.handle_user_text("改约")
                st.rerun()
        with right:
            if st.button("取消预约", use_container_width=True, key="done_cancel_booking"):
                agent.handle_user_text("取消预约")
                st.rerun()
    else:
        if st.button("开始新的办理", type="primary", use_container_width=True, key="done_new_session"):
            reset_agent()

if agent.stage in {"canceled", "halted_emergency"}:
    if st.button("开始新的办理", type="primary", use_container_width=True, key="end_new_session"):
        reset_agent()

render_tool_logs()

st.caption(
    "演示原型：所有预约、提醒和通知均为本地模拟；系统不提供疾病诊断、用药建议或检查结果解读。"
)

prompt = st.chat_input("请像平时说话一样告诉我您的复诊安排……")
if prompt:
    agent.handle_user_text(prompt)
    st.rerun()
