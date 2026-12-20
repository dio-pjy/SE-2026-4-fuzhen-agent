from datetime import date, time

from src.parsing import (
    parse_choice,
    parse_date,
    parse_time,
    parse_yes_no,
)

BASE = date(2026, 12, 19)  # 周六


def test_parse_relative_and_explicit_dates() -> None:
    assert parse_date("下周三", BASE) == date(2026, 12, 23)
    assert parse_date("下周二上午", BASE) == date(2026, 12, 22)
    assert parse_date("12月22日", BASE) == date(2026, 12, 22)
    assert parse_date("2026-12-25", BASE) == date(2026, 12, 25)
    assert parse_date("明天", BASE) == date(2026, 12, 20)
    assert parse_date("上周三", BASE) == date(2026, 12, 9)
    assert parse_date("天气不错", BASE) is None
    assert parse_date("医生让我再去看看", BASE) is None


def test_parse_times() -> None:
    assert parse_time("8点半") == time(8, 30)
    assert parse_time("下午2点") == time(14, 0)
    assert parse_time("12月22日上午8点30分") == time(8, 30)
    assert parse_time("08:45") == time(8, 45)
    assert parse_time("晚上7点半") == time(19, 30)


def test_parse_choice() -> None:
    assert parse_choice("1", 4) == 0
    assert parse_choice("第二个", 4) == 1
    assert parse_choice("选 3", 4) == 2
    assert parse_choice("第4个", 4) == 3
    assert parse_choice("5", 4) is None
    assert parse_choice("8点半", 4) is None


def test_parse_yes_no() -> None:
    assert parse_yes_no("可以", "accept_other_date") is True
    assert parse_yes_no("只能这一天", "accept_other_date") is False
    assert parse_yes_no("都行", "accept_other_date") is True
    assert parse_yes_no("不确定", "accept_other_date") is None
    assert parse_yes_no("需要，女儿陪我", "need_family_accompany") is True
    assert parse_yes_no("不需要", "need_family_accompany") is False
    assert parse_yes_no("出发前提醒我", "need_departure_reminder") is True
    assert parse_yes_no("不行", "need_notify_family") is False
    assert parse_yes_no("都行", "need_notify_family") is None


def test_llm_result_only_fills_missing_fields(monkeypatch) -> None:
    from src.data_store import DataStore
    from src.nlu import NLU

    store = DataStore()
    nlu = NLU(store, use_llm=True)

    def fake_llm(self, text, base_date, awaiting_field, current):
        return {
            "hospital": "示范市中医院",
            "department": "老年病科",
            "expected_date": "2026-12-24",
            "need_notify_family": False,
        }

    monkeypatch.setattr(NLU, "_parse_llm", fake_llm)
    result = nlu.parse("下周三去那个地方", base_date=BASE, awaiting_field=None, fields={})
    assert result.source == "rules+llm"
    # 规则已解析出日期，LLM 返回的不同日期不得覆盖规则结果
    assert result.updates["expected_date"] == date(2026, 12, 23)
    assert result.updates["hospital"] == "H002"
    assert result.updates["department"] == "D004"
    assert result.updates["need_notify_family"] is False
