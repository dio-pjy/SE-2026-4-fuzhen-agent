"""面向银发群体的复诊事项协同办理智能体 —— Streamlit 原型入口（骨架）。

当前仅实现适老化界面骨架与占位回复；业务编排、DeepSeek 适配与模拟工具
将在 feature/* 分支中实现。

本地启动：streamlit run app.py
"""
from __future__ import annotations

import streamlit as st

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
    .stChatInput textarea { font-size: 20px; }
    .stButton > button { font-size: 20px; min-height: 3rem; }
    </style>
    """,
    unsafe_allow_html=True,
)

st.title("复诊事项协同办理")
st.caption("软件工程学实验 · 第 4 组 · 原型骨架 v0.1")

if "messages" not in st.session_state:
    st.session_state.messages = []

st.info("请像平时说话一样描述复诊需求，一次只说一件事即可。")

for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

prompt = st.chat_input("请告诉我您想怎么安排复诊……")
if prompt:
    st.session_state.messages.append({"role": "user", "content": prompt})
    reply = "（骨架阶段）已收到您的需求。智能体流程尚未接入，将在功能分支中实现。"
    st.session_state.messages.append({"role": "assistant", "content": reply})
    st.rerun()
