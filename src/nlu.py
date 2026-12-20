"""需求理解（对应设计 M-NLU）：确定性规则优先，DeepSeek 只补充理解结果。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .data_store import DataStore
from .parsing import parse_date, parse_transport, parse_yes_no

BOOL_FIELDS = (
    "accept_other_date",
    "need_family_accompany",
    "need_departure_reminder",
    "need_notify_family",
)


@dataclass
class NLUResult:
    intent: str = "other"
    updates: dict[str, Any] = field(default_factory=dict)
    ambiguous: dict[str, list[str]] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    family_relation: str | None = None
    transport: str | None = None
    source: str = "rules"
    llm_used: bool = False


class NLU:
    def __init__(self, store: DataStore, use_llm: bool = False) -> None:
        self.store = store
        self.use_llm = use_llm

    def parse(
        self,
        text: str,
        *,
        base_date: date,
        awaiting_field: str | None = None,
        fields: dict[str, Any] | None = None,
    ) -> NLUResult:
        current = fields or {}
        result = self._parse_rules(text, base_date, awaiting_field, current)
        if self.use_llm:
            try:
                data = self._parse_llm(text, base_date, awaiting_field, current)
                if data:
                    self._merge_llm(result, data, base_date, current)
            except Exception:
                # LLM 不可用、超时或输出非法时直接使用规则结果
                pass
        return result

    # ---------- 规则解析 ----------
    def _parse_rules(
        self,
        text: str,
        base_date: date,
        awaiting_field: str | None,
        current: dict[str, Any],
    ) -> NLUResult:
        result = NLUResult()
        s = text or ""

        # 日期
        parsed_date = parse_date(s, base_date)
        if parsed_date is not None:
            if parsed_date < base_date:
                result.errors["expected_date"] = "past"
            else:
                result.updates["expected_date"] = parsed_date

        # 医院
        hospitals = self.store.find_hospitals(s)
        if len(hospitals) == 1:
            result.updates["hospital"] = hospitals[0]["id"]
        elif len(hospitals) > 1:
            result.ambiguous["hospital"] = [item["name"] for item in hospitals]
        elif awaiting_field == "hospital" or re.search(r"(医院|诊所|卫生院)", s):
            result.errors["hospital"] = "unknown"

        # 科室：优先按文本中出现的（新）医院过滤；否则按当前已知医院过滤
        hospital_id = result.updates.get("hospital") or current.get("hospital")
        departments = self.store.find_departments(s, hospital_id=hospital_id)
        if len(departments) == 1:
            dept = departments[0]
            if hospital_id is None or dept["hospital_id"] == hospital_id:
                result.updates["department"] = dept["id"]
                if hospital_id is None:
                    result.updates["hospital"] = dept["hospital_id"]
        elif len(departments) > 1:
            seen: list[str] = []
            for dept in departments:
                label = f"{dept['name']}（{dept['hospital_name']}）" if not hospital_id else dept["name"]
                if label not in seen:
                    seen.append(label)
            result.ambiguous["department"] = seen
        elif awaiting_field == "department" or re.search(
            r"(?:挂|看|就诊|要去|去).{0,6}[\u4e00-\u9fff]{1,5}(?:科|门诊)", s
        ):
            result.errors["department"] = "unknown"

        # 对当前正在询问的是非字段优先使用点对点回答
        if awaiting_field in BOOL_FIELDS:
            value = parse_yes_no(s, awaiting_field)
            if value is not None:
                result.updates[awaiting_field] = value

        # 其他是非字段：只识别明确表达，避免把“可以”误当成某个字段
        if "accept_other_date" not in result.updates:
            if re.search(
                r"(可以|能|接受|同意).{0,4}(换|改|选)?(其他|别的|另外)(日期|日子|时间)|"
                r"(其他|别的|另外)(日期|日子|时间).{0,4}(可以|都行|没问题|接受)",
                s,
            ):
                result.updates["accept_other_date"] = True
            elif re.search(
                r"(只能|只接受|必须)(是|在)?(这|那)(一)?天|"
                r"(其他|别的)(日期|日子|时间)?(不行|不可以|不接受)",
                s,
            ):
                result.updates["accept_other_date"] = False

        if "need_family_accompany" not in result.updates:
            if re.search(
                r"(不需要|不用|不要|无需).{0,4}(?:家人|家属|女儿|儿子|老伴)?(?:陪同|陪)|"
                r"(不用|不需要|不要).{0,2}陪",
                s,
            ):
                result.updates["need_family_accompany"] = False
            elif re.search(
                r"(需要|要).{0,4}(?:家人|家属|女儿|儿子|老伴).{0,2}(?:陪同|陪)|"
                r"(女儿|儿子|老伴|家人|家属).{0,2}(?:陪同|陪)",
                s,
            ):
                result.updates["need_family_accompany"] = True

        if "need_departure_reminder" not in result.updates:
            if re.search(r"(不需要|不用|不要|无需).{0,4}(?:出行|出发|出门)?提醒", s):
                result.updates["need_departure_reminder"] = False
            elif re.search(
                r"(?:出发前|出门前|走之前).{0,4}(?:提醒|叫我)|"
                r"(?:需要|要).{0,2}(?:出行|出发|出门).{0,2}提醒",
                s,
            ):
                result.updates["need_departure_reminder"] = True

        if "need_notify_family" not in result.updates:
            if re.search(
                r"(不用|不需要|不要|无需).{0,2}(?:告诉|通知|告知)|"
                r"(?:不|别)(?:用)?(?:告诉|通知|告知)",
                s,
            ):
                result.updates["need_notify_family"] = False
            elif re.search(
                r"(?:告诉|通知|告知).{0,4}(?:一下)?(?:女儿|儿子|家属|家人|老伴)|"
                r"(?:需要|要).{0,2}(?:通知|告知)(?:家属|家人)",
                s,
            ):
                result.updates["need_notify_family"] = True

        # 家属称呼与交通方式
        relation_match = re.search(r"(女儿|儿子|老伴儿|老伴|妻子|丈夫|家属|家人)", s)
        if relation_match:
            result.family_relation = relation_match.group(1)
        result.transport = parse_transport(s)

        # 意图
        if (
            re.search(r"(复诊|复查|预约|挂号|医生让|看病|就诊|安排)", s)
            or result.updates
            or result.ambiguous
            or result.errors
        ):
            result.intent = "book_followup"
        elif re.search(r"(取消|不办|算了|退出)", s):
            result.intent = "cancel"
        return result

    # ---------- DeepSeek 辅助理解 ----------
    def _parse_llm(
        self,
        text: str,
        base_date: date,
        awaiting_field: str | None,
        current: dict[str, Any],
    ) -> dict | None:
        from .llm import chat, is_llm_configured

        if not is_llm_configured():
            return None
        current_labels = {key: value for key, value in current.items() if value is not None}
        system_prompt = (
            "你是复诊事项协同办理智能体的需求理解模块。你只负责把用户的话解析为 JSON，"
            "不提供医疗建议，不决定工具调用。无法确定的值必须为 null，禁止猜测。\n"
            f"今天是 {base_date.isoformat()}。\n"
            f"当前已记录信息：{json.dumps(current_labels, ensure_ascii=False, default=str)}；"
            f"当前正在询问：{awaiting_field or '无'}。\n"
            "请只输出一个 JSON 对象，字段：\n"
            "intent（book_followup/modify/cancel/other）、"
            "hospital（医院名称或 null）、department（科室名称或 null）、"
            "expected_date（YYYY-MM-DD 或 null）、"
            "accept_other_date（true/false/null）、need_family_accompany（true/false/null）、"
            "need_departure_reminder（true/false/null）、need_notify_family（true/false/null）、"
            "family_relation（女儿/儿子/老伴等或 null）、transport（公交/地铁/打车/步行或 null）。"
        )
        raw = chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"用户说：{text}"},
            ],
            temperature=0.1,
            max_tokens=500,
            timeout=8.0,
        )
        return self._extract_json(raw)

    @staticmethod
    def _extract_json(raw: str) -> dict | None:
        if not raw:
            return None
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
            cleaned = re.sub(r"\s*```$", "", cleaned)
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            return None
        try:
            data = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def _merge_llm(
        self,
        result: NLUResult,
        data: dict,
        base_date: date,
        current: dict[str, Any],
    ) -> None:
        changed = False
        if result.intent == "other" and data.get("intent") in {"book_followup", "modify", "cancel"}:
            result.intent = data["intent"]
            changed = True

        if "hospital" not in result.updates and "hospital" not in result.ambiguous:
            value = data.get("hospital")
            if isinstance(value, str) and value.strip():
                matches = self.store.find_hospitals(value)
                if len(matches) == 1:
                    result.updates["hospital"] = matches[0]["id"]
                    result.errors.pop("hospital", None)
                    changed = True

        if "department" not in result.updates and "department" not in result.ambiguous:
            value = data.get("department")
            if isinstance(value, str) and value.strip():
                hospital_id = result.updates.get("hospital") or current.get("hospital")
                matches = self.store.find_departments(value, hospital_id=hospital_id)
                if len(matches) == 1:
                    result.updates["department"] = matches[0]["id"]
                    if hospital_id is None:
                        result.updates["hospital"] = matches[0]["hospital_id"]
                    result.errors.pop("department", None)
                    changed = True

        if "expected_date" not in result.updates and "expected_date" not in result.errors:
            value = data.get("expected_date")
            if isinstance(value, str):
                try:
                    parsed = date.fromisoformat(value[:10])
                except ValueError:
                    parsed = None
                if parsed and parsed >= base_date:
                    result.updates["expected_date"] = parsed
                    changed = True

        for field_name in BOOL_FIELDS:
            if field_name not in result.updates and isinstance(data.get(field_name), bool):
                result.updates[field_name] = data[field_name]
                changed = True

        if result.family_relation is None and isinstance(data.get("family_relation"), str):
            result.family_relation = data["family_relation"]
            changed = True

        transport = data.get("transport")
        if result.transport is None and transport in {"公交", "地铁", "打车", "步行"}:
            result.transport = transport
            changed = True

        if changed:
            result.source = "rules+llm"
            result.llm_used = True
