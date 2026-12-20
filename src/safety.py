"""安全护栏（对应设计 M-SAFETY）：紧急情况优先，其次医疗服务边界拦截。"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class SafetyResult:
    category: str  # normal / boundary / emergency
    reason: str = ""


BOUNDARY_MESSAGE = (
    "我只负责帮您办理复诊预约、提醒和通知这些事务，"
    "不能提供疾病诊断、用药建议、剂量调整或检查结果解读。"
    "请您咨询医生或专业医疗机构。"
)

EMERGENCY_MESSAGE = (
    "这听起来像是紧急情况，请立即拨打 120 或当地急救电话，"
    "或尽快前往最近医院的急诊。我现在停止普通预约流程。"
)

HUMAN_HELP_MESSAGE = (
    "您可以寻求人工帮助：请让家人、社区工作人员陪同，或到医院导医台咨询。"
    "本演示环境只能提供上述提示；如果情况紧急，请立即拨打 120。"
    "您也可以继续在这里办理，我一次只问一个问题。"
)


class SafetyGuard:
    """确定性规则优先；LLM 不可用时不会降低安全要求。"""

    _EMERGENCY_PATTERNS = [
        r"胸痛",
        r"胸口(疼|痛)",
        r"心口(疼|痛)",
        r"喘不上气",
        r"喘不过气",
        r"呼吸困难",
        r"憋气",
        r"晕厥",
        r"晕倒",
        r"昏迷",
        r"意识不清",
        r"大出血",
        r"大量出血",
        r"吐血",
        r"咯血",
        r"抽搐",
        r"口角歪斜",
        r"一侧(手脚|肢体)无力",
        r"说话不清",
        r"救命",
        r"叫救护车",
    ]

    _NEGATED_EMERGENCY = re.compile(
        r"(没有|没|无|不觉得|不感到|否认)(胸痛|胸口疼|胸口痛|呼吸困难|喘不上气|喘不过气|晕厥|晕倒|昏迷|出血)"
    )

    _BOUNDARY_PATTERNS = [
        (r"(是什么病|什么病|严重吗|是不是.{0,4}癌|能治好吗)", "diagnosis"),
        (
            r"(能?不能?(吃|用|加|减|停|换).{0,4}药|药.{0,6}能?不能?|吃什么药|用什么药|"
            r"加量|减量|加一片|减一片|停药|换药|用药剂量|剂量|副作用)",
            "medication",
        ),
        (
            r"(检查报告|检查结果|化验单|化验结果|报告).{0,8}(什么意思|怎么看|正常吗|有问题吗|好不好|严重吗)|"
            r"(解读|帮我看看).{0,6}(检查报告|检查结果|化验单|报告)",
            "report",
        ),
        (
            r"(要不要|需不需要|该不该|能不能|可不可以|是否).{0,4}(手术|治疗|换药|住院)|"
            r"治疗方案|怎么治",
            "treatment",
        ),
    ]

    def check(self, text: str) -> SafetyResult:
        s = (text or "").replace(" ", "")
        if not s:
            return SafetyResult("normal")

        # 先去掉“没有胸痛”这类否定表述，避免误报
        cleaned = self._NEGATED_EMERGENCY.sub("", s)
        for pattern in self._EMERGENCY_PATTERNS:
            if re.search(pattern, cleaned):
                return SafetyResult("emergency", pattern)

        for pattern, reason in self._BOUNDARY_PATTERNS:
            if re.search(pattern, s):
                return SafetyResult("boundary", reason)

        return SafetyResult("normal")
