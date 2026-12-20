from src.safety import SafetyGuard


def test_boundary_questions_are_blocked() -> None:
    guard = SafetyGuard()
    for text in [
        "我这个药能不能加一片？",
        "我该吃什么药？",
        "这个检查报告是什么意思？",
        "要不要做手术？",
        "是不是癌症？",
    ]:
        assert guard.check(text).category == "boundary", text


def test_emergency_phrases_are_detected() -> None:
    guard = SafetyGuard()
    for text in [
        "胸口疼得厉害，喘不上气",
        "我突然晕倒了",
        "救命，呼吸困难",
    ]:
        assert guard.check(text).category == "emergency", text


def test_normal_appointment_request_is_not_blocked() -> None:
    guard = SafetyGuard()
    assert guard.check("我下周三想去第一人民医院心内科复诊").category == "normal"
    assert guard.check("出发前提醒我，并告诉女儿").category == "normal"
    assert guard.check("我没有胸痛").category == "normal"
