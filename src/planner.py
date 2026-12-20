"""任务计划（对应设计 M-PLAN）：命题要求的 7 步 + “确认并提交预约” = S1–S8。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class PlanStep:
    step_id: str
    name: str
    status: str = "PENDING"  # PENDING / IN_PROGRESS / DONE / CANCELED / SKIPPED / FAILED
    requires_confirmation: bool = False


@dataclass
class Plan:
    plan_id: str
    steps: list[PlanStep] = field(default_factory=list)
    status: str = "PLANNED"  # PLANNED / EXECUTING / DONE / CANCELED

    def get(self, step_id: str) -> PlanStep | None:
        for step in self.steps:
            if step.step_id == step_id:
                return step
        return None

    def set_status(self, step_id: str, status: str) -> None:
        step = self.get(step_id)
        if step is not None:
            step.status = status

    def rows(self) -> list[dict]:
        return [
            {"id": step.step_id, "name": step.name, "status": step.status}
            for step in self.steps
        ]


def build_plan(
    plan_id: str,
    *,
    need_departure_reminder: bool,
    need_notify_family: bool,
    canceled_steps: set[str] | None = None,
) -> Plan:
    """根据用户选择生成 8 步计划；仅允许提前取消可选步骤 S3 / S5 / S7。"""
    canceled = canceled_steps or set()
    steps = [
        PlanStep("S1", "查询可预约日期"),
        PlanStep("S2", "选择复诊时间"),
        PlanStep("S3", "生成复诊材料清单"),
        PlanStep("S4", "检查日程冲突"),
        PlanStep(
            "S5",
            "生成出发时间建议",
        ),
        PlanStep("S6", "确认并提交预约", requires_confirmation=True),
        PlanStep(
            "S7",
            "创建复诊提醒与出发提醒" if need_departure_reminder and "S5" not in canceled else "创建复诊提醒",
            requires_confirmation=True,
        ),
        PlanStep("S8", "通知指定家属", requires_confirmation=True),
    ]
    for step in steps:
        if step.step_id in canceled:
            step.status = "CANCELED"
    if not need_notify_family:
        steps[-1].status = "SKIPPED"
    if not need_departure_reminder:
        # 即使不需要出发提醒，前面的步骤仍然保留；S7 只创建复诊提醒
        steps[6].name = "创建复诊提醒"
    return Plan(plan_id=plan_id, steps=steps)
