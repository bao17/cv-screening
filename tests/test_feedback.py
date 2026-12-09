"""Test Feedback Agent: mẫu cố định, kiểm tra cơ học và quay về mẫu khi LLM viết sai. KHÔNG gọi API."""
from types import SimpleNamespace

import pytest

from src.agents.feedback import EmailDraft, check_email, draft_feedback, outcome_of, template_email

STRENGTHS = [{"criterion": "Làm việc với API", "evidence": "Gọi REST API của Haravan"}]
GAPS = [{"criterion": "SQL và cơ sở dữ liệu quan hệ", "required": True, "expected": "Thành thạo MySQL",
         "assessor_note": "ghi chú có thể sai"}]


def result(decision="pass"):
    lv = [{"level": n, "met": n <= 3, "quotes": [{"source": 1, "text": "Gọi REST API của Haravan"}], "missing": None}
          for n in (1, 2, 3)]
    low = [{"level": n, "met": False, "quotes": [], "missing": "thiếu"} for n in (1, 2, 3)]
    return {"job_id": "DA", "decision": decision, "total": 50.0, "rubric_version": "t", "required_zero": [],
            "flagged_criteria": [],
            "criteria": [{"criterion_id": "DA3", "name": "Làm việc với API", "type": "required", "weight": 15,
                          "score": 3, "assessment": {"levels": lv}},
                         {"criterion_id": "DA1", "name": "SQL và cơ sở dữ liệu quan hệ", "type": "required",
                          "weight": 20, "score": 0, "assessment": {"levels": low}}]}


class FakeRunner:
    def __init__(self, body, subject="Tiêu đề"):
        self.draft, self.seen = EmailDraft(subject=subject, body=body), []

    def invoke(self, messages):
        self.seen.append(messages)
        raw = SimpleNamespace(usage_metadata={"input_tokens": 300, "output_tokens": 100})
        return {"parsed": self.draft, "raw": raw, "parsing_error": None}


def test_decision_mapping():
    assert outcome_of("pass") == "pass" and outcome_of("reject_flag") == "reject"
    assert outcome_of("review") is None and outcome_of("needs_review") is None


@pytest.mark.parametrize("outcome", ["pass", "reject"])
def test_templates_pass_their_own_checks(outcome):
    assert check_email(template_email(outcome, "Data Analyst"), outcome) == []


@pytest.mark.parametrize("outcome", ["pass", "reject"])
def test_candidate_email_has_no_evaluation_details_but_hr_summary_does(outcome):
    # Yêu cầu 09/11/2026: thư gửi ứng viên không nêu tiêu chí, điểm mạnh, lý do đậu/rớt
    fb = draft_feedback(result("pass" if outcome == "pass" else "reject_flag"), "Data Analyst", outcome)
    body = fb["email"]["body"]
    for detail in ("Làm việc với API", "SQL", "Thành thạo MySQL", "Haravan", "chưa thể hiện"):
        assert detail not in body
    assert "Làm việc với API" in fb["hr_summary"] and "SQL và cơ sở dữ liệu quan hệ" in fb["hr_summary"]


@pytest.mark.parametrize("body,expected", [
    ("Chào bạn, bạn đạt 2/3 ở tiêu chí API." + " x" * 120, "điểm số"),
    ("Chào bạn, do tuổi của bạn chưa phù hợp." + " x" * 120, "tuổi"),
    ("Chào bạn, chúc mừng bạn trúng tuyển." + " x" * 120, "mời phỏng vấn"),
])
def test_check_email_catches_rule_breaks(body, expected):
    issues = check_email(EmailDraft(subject="s", body=body), "reject")
    assert any(expected in i for i in issues)


def test_dates_are_not_mistaken_for_scores():
    body = "Chào bạn, kinh nghiệm từ 07/2024 tới nay rất phù hợp. [thời gian phỏng vấn]" + " x" * 120
    assert check_email(EmailDraft(subject="s", body=body), "pass") == []


def test_invitation_with_gaps_falls_back_to_template():
    # Gặp khi chạy thật: thư mời phỏng vấn nêu "CV chưa thể hiện ..."
    bad = "Chào bạn, mời bạn phỏng vấn vào [thời gian phỏng vấn]. Tuy nhiên CV chưa thể hiện rõ SQL." + " x" * 120
    runner = FakeRunner(bad)
    fb = draft_feedback(result("pass"), "Data Analyst", "pass", mode="llm", runner=runner)
    assert fb["mode"] == "template_fallback" and fb["issues"] and fb["rejected_llm_email"]["body"] == bad
    assert "chưa thể hiện" not in fb["email"]["body"]


def test_llm_never_sees_evaluation_details():
    ok = "Chào bạn, mời bạn phỏng vấn vào [thời gian phỏng vấn]." + " x" * 120
    runner = FakeRunner(ok)
    fb = draft_feedback(result("pass"), "Data Analyst", "pass", mode="llm", runner=runner)
    prompt = runner.seen[0][-1][1]
    assert "Thành thạo MySQL" not in prompt and "Làm việc với API" not in prompt and fb["mode"] == "llm"


def test_reject_with_reasons_falls_back_to_neutral_template():
    bad = "Chào bạn, rất tiếc hồ sơ chưa phù hợp vì CV thiếu kỹ năng SQL." + " x" * 120
    fb = draft_feedback(result("reject_flag"), "Data Analyst", "reject", mode="llm", runner=FakeRunner(bad))
    assert fb["mode"] == "template_fallback" and "SQL" not in fb["email"]["body"]
