"""Test cả đồ thị LangGraph với các thành phần giả: KHÔNG gọi API, kho vector đặt trong thư mục tạm."""
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest

from src import graph
from src.agents.assessor import AssessorOutput, LevelCheck, Quote
from src.parser import CVProfile
from src.retriever import Evidence
from src.rubric import load_rubric

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"
WORK = "Kinh nghiệm: Thực tập sinh tại Công ty D (2025)\nPhỏng vấn 8 trưởng bộ phận, viết 25 user story."
QUOTE = "Phỏng vấn 8 trưởng bộ phận, viết 25 user story."
BA = load_rubric("BA")
PROFILE = CVProfile.model_validate({
    "experiences": [{"title": "Thực tập sinh", "organization": "Công ty D", "start": "2025",
                     "description": "Phỏng vấn 8 trưởng bộ phận, viết 25 user story."}],
    "education": [{"major": "Công nghệ thông tin", "degree": "Cử nhân"}], "skills": ["Excel"]})


class FakeRunner:
    def __init__(self, level):
        self.level, self.calls = level, 0

    def invoke(self, messages):
        self.calls += 1
        levels = [LevelCheck(level=n, met=n <= self.level, quotes=[Quote(source=1, text=QUOTE)] if n <= self.level else [])
                  for n in (1, 2, 3)]
        raw = SimpleNamespace(usage_metadata={"input_tokens": 400, "output_tokens": 50})
        return {"parsed": AssessorOutput(levels=levels, reasoning="r", confidence="high"), "raw": raw,
                "parsing_error": None}


class Calls:
    def __init__(self):
        self.parse = self.embed = self.vision = 0

    def transcribe(self, path):  # LLM thị giác giả: ảnh gần như trắng, chép ra rất ít chữ
        self.vision += 1
        return "CV", {"calls": 1, "pages": 1, "input_tokens": 3000, "output_tokens": 5}

    def extract_profile(self, text):
        self.parse += 1
        return PROFILE, {"calls": 1, "input_tokens": 1000, "output_tokens": 200}

    def embed_texts(self, texts):
        self.embed += 1
        return [[float(len(t) % 7), 1.0, float(i)] for i, t in enumerate(texts)], 123


def fake_retrieve(major):
    def fn(cv_id, job_id):
        evs = []
        for c in BA.criteria:
            ev = Evidence(cv_id, c.id, "q")
            ev.contexts = ([{"parent": f"{cv_id}:education#0", "text": f"Học vấn: Cử nhân {major}", "matched_lines": []}]
                           if c.source == "education" else
                           [{"parent": f"{cv_id}:experience#0", "text": WORK, "matched_lines": []}])
            evs.append(ev)
        return evs, 0
    return fn


@pytest.fixture
def deps(tmp_path, monkeypatch):
    monkeypatch.setattr(graph, "RUNS_DIR", tmp_path / "runs")
    calls = Calls()

    def make(level, major="Công nghệ thông tin", **kw):
        return calls, graph.Deps(extract_profile=calls.extract_profile, embed=calls.embed_texts,
                                 transcribe=calls.transcribe,
                                 retrieve=fake_retrieve(major), assessor_runner=FakeRunner(level),
                                 reviewer_runner=FakeRunner(level),
                                 parsed_dir=tmp_path / "parsed", chroma_path=tmp_path / "chroma", **kw)
    return make


def test_pass_route_drafts_invitation_email(deps):
    calls, d = deps(level=3)
    final = graph.run(SAMPLES / "cv_002_ba.pdf", "BA", d, cv_id="cv_test")
    # hồ sơ chắc chắn: không gọi Reviewer
    assert [s["node"] for s in final["steps"]] == ["parse", "index", "retrieve", "assess", "explain", "feedback"]
    assert final["result"]["decision"] == "pass" and final["result"]["total"] == 100.0
    assert final["result"]["explanation"]["check"] == 0 and "Giải thích" in final["feedback"]["hr_summary"]
    assert final["status"] == "draft_waiting_hr" and "[thời gian phỏng vấn]" in final["feedback"]["email"]["body"]
    assert final["feedback"]["issues"] == [] and calls.parse == 1 and calls.embed == 1
    assert Path(final["saved_to"]).exists()


def test_borderline_goes_to_hr_without_email(deps):
    _, d = deps(level=2, major="Thương mại điện tử")
    final = graph.run(SAMPLES / "cv_002_ba.pdf", "BA", d, cv_id="cv_test")
    assert final["result"]["decision"] == "review" and final["status"] == "waiting_hr_decision"
    assert final["steps"][-1]["node"] == "hr_review" and final["feedback"]["email"] is None
    # sát ngưỡng: điều phối gọi Reviewer cho các tiêu chí đủ sức đổi kết quả
    review = next(s for s in final["steps"] if s["node"] == "review")
    assert review["reviewed"] and review["agreed"] == len(review["reviewed"])


def test_review_can_be_turned_off(deps):
    _, d = deps(level=2, major="Thương mại điện tử", review_mode="off")
    final = graph.run(SAMPLES / "cv_002_ba.pdf", "BA", d, cv_id="cv_test")
    assert "review" not in [s["node"] for s in final["steps"]]


def test_reject_route_drafts_rejection_email(deps):
    _, d = deps(level=0)
    final = graph.run(SAMPLES / "cv_002_ba.pdf", "BA", d, cv_id="cv_test")
    assert final["result"]["decision"] == "reject_flag" and final["feedback"]["outcome"] == "reject"
    assert "rất tiếc" in final["feedback"]["email"]["body"] and "vị trí cần" not in final["feedback"]["email"]["body"]


def test_second_run_reuses_parse_and_index(deps):
    calls, d = deps(level=3)
    graph.run(SAMPLES / "cv_002_ba.pdf", "BA", d, cv_id="cv_test")
    final = graph.run(SAMPLES / "cv_002_ba.pdf", "BA", d, cv_id="cv_test")
    assert calls.parse == 1 and calls.embed == 1  # lần 2 không gọi lại
    assert final["steps"][0]["reused"] and final["steps"][1]["reused"]


def test_image_pdf_goes_to_manual_review_without_llm(deps, tmp_path):
    pdf = tmp_path / "scan.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 50), "CV")  # gần như không có chữ, giống PDF dạng ảnh
    doc.save(pdf)
    calls, d = deps(level=3)
    final = graph.run(pdf, "BA", d)
    assert final["status"] == "manual_review" and calls.parse == 0 and calls.vision == 1
    assert [s["node"] for s in final["steps"]] == ["parse", "manual_review"]
    assert final["steps"][0]["read_method"] == "vision" and final["steps"][0]["llm_calls"] == 1


def test_non_cv_attachment_goes_to_manual_review_without_llm(deps, tmp_path):
    from tests.test_triage import make_invoice_pdf

    calls, d = deps(level=3)
    final = graph.run(make_invoice_pdf(tmp_path / "hoa_don.pdf"), "BA", d)
    assert final["status"] == "manual_review" and calls.parse == 0
    assert "không giống CV" in final["feedback"]["hr_summary"]


def test_graph_diagram_has_all_nodes():
    mermaid = graph.build_graph().get_graph().draw_mermaid()
    for node in ("parse", "index", "retrieve", "assess", "review", "explain", "feedback", "hr_review", "manual_review"):
        assert node in mermaid
