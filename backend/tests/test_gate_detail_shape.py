"""`gate_detail.failed_checks` 的结构契约。

真实事故：同一个字段有两种形状——视图里（`chapters.gate_detail`）是
`{check_id, evidence, fix}`，409 `GATE_FAILED` 的 `details` 是完整的 `CheckItem`
（多 `question` / `passed`）。前端按「字符串数组」渲染，结果把整个对象塞进
JSX，报 `Objects are not valid as a React child (found: object with keys
{check_id, question, passed, evidence, fix})`，整页白屏。

所以这里锁住：**落库的那份必须和异常里那份同形**，且字段是给前端直接显示的。
"""

from __future__ import annotations

from types import SimpleNamespace

from app.schemas.execution_v3 import CheckItem
from app.services.chapter_execution import _gate_detail

CHECK_KEYS = {"check_id", "question", "passed", "evidence", "fix"}


def _review(checks: list[CheckItem]) -> SimpleNamespace:
    return SimpleNamespace(
        verdict="REWRITE",
        route="director",
        checks=checks,
        rewrite_brief={"must_add": ["补一句章末钩子"]},
    )


def test_failed_checks_carry_the_same_keys_as_the_409_payload():
    review = _review(
        [
            CheckItem(
                check_id="C1_hook",
                question="开篇 300 字内必须有钩子",
                passed=False,
                evidence="第一段写的是天气",
                fix="把钩子提到前三句",
            ),
            CheckItem(check_id="C2_waypoints", question="路标全兑现", passed=True),
        ]
    )

    detail = _gate_detail(review)

    assert len(detail["failed_checks"]) == 1
    item = detail["failed_checks"][0]
    # 形状必须与 `CheckItem.model_dump()` 一致：前端两处来源共用一套渲染
    assert set(item) == CHECK_KEYS
    assert item["check_id"] == "C1_hook"
    assert item["passed"] is False
    assert item["evidence"] == "第一段写的是天气"
    assert item["fix"] == "把钩子提到前三句"


def test_passed_checks_are_not_listed():
    review = _review([CheckItem(check_id="C3_exit_hook", passed=True)])

    assert _gate_detail(review)["failed_checks"] == []


def test_duck_typed_check_without_question_still_renders():
    """老数据/替身对象可能只有 check_id 与 passed，缺字段不能抛。"""
    review = _review([SimpleNamespace(check_id="C4_mechanism", passed=False)])

    item = _gate_detail(review)["failed_checks"][0]

    assert item["check_id"] == "C4_mechanism"
    assert item["question"] == ""
    assert item["evidence"] == ""
    assert item["fix"] == ""
