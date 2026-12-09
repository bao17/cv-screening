"""Test Assessor, Validator, quy tắc ngành học và luồng chấm điểm bằng LLM giả: KHÔNG gọi API."""
from types import SimpleNamespace

import pytest

from src import scoring
from src.agents.assessor import AssessorOutput, LevelCheck, Quote, assess, build_prompt
from src.agents.education_rule import assess_education, match_major
from src.agents.validator import validate
from src.retriever import Evidence
from src.rubric import load_rubric

CTX = ("Kinh nghiệm: Chuyên viên dữ liệu tại Công ty A (07/2024 – nay)\n"
       "• Gọi REST API của Haravan bằng Python (thư viện requests), xử lý phân trang.\n"
       "Chưa có kinh nghiệm làm việc với GraphQL, đang tự học.")
API_LINE = "Gọi REST API của Haravan bằng Python (thư viện requests), xử lý phân trang."
NEG_LINE = "Chưa có kinh nghiệm làm việc với GraphQL, đang tự học."


class FakeRunner:
    """Giả lập ChatOpenAI.with_structured_output(include_raw=True); ghi lại các lần được gọi."""

    def __init__(self, outputs):
        self.outputs, self.calls = list(outputs), []

    def invoke(self, messages):
        self.calls.append(messages)
        raw = SimpleNamespace(usage_metadata={"input_tokens": 500, "output_tokens": 60})
        return {"parsed": self.outputs.pop(0), "raw": raw, "parsing_error": None}


def evidence(cid, no_evidence=False, contexts=None):
    ev = Evidence("cv_test", cid, "q", no_evidence=no_evidence)
    if not no_evidence:
        ev.contexts = contexts or [{"parent": "cv_test:experience#0", "text": CTX, "matched_lines": []}]
    return ev


def out(met: dict[int, list[str]]):
    """met = {mức: [câu trích]} cho các mức được đánh dấu đạt; các mức khác là không đạt."""
    levels = [LevelCheck(level=n, met=n in met, quotes=[Quote(source=1, text=t) for t in met.get(n, [])],
                         missing=None if n in met else "thiếu") for n in (1, 2, 3)]
    return AssessorOutput(levels=levels, reasoning="lý do", confidence="high")


DA3 = load_rubric("DA").get("DA3")
BA7 = load_rubric("BA").get("BA7")


def run(c, outputs, ev=None):
    a = assess(c, ev or evidence(c.id), "Data Analyst", runner=FakeRunner(outputs))
    return a, validate(a, ev or evidence(c.id))


# ---------------- Assessor ----------------
def test_no_evidence_skips_llm():
    runner = FakeRunner([])  # gọi tới là lỗi pop từ danh sách rỗng
    a = assess(DA3, evidence("DA3", no_evidence=True), "Data Analyst", runner=runner)
    assert a.score == 0 and a.skipped_llm and a.method == "no_evidence" and runner.calls == []


def test_score_is_highest_met_level_computed_by_code():
    a, v = run(DA3, [out({1: [API_LINE], 2: [API_LINE]})])
    assert a.score == 2 and v.ok and v.supported_score == 2


def test_missing_levels_from_llm_are_filled_as_not_met():
    partial = AssessorOutput(levels=[LevelCheck(level=2, met=True, quotes=[Quote(source=1, text=API_LINE)])],
                             reasoning="r", confidence="low")
    a, _ = run(DA3, [partial])
    assert [lv["level"] for lv in a.levels] == [1, 2, 3] and a.score == 2
    assert a.levels[2]["met"] is False and a.levels[2]["missing"]


def test_prompt_has_levels_contexts_and_feedback():
    p = build_prompt(DA3, evidence("DA3"), "Data Analyst")
    assert "Mức 0" in p and "Mức 3" in p and "[1] Kinh nghiệm" in p and "bắt buộc" in p
    # Rubric và ngữ cảnh CV được tách rõ, rubric đứng trước và bị cấm trích
    assert p.index("không được trích phần này") < p.index("chỉ được trích từ phần này") < p.index("[1] Kinh nghiệm")
    runner = FakeRunner([out({1: [API_LINE]})])
    assess(DA3, evidence("DA3"), "Data Analyst", runner=runner, feedback=["câu trích sai"])
    assert "câu trích sai" in runner.calls[0][-1][1]


# ---------------- Validator ----------------
def test_verbatim_quote_accepted_despite_whitespace():
    _, v = run(DA3, [out({2: ["Gọi REST API của Haravan bằng Python (thư viện requests),   xử lý phân trang."]})])
    assert v.ok and v.supported_score == 2


def test_partial_sentence_with_changed_punctuation_accepted():
    # Gặp khi chạy thật 18/10/2026: LLM trích nửa câu và đổi dấu phẩy thành dấu chấm
    _, v = run(DA3, [out({2: ["Gọi REST API của Haravan bằng Python (thư viện requests)."]})])
    assert v.ok


def test_one_changed_word_still_rejected():
    _, v = run(DA3, [out({2: ["Gọi REST API của Shopee bằng Python (thư viện requests)"]})])
    assert not v.ok and v.supported_score == 0


def test_fabricated_level_3_quote_caps_score_at_supported_level():
    a, v = run(DA3, [out({2: [API_LINE], 3: ["Tích hợp 20 API thanh toán cho ngân hàng"]})])
    assert a.score == 3 and not v.ok and v.supported_score == 2


def test_met_level_without_quotes_rejected():
    _, v = run(DA3, [out({2: []})])
    assert not v.ok and v.supported_score == 0


def test_bad_lower_level_quote_is_only_warning_when_higher_level_supported():
    # Gặp khi chạy thật 18/10/2026: LLM trích mô tả rubric ("giao tiếp tốt") làm bằng chứng mức 1
    _, v = run(DA3, [out({1: ["giao tiếp tốt"], 2: [API_LINE], 3: [API_LINE]})])
    assert v.ok and v.supported_score == 3 and v.issues == []
    assert len(v.warnings) == 2 and v.invalid_quotes == [{"source": 1, "text": "giao tiếp tốt"}]


def test_bad_higher_level_is_still_an_issue():
    _, v = run(DA3, [out({1: [API_LINE], 2: [API_LINE], 3: ["giao tiếp tốt"]})])
    assert not v.ok and v.supported_score == 2 and len(v.issues) == 2 and v.warnings == []


def test_negation_supports_level_1_only():
    _, low = run(DA3, [out({1: [NEG_LINE]})])
    _, high = run(DA3, [out({1: [NEG_LINE], 2: [NEG_LINE]})])
    assert low.ok and low.supported_score == 1
    assert not high.ok and high.supported_score == 1


# ---------------- Quy tắc ngành học (BA7) ----------------
LEVELS = BA7.rules["major_levels"]


@pytest.mark.parametrize("text,level", [
    ("Học vấn: Cử nhân Hệ thống thông tin quản lý (2020 – 2024)", 2),  # lỗi LLM từng chấm 3
    ("Học vấn: Kỹ sư Công nghệ thông tin (2019 – 2023)", 3),
    ("Học vấn: Hệ thống thông tin (2020 – 2024)", 3),
    ("Học vấn: Thương mại điện tử (2022 – 2026), sinh viên năm 4", 2),
    ("Học vấn: Khoa học dữ liệu và phân tích kinh doanh", 2),
    ("Học vấn: Cử nhân Quản trị kinh doanh (2019 – 2023)", 0),
])
def test_major_lookup_longest_match_wins(text, level):
    assert match_major(text, LEVELS)[0] == level


def edu_evidence(*items):
    return evidence("BA7", contexts=[{"parent": f"cv:{k}#0", "text": t, "matched_lines": []} for k, t in items])


def test_education_rule_uses_certificate_for_level_1_and_never_calls_llm():
    ev = edu_evidence(("education", "Học vấn: Cử nhân Quản trị kinh doanh"),
                      ("certification", "Chứng chỉ: Google Data Analytics (Coursera, 2024)"))
    a = assess(BA7, ev, "BA", runner=FakeRunner([]))
    assert a.score == 1 and a.method == "rule" and a.usage["calls"] == 0


def test_education_rule_takes_highest_of_several_degrees():
    ev = edu_evidence(("education", "Học vấn: Cử nhân Quản trị kinh doanh"),
                      ("education", "Học vấn: Thạc sĩ Khoa học máy tính"))
    assert assess_education(BA7, ev).score == 3


# ---------------- Luồng chấm điểm ----------------
@pytest.fixture
def only_da3_has_evidence(monkeypatch):
    rubric = load_rubric("DA")
    evs = [evidence(c.id, no_evidence=(c.id != "DA3")) for c in rubric.criteria]
    monkeypatch.setattr(scoring, "retrieve_all", lambda *a, **k: (evs, 0))


def test_retry_after_fabricated_quote_then_pass(only_da3_has_evidence):
    runner = FakeRunner([out({3: ["câu bịa không có trong CV"]}), out({1: [API_LINE], 2: [API_LINE]})])
    res = scoring.score_cv("cv_test", "DA", runner=runner)
    da3 = next(r for r in res["criteria"] if r["criterion_id"] == "DA3")
    assert len(da3["attempts"]) == 2 and da3["score"] == 2 and da3["flags"] == []
    assert res["usage"]["assessor_calls"] == 2 and res["usage"]["input_tokens"] == 1000
    assert res["total"] == 10.0  # 2/3 x 15%
    assert res["decision"] == "reject_flag" and {"DA1", "DA2"} <= set(res["required_zero"])


def test_no_retry_when_only_lower_level_quote_is_bad(only_da3_has_evidence):
    runner = FakeRunner([out({1: ["giao tiếp tốt"], 3: [API_LINE]})])  # chỉ một kết quả: chấm lại sẽ lỗi
    res = scoring.score_cv("cv_test", "DA", runner=runner)
    da3 = next(r for r in res["criteria"] if r["criterion_id"] == "DA3")
    assert da3["score"] == 3 and da3["flags"] == [] and len(da3["attempts"]) == 1
    assert da3["attempts"][0]["warnings"] and res["usage"]["assessor_calls"] == 1


def test_score_capped_and_flagged_when_retries_exhausted(only_da3_has_evidence):
    runner = FakeRunner([out({2: [API_LINE], 3: ["bịa lần 1"]}), out({2: [API_LINE], 3: ["bịa lần 2"]})])
    res = scoring.score_cv("cv_test", "DA", runner=runner, max_retries=1)
    da3 = next(r for r in res["criteria"] if r["criterion_id"] == "DA3")
    assert da3["claimed_score"] == 3 and da3["score"] == 2  # không vượt quá bằng chứng
    assert da3["flags"] == ["validator_failed"] and res["decision"] == "needs_review"
