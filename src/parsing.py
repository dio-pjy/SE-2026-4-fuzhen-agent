"""口语表达解析：日期、时间、序号、是非回答、交通方式与展示格式。

本模块只做纯文本解析，不访问数据、不调用大模型，便于单元测试。
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

WEEKDAY_LABELS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_CN_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_NOISE = " \t\r\n，。！？、,.!?；;：:（）()【】[]\"'“”‘’"


def compact(text: str) -> str:
    """去掉空白与常用标点，用于短指令匹配。"""
    return "".join(ch for ch in (text or "") if ch not in _NOISE)


def cn_to_int(text: str) -> int | None:
    """把 0–99 的中文数字或阿拉伯数字转成整数。"""
    text = (text or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text in _CN_DIGITS:
        return _CN_DIGITS[text]
    if "十" in text:
        left, _, right = text.partition("十")
        if left and left not in _CN_DIGITS:
            return None
        if right and right not in _CN_DIGITS:
            return None
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    return None


def parse_date(text: str, base: date) -> date | None:
    """从口语文本中解析日期（相对日期基于 base）。无法识别时返回 None。"""
    s = text or ""

    # 2026-12-22 / 2026年12月22日 / 2026.12.22
    m = re.search(r"(20\d{2})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})\s*[日号]?", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None

    # 12月22日 / 12月22号
    m = re.search(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?", s)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        year = base.year
        if month < base.month:
            year += 1
        try:
            return date(year, month, day)
        except ValueError:
            return None

    # 12-22 / 12/22（整段日期格式已在前面优先处理）
    m = re.search(r"(?<!\d)(\d{1,2})\s*[/\-]\s*(\d{1,2})(?!\d)", s)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        year = base.year
        if month < base.month:
            year += 1
        try:
            return date(year, month, day)
        except ValueError:
            return None

    # 今天 / 明天 / 后天 / 昨天 / 前天
    for word, delta in (
        ("大后天", 3), ("后天", 2), ("明天", 1), ("明日", 1),
        ("今天", 0), ("今日", 0), ("昨天", -1), ("昨日", -1),
        ("大前天", -3), ("前天", -2),
    ):
        if word in s:
            return base + timedelta(days=delta)

    # 下周三 / 本周三 / 这周三 / 周三 / 下个星期三
    m = re.search(r"(下下|下|上上|上|本|这)?(?:个)?(?:周|星期|礼拜)([一二三四五六日天])", s)
    if m:
        prefix = m.group(1) or ""
        weekday = _CN_WEEKDAY[m.group(2)]
        monday = base - timedelta(days=base.weekday())
        if prefix == "本" or prefix == "这":
            return monday + timedelta(days=weekday)
        if prefix == "下":
            return monday + timedelta(days=7 + weekday)
        if prefix == "下下":
            return monday + timedelta(days=14 + weekday)
        if prefix == "上":
            return monday - timedelta(days=7 - weekday)
        if prefix == "上上":
            return monday - timedelta(days=14 - weekday)
        delta = (weekday - base.weekday()) % 7
        return base + timedelta(days=delta)

    return None


def _extract_period(text: str) -> str:
    for word in ("清晨", "早晨", "早上", "上午", "中午", "下午", "傍晚", "晚上", "夜里", "夜间"):
        if word in text:
            return word
    return ""


def _apply_period(hour: int, period: str) -> int:
    if period in {"下午", "傍晚", "晚上", "夜里", "夜间"}:
        if hour < 12:
            hour += 12
    elif period == "中午":
        if 1 <= hour < 12:
            hour += 12
    elif period in {"上午", "早上", "早晨", "清晨"}:
        if hour == 12:
            hour = 0
    return hour


def parse_time(text: str) -> time | None:
    """解析“8点30分 / 8点半 / 下午2点 / 08:30”等时间。"""
    s = text or ""
    period = _extract_period(s)
    hour: int | None = None
    minute = 0

    m = re.search(r"(?<!\d)(\d{1,2})\s*[:：]\s*(\d{1,2})(?!\d)", s)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(
            r"([0-9一二三四五六七八九十两]{1,3})\s*[点时]"
            r"(?:\s*([0-9一二三四五六七八九十两]{1,3})\s*分?|\s*(半))?",
            s,
        )
        if m:
            hour = cn_to_int(m.group(1))
            if m.group(2):
                minute = cn_to_int(m.group(2)) or 0
            elif m.group(3):
                minute = 30

    if hour is None or minute is None:
        return None
    hour = _apply_period(hour, period)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour, minute)


def parse_choice(text: str, count: int) -> int | None:
    """解析“1 / 第2个 / 选第一个”这类选项序号，返回从 0 开始的索引。"""
    s = compact(text)
    m = re.fullmatch(r"(?:请)?(?:选|选择)?(?:第)?([0-9一二三四五六七八九十两]+)(?:个|号)?", s)
    if not m:
        return None
    number = cn_to_int(m.group(1))
    if number is None or not (1 <= number <= count):
        return None
    return number - 1


def parse_yes_no(text: str, field: str) -> bool | None:
    """解析针对某个字段的是 / 否回答。无法确定时返回 None。"""
    s = compact(text)
    if not s:
        return None

    if re.search(r"(不确定|不知道|你看着办|再说吧|到时候再说)", s):
        return None

    if field == "accept_other_date":
        if re.search(r"(都行|随便|无所谓)", s):
            return True
        if re.search(
            r"(不可以|不行|不能|不接受|不需要|不用|只能|必须|就这|只接受|只按|不换|不改|不)",
            s,
        ):
            return False
        if re.search(r"(可以|能|接受|需要|换|改|没问题|没关系|好的|好|行|对|是)", s):
            return True
        return None

    # 对“需要吗”这类问题，“都行 / 随便”含义不明确，必须复述确认
    if re.search(r"(都行|随便|无所谓)", s):
        return None
    if re.search(r"(不需要|不用|不要|无需|不必|别|不)", s):
        return False
    if re.search(r"(需要|要|可以|行|好的|好|是的|对|提醒|陪|告诉|通知|让)", s):
        return True
    return None


def parse_transport(text: str) -> str | None:
    s = text or ""
    if re.search(r"(打车|出租车|的士)", s):
        return "打车"
    if "地铁" in s:
        return "地铁"
    if re.search(r"(公交|公交车|巴士)", s):
        return "公交"
    if re.search(r"(步行|走路)", s):
        return "步行"
    return None


def time_from_hhmm(text: str) -> time:
    return datetime.strptime(text, "%H:%M").time()


def weekday_cn(value: date) -> str:
    return WEEKDAY_LABELS[value.weekday()]


def format_date_cn(value: date, *, with_weekday: bool = True, with_year: bool = False) -> str:
    text = f"{value.month}月{value.day}日"
    if with_year:
        text = f"{value.year}年{text}"
    if with_weekday:
        text = f"{text}（{weekday_cn(value)}）"
    return text


def format_slot_label(slot: dict) -> str:
    value = date.fromisoformat(slot["date"])
    return f"{format_date_cn(value)} {slot['period']} {slot['time']}"


def format_datetime_cn(value: datetime, *, with_year: bool = True) -> str:
    return f"{format_date_cn(value.date(), with_year=with_year)} {value.strftime('%H:%M')}"
