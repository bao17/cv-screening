"""Test các phần đã làm trước (rubric, parser, indexer, retriever): KHÔNG gọi API."""
import json
from pathlib import Path

import pytest

from src.indexer import build_chunks, build_parents, get_collection, store_chunks
from src.parser import CVProfile, extract_text, redact_contacts
from src.retriever import retrieve_all, split_header, synonym_hits
from src.rubric import aggregate, load_rubric

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"


# ---------------- Rubric ----------------
@pytest.mark.parametrize("job", ["DA", "BA"])
def test_rubric_weights_sum_to_100(job):
    r = load_rubric(job)
    assert sum(c.weight for c in r.criteria) == 100


def test_aggregate_example_from_rubric_doc():
    ex = {"DA1": 3, "DA2": 2, "DA3": 2, "DA4": 1, "DA5": 2, "DA6": 1, "DA7": 2, "DA8": 0, "DA9": 1}
    res = aggregate(load_rubric("DA"), ex)
    assert res["total"] == 61.67 and res["decision"] == "review"


def test_required_zero_blocks_pass():
    r = load_rubric("DA")
    scores = {c.id: 3 for c in r.criteria} | {"DA2": 0}
    assert aggregate(r, scores)["decision"] == "reject_flag"


# ---------------- Parser ----------------
@pytest.mark.parametrize("name,layout", [("cv_001_da_strong.docx", "docx"),
                                         ("cv_002_ba.pdf", "pdf"),
                                         ("cv_003_da_2col.pdf", "pdf")])
def test_layout_detection(name, layout):
    assert extract_text(SAMPLES / name).layout == layout


def test_two_column_reads_left_column_first():
    # Docling tự nhận diện bố cục 2 cột và thứ tự đọc (trái -> phải), không còn dò bằng heuristic thủ công
    t = extract_text(SAMPLES / "cv_003_da_2col.pdf").text
    assert t.index("HỌC VẤN") < t.index("KINH NGHIỆM") < t.index("Chưa có kinh nghiệm")


def test_redaction_keeps_numbers():
    s = redact_contacts("a.b@example.com | 0900 000 001 | 07/2024 – nay | 2,3 triệu dòng | 50.000 đơn")
    assert "[EMAIL]" in s and "[SĐT]" in s and "07/2024" in s and "50.000" in s


def test_null_strings_become_none_only_for_optional_fields():
    p = CVProfile.model_validate({"projects": [{"name": "X", "role": "null", "description": "null"}]})
    assert p.projects[0].role is None and p.projects[0].description == "null"


# ---------------- Indexer ----------------
PROFILE = CVProfile.model_validate({
    "experiences": [{"title": "Thực tập sinh", "organization": "Công ty B", "start": "01/2024", "end": "06/2024",
                     "description": "Dòng một về SQL.\nDòng hai về API."}],
    "education": [{"school": "Trường X", "major": "HTTT quản lý", "degree": "Cử nhân"}],
    "skills": ["SQL", "Python"],
})


def test_line_chunks_point_to_parent_entry():
    lines = build_chunks("cv", PROFILE, "line")
    parents = build_parents("cv", PROFILE)
    exp = [c for c in lines if c.kind == "experience"]
    assert len(exp) == 2 and {c.parent for c in exp} == {"cv:experience#0"}
    assert "Dòng một" in parents["cv:experience#0"] and "Dòng hai" in parents["cv:experience#0"]


def test_education_chunk_has_no_school_name():
    edu = [c for c in build_chunks("cv", PROFILE) if c.kind == "education"]
    assert edu and "Trường X" not in edu[0].text and "HTTT quản lý" in edu[0].text


# ---------------- Retriever ----------------
def test_keyword_in_job_title_does_not_count_as_line_evidence():
    ba1 = load_rubric("BA").get("BA1")
    text = "Kinh nghiệm: Thực tập sinh phân tích nghiệp vụ tại Công ty C\n• Vẽ sơ đồ BPMN cho quy trình mua hàng."
    header, body = split_header(text, "experience")
    assert synonym_hits(ba1, header) and not synonym_hits(ba1, body)


def test_keywords_include_core_terms():
    assert "SQL" in load_rubric("DA").get("DA1").terms
    assert "API" in load_rubric("DA").get("DA3").terms


def test_retriever_reads_given_parsed_dir_and_chroma(tmp_path):
    # Graph truyền thư mục parse và kho vector riêng (bộ CV thử nghiệm, test): Retriever phải đọc đúng chỗ đó.
    # cv_t không có trong logs/parsed hay kho mặc định, nên đọc nhầm chỗ thì lỗi thiếu file hoặc mất bằng chứng.
    profile = CVProfile.model_validate({
        "experiences": [{"title": "Thực tập sinh", "organization": "Công ty E",
                         "description": "Viết truy vấn SQL tổng hợp doanh thu.\nThuyết trình kết quả cho nhóm.\n"
                                        "Hỗ trợ kiểm kê kho."}],
        "education": [{"major": "HTTT quản lý", "degree": "Cử nhân"}], "skills": ["Excel"]})
    parsed = tmp_path / "parsed"
    parsed.mkdir()
    (parsed / "cv_t.json").write_text(json.dumps({"profile": profile.model_dump()}, ensure_ascii=False), encoding="utf-8")
    chunks = build_chunks("cv_t", profile)
    store_chunks(get_collection(path=tmp_path / "chroma"), chunks, [[1.0, 0.0, float(i)] for i in range(len(chunks))])

    evs, used = retrieve_all("cv_t", "DA", use_dense=False, parsed_dir=parsed, chroma_path=tmp_path / "chroma")
    da1 = next(e for e in evs if e.criterion_id == "DA1")
    assert used == 0 and not da1.no_evidence and "SQL" in da1.hits[0].text


# ---------------- CV tiếng Anh (rubric song ngữ, 09/11/2026) ----------------
@pytest.mark.parametrize("job", ["DA", "BA"])
def test_every_retrieval_criterion_has_english_query(job):
    from src.retriever import dense_queries
    for c in load_rubric(job).criteria:
        if c.source == "retrieval":
            qs = dense_queries(c)
            assert c.query_en and len(qs) == 2 and qs[1].startswith(c.query_en)


EN_PROFILE = CVProfile.model_validate({
    "experiences": [{"title": "Business Analyst Intern", "organization": "Company F",
                     "description": "Led requirements gathering with 5 stakeholders.\n"
                                    "Wrote process documentation and a user manual for the sales team.\n"
                                    "Collected customer feedback after each release.\n"
                                    "Presented findings to management every month."}],
    "education": [{"major": "Information Systems", "degree": "Bachelor"}], "skills": ["Excel"]})


def _store(tmp_path, cv_id, profile, vectors):
    parsed = tmp_path / "parsed"
    parsed.mkdir(exist_ok=True)
    (parsed / f"{cv_id}.json").write_text(json.dumps({"profile": profile.model_dump()}, ensure_ascii=False),
                                          encoding="utf-8")
    chunks = build_chunks(cv_id, profile)
    store_chunks(get_collection(path=tmp_path / "chroma"), chunks, vectors(chunks))
    return parsed, chunks


@pytest.mark.parametrize("job,cid", [("BA", "BA1"), ("BA", "BA3"), ("BA", "BA6"), ("DA", "DA9")])
def test_english_cv_lines_pass_gate_without_vectors(tmp_path, job, cid):
    # Trước khi có từ đồng nghĩa tiếng Anh, các tiêu chí này chỉ có từ khóa thuần Việt ("phân tích yêu cầu",
    # "tài liệu", "khách hàng", "trình bày"): CV tiếng Anh không qua cổng BM25 và bị chấm 0 mà không hỏi LLM.
    parsed, _ = _store(tmp_path, "cv_en", EN_PROFILE, lambda ch: [[1.0, 0.0, float(i)] for i in range(len(ch))])
    evs, _ = retrieve_all("cv_en", job, use_dense=False, parsed_dir=parsed, chroma_path=tmp_path / "chroma")
    ev = next(e for e in evs if e.criterion_id == cid)
    assert not ev.no_evidence and ev.hits[0].synonyms


def test_dense_score_takes_best_of_vietnamese_and_english_query(tmp_path):
    from src.retriever import CVRetriever
    profile = CVProfile.model_validate({"experiences": [{"title": "Intern", "organization": "G",
                                                         "description": "Dòng tiếng Việt.\nAn English line."}]})
    vec = lambda ch: [[1.0, 0.0] if "tiếng Việt" in c.text else [0.0, 1.0] if "English" in c.text else [0.6, 0.8]
                      for c in ch]
    parsed, chunks = _store(tmp_path, "cv_mix", profile, vec)
    r = CVRetriever("cv_mix", parsed_dir=parsed, chroma_path=tmp_path / "chroma")
    en = next(c.id for c in chunks if "English" in c.text)
    only_vi = r._dense_scores([1.0, 0.0])
    both = r._dense_scores([[1.0, 0.0], [0.0, 1.0]])
    assert only_vi[en] < 0.1 and both[en] > 0.99


def test_ocr_only_for_image_pdfs(tmp_path, monkeypatch):
    # PDF có lớp chữ mà vẫn chạy EasyOCR mất 211 giây (09/11/2026) -> n8n hết thời gian chờ
    import pymupdf
    from src import parser

    used = []
    real = parser._converter
    monkeypatch.setattr(parser, "_converter", lambda ocr=True: used.append(ocr) or real(ocr))
    extract_text(SAMPLES / "cv_002_ba.pdf")
    scan = tmp_path / "scan.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 50), "CV")
    doc.save(scan)
    extract_text(scan)
    assert used == [False, True]
