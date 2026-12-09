"""Test các nâng cấp đa tác tử: chấm song song (E), điều phối theo độ chắc chắn + Reviewer (C + B),
Explainer (F) và Rubric Agent (A). KHÔNG gọi API: mọi LLM đều là bản giả."""
import json
import re
import threading
import time
from types import SimpleNamespace

import pytest

from src import config, scoring
from src.agents import rubric_agent as ra
from src.agents.assessor import AssessorOutput, LevelCheck, Quote
from src.agents.explainer import explain, global_importance, reference_scores
from src.agents.reviewer import review_case, review_targets
from src.retriever import Evidence
from src.rubric import Rubric, load_rubric

DA = load_rubric("DA")
LINE = "Viết truy vấn SQL tổng hợp doanh thu cho 3 chi nhánh."
CTX = f"Kinh nghiệm: Thực tập sinh dữ liệu tại Công ty A (2025)\n{LINE}"
MIDPOINT = ({c.id: 1.5 for c in DA.criteria}, "mức giữa thang")


class LevelRunner:
    """Assessor giả: mỗi tiêu chí trả về mức cho trước (đọc mã tiêu chí trong prompt), có thể chậm."""

    def __init__(self, levels: dict, default=2, confidence=None, delay=0.0):
        self.levels, self.default, self.confidence, self.delay = levels, default, confidence or {}, delay
        self.calls, self.lock, self.active, self.max_active = [], threading.Lock(), 0, 0

    def invoke(self, messages):
        cid = re.search(r"Tiêu chí (\w+):", messages[1][1]).group(1)
        with self.lock:
            self.calls.append(cid)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(self.delay)
        with self.lock:
            self.active -= 1
        lv = self.levels.get(cid, self.default)
        levels = [LevelCheck(level=n, met=n <= lv, quotes=[Quote(source=1, text=LINE)] if n <= lv else [],
                             missing=None if n <= lv else f"thiếu điều kiện mức {n}") for n in (1, 2, 3)]
        out = AssessorOutput(levels=levels, reasoning="lý do", confidence=self.confidence.get(cid, "high"))
        return {"parsed": out, "raw": SimpleNamespace(usage_metadata={"input_tokens": 400, "output_tokens": 50}),
                "parsing_error": None}


def evidences(rubric=DA):
    out = []
    for c in rubric.criteria:
        ev = Evidence("cv_t", c.id, "q")
        ev.contexts = [{"parent": "cv_t:experience#0", "text": CTX, "matched_lines": [LINE]}]
        out.append(ev)
    return out


def score(levels=None, default=2, **kw):
    evs = evidences()
    return scoring.score_evidences("cv_t", DA, evs, runner=LevelRunner(levels or {}, default, **kw)), evs


# ---------------- E: chấm song song ----------------
def test_parallel_keeps_order_and_result_and_is_faster():
    evs = evidences()
    slow = LevelRunner({"DA1": 3}, delay=0.15)
    par = scoring.score_evidences("cv_t", DA, evs, runner=slow, parallel=8)
    seq = scoring.score_evidences("cv_t", DA, evs, runner=LevelRunner({"DA1": 3}), parallel=1)
    assert [r["criterion_id"] for r in par["criteria"]] == [c.id for c in DA.criteria]
    assert [r["score"] for r in par["criteria"]] == [r["score"] for r in seq["criteria"]]
    assert slow.max_active > 1 and par["seconds"] < par["sequential_seconds"] / 2
    assert par["usage"]["assessor_calls"] == 9


# ---------------- Chấm lặp lấy đa số ----------------
def _out(level, reasoning="r"):
    levels = [LevelCheck(level=n, met=n <= level, quotes=[Quote(source=1, text=LINE)] if n <= level else [],
                         missing=None if n <= level else f"thiếu mức {n}") for n in (1, 2, 3)]
    return AssessorOutput(levels=levels, reasoning=reasoning, confidence="high")


def test_majority_vote_and_confidence_from_agreement():
    from src.agents.assessor import derive_score, majority

    levels, _, conf, votes = majority([_out(3), _out(3), _out(1)])
    assert derive_score(levels) == 3 and conf == "medium" and votes == [3, 3, 1]
    levels, _, conf, _ = majority([_out(3), _out(2), _out(1)])
    assert derive_score(levels) == 2 and conf == "low"  # không có đa số về điểm -> điều phối gọi Reviewer
    assert majority([_out(2)] * 3)[2] == "high"


def test_assessor_samples_call_llm_n_times():
    from src.agents.assessor import assess

    runner = LevelRunner({}, 2)
    a = assess(DA.get("DA1"), evidences()[0], DA.title, runner=runner, samples=3)
    assert a.score == 2 and a.usage["calls"] == 3 and a.votes == [2, 2, 2] and a.confidence == "high"


def test_chat_model_settings_per_model_family(monkeypatch):
    from src.llm import chat_model

    assert chat_model("gpt-4o-mini").temperature == 0
    m = chat_model("gpt-5.4-mini")
    assert m.temperature is None and m.reasoning_effort == config.REASONING_EFFORT
    monkeypatch.setattr(config, "GOOGLE_API_KEY", "g")
    assert "generativelanguage" in str(chat_model("gemini-3.5-flash").openai_api_base)


# ---------------- C: điều phối theo độ chắc chắn ----------------
def test_clear_case_needs_no_reviewer():
    res, _ = score(default=3)
    assert res["decision"] == "pass" and review_targets(DA, res) == []


def test_borderline_case_reviews_criteria_that_can_flip_decision():
    res, _ = score(default=2)  # 66,67 điểm: sát ngưỡng 70
    targets = review_targets(DA, res)
    assert [t["criterion_id"] for t in targets] == ["DA1", "DA2", "DA3", "DA4"]  # bắt buộc trước, trọng số lớn
    assert all("decision_sensitive" in t["reasons"] for t in targets)


def test_low_confidence_is_reviewed_even_when_decision_is_clear():
    res, _ = score(default=3, confidence={"DA9": "low"})
    assert review_targets(DA, res) == [{"criterion_id": "DA9", "reasons": ["low_confidence"]}]


# ---------------- B: Reviewer Agent ----------------
def test_reviewer_agrees_keeps_decision():
    res, evs = score(default=2)
    out = review_case(DA, res, evs, runner=LevelRunner({}, 2), model="gpt-4o")
    assert out["decision"] == "review" and out["review"]["agreed"] == 4 and out["flagged_criteria"] == []
    assert out["usage"]["review_calls"] == 4 and out["criteria"][0]["review"]["agree"]


def test_one_level_disagreement_goes_to_hr_only_if_it_changes_decision():
    res, evs = score(default=2)
    out = review_case(DA, res, evs, runner=LevelRunner({"DA1": 3}, 2), model="gpt-4o")
    da1 = out["criteria"][0]
    assert da1["score"] == 2 and da1["review"]["reviewer_score"] == 3  # không tự thay điểm Assessor
    assert da1["flags"] == ["reviewer_changes_decision"] and out["decision"] == "needs_review"


def test_two_level_disagreement_always_goes_to_hr():
    res, evs = score(default=3)
    out = review_case(DA, res, evs, targets=[{"criterion_id": "DA8", "reasons": ["low_confidence"]}],
                      runner=LevelRunner({"DA8": 1}, 3), model="gpt-4o")
    da8 = next(r for r in out["criteria"] if r["criterion_id"] == "DA8")
    assert da8["flags"] == ["reviewer_disagrees"] and out["decision"] == "needs_review"



class FailingRunner(LevelRunner):
    """Reviewer giả lỗi ở một tiêu chí (như gpt-4o sinh lặp tới trần 16.384 token khi chạy thật 13/11/2026)."""

    def __init__(self, fail_on, *a, **kw):
        super().__init__(*a, **kw)
        self.fail_on = fail_on

    def invoke(self, messages):
        if re.search(r"Tiêu chí (\w+):", messages[1][1]).group(1) == self.fail_on:
            raise RuntimeError("length limit was reached")
        return super().invoke(messages)


def test_reviewer_error_keeps_assessor_score_and_flags_for_hr():
    from src.emails import hr_review_html
    from src.lark import screening_payload

    res, evs = score(default=2)
    out = review_case(DA, res, evs, runner=FailingRunner("DA2", {}, 2), model="gpt-4o")
    da2 = next(r for r in out["criteria"] if r["criterion_id"] == "DA2")
    assert da2["score"] == 2 and da2["review"]["error"] == "RuntimeError" and da2["flags"] == ["reviewer_failed"]
    assert out["decision"] == "needs_review" and out["review"]["reviewed"] == 3   # 3 tiêu chí còn lại vẫn chấm lại
    assert "Reviewer lỗi khi chấm lại DA2" in hr_review_html(out, DA.title, "cv_t")
    rows = screening_payload({"cv_id": "cv_t", "job_id": "DA", "status": "waiting_hr_decision", "result": out})["criteria"]
    assert "Điểm Reviewer" not in next(r for r in rows if r["Tiêu chí"].startswith("DA2"))


def test_llm_output_is_capped():
    from src.llm import chat_model

    assert chat_model("gpt-4o").max_tokens == config.MAX_OUTPUT_TOKENS
    assert chat_model("gpt-5.4-mini").max_tokens == config.MAX_OUTPUT_TOKENS * 4

# ---------------- F: Explainer Agent ----------------
def test_shap_values_add_up_to_total():
    res, _ = score({"DA1": 3, "DA8": 0})
    exp = explain(DA, res, MIDPOINT)
    assert exp["check"] == 0 and exp["base_value"] == 50.0
    da1 = next(c for c in exp["contributions"] if c["criterion_id"] == "DA1")
    assert da1["shap"] == 10.0 and da1["evidence"] == LINE  # 20/3 x (3 - 1,5)
    assert exp["contributions"][0]["criterion_id"] == "DA1"  # |SHAP| lớn nhất đứng đầu


def test_counterfactual_finds_smallest_change_to_pass():
    res, _ = score(default=2)
    cf = explain(DA, res, MIDPOINT)["counterfactual_to_pass"][0]
    assert cf["levels"] == 1 and cf["changes"] == [{"criterion_id": "DA1", "name": DA.get("DA1").name,
                                                    "from": 2, "to": 3}]
    assert cf["new_decision"] == "pass"


def test_robustness_of_pass_and_text():
    res, _ = score(default=3)
    exp = explain(DA, res, MIDPOINT)
    down = exp["counterfactual_to_fail"][0]
    assert down["levels"] == 3 and down["new_decision"] == "reject_flag"  # phải sai 3 mức mới rớt
    assert "Độ vững" in exp["text"] and "Kéo điểm lên" in exp["text"]


def test_reference_uses_mean_of_scored_cases_when_enough():
    results = [score(default=d)[0] for d in (1, 2, 3, 2, 2)]
    ref, source = reference_scores(DA, results)
    assert ref["DA1"] == 2.0 and "5 hồ sơ" in source
    imp = global_importance(DA, results)
    assert imp[0]["criterion_id"] == "DA1" and imp[0]["mean_abs_shap"] > imp[-1]["mean_abs_shap"]


# ---------------- A: Rubric Agent ----------------
JD, META = ra._read_jd(str(config.JD_DIR / "DA.md"))


def crit(name, evidence, type_="required", weight=20, l3="Thiết kế và tối ưu, nêu rõ quy mô dữ liệu"):
    return ra.CriterionDraft(name=name, type=type_, weight=weight, jd_evidence=evidence, query=f"Ứng viên đã làm {name}?",
                             keywords=[name.split()[0]], synonyms=[], level_1=f"Liệt kê {name}",
                             level_2=f"Dùng {name} trong đồ án", level_3=l3)


GOOD = ra.RubricDraft(criteria=[crit("SQL", "Thành thạo MySQL", weight=30), crit("BigQuery", "hiểu về BigQuery"),
                                crit("API", "Có khả năng làm việc với API", weight=25),
                                crit("Tư duy", "Tư duy logic", "preferred", 15),
                                crit("Giao tiếp", "Trình bày báo cáo rõ ràng", "preferred", 15)])


def test_normalize_weights():
    assert ra.normalize_weights([20, 15, 15, 10, 10, 10, 10, 5, 5]) == [20, 15, 15, 10, 10, 10, 10, 5, 5]
    w = ra.normalize_weights([30, 30, 30])
    assert sum(w) == 100 and all(x % 5 == 0 for x in w)


def test_check_draft_catches_ungrounded_and_unfair_criteria():
    assert ra.check_draft(GOOD, JD) == []
    bad = ra.RubricDraft(criteria=GOOD.criteria[:4] + [
        crit("Độ tuổi phù hợp", "dưới 25 tuổi", "preferred", 15, l3="Dùng Độ tuổi phù hợp trong đồ án")])
    issues = ra.check_draft(bad, JD)
    assert any("không có nguyên văn trong JD" in i for i in issues)
    assert any("không được dùng để chấm" in i for i in issues)
    assert any("ba mức phải có mô tả khác nhau" in i for i in issues)


class DraftRunner:
    def __init__(self, outputs):
        self.outputs, self.calls = list(outputs), []

    def invoke(self, messages):
        self.calls.append(messages)
        return {"parsed": self.outputs.pop(0), "raw": SimpleNamespace(usage_metadata={"input_tokens": 900,
                                                                                         "output_tokens": 700}),
                "parsing_error": None}


def test_rubric_agent_retries_then_produces_valid_rubric(tmp_path, monkeypatch):
    first = ra.RubricDraft(criteria=GOOD.criteria[:4])  # thiếu... vẫn đủ 4 < 5 tiêu chí -> lỗi
    runner = DraftRunner([first, GOOD])
    rubric, usage = ra.draft_rubric(JD, "DA_AUTO", "Data Analyst", runner=runner, model="gpt-4o")
    assert usage["calls"] == 2 and "Có 4 tiêu chí" in runner.calls[1][-1][1]
    assert rubric["agent_issues"] == [] and rubric["status"] == "draft_waiting_hr"
    Rubric.model_validate({k: v for k, v in rubric.items() if k != "agent_issues"})  # đúng schema, tổng 100

    monkeypatch.setattr(config, "RUBRIC_DIR", tmp_path)
    draft = tmp_path / "draft.json"
    draft.write_text(json.dumps(rubric, ensure_ascii=False), encoding="utf-8")
    target = ra.approve(draft, JD)
    assert target.name == "DA_AUTO.json" and "HR đã duyệt" in json.loads(target.read_text(encoding="utf-8"))["status"]
    with pytest.raises(FileExistsError):
        ra.approve(draft, JD)
