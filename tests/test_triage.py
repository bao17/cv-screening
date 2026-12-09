"""Test Triage Agent (phân loại email), endpoint /triage và kiểm tra "file có giống CV". KHÔNG gọi API OpenAI."""
import json
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi.testclient import TestClient

from src import api, config
from src.agents import triage as tr
from src.agents.triage import TriageOutput, read_signals, redact_names, triage
from src.parser import cv_sections, extract_text

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"


class FakeRunner:
    """Trả nhãn cố định và giữ lại tin nhắn đã gửi để kiểm tra dữ liệu đưa cho LLM."""

    def __init__(self, category="application", position="unknown", confidence="high", error=None):
        self.out = TriageOutput(category=category, position=position, reason="lý do", confidence=confidence)
        self.error, self.messages = error, []

    def invoke(self, messages):
        self.messages.append(messages)
        if self.error:
            raise self.error
        return {"parsed": self.out, "raw": SimpleNamespace(usage_metadata={"input_tokens": 300, "output_tokens": 20}),
                "parsing_error": None}


# ---------------- Tầng quy tắc: không gọi LLM ----------------
def test_clear_application_screens_without_llm():
    r = FakeRunner()
    t = triage("Data Analyst – Nguyễn Văn A", "", ["CV_NguyenVanA.pdf"], runner=r)
    assert (t.action, t.job_id, t.method) == ("screen", "DA", "rule") and r.messages == []


def test_no_signal_skips_without_llm():
    r = FakeRunner()
    t = triage("Khuyến mãi cuối tuần", "Giảm giá 50% toàn bộ sản phẩm", [], runner=r)
    assert (t.action, t.method) == ("skip", "rule") and r.messages == []


@pytest.mark.parametrize("subject,body,files", [
    ("Hóa đơn - 11/2026", "", ["hoa_don.pdf"]),        # tiêu đề có dấu gạch nhưng không phải vị trí đang tuyển
    ("Gửi anh chị", "Em xin ứng tuyển vị trí BA", ["cv.pdf"]),  # sai mẫu tiêu đề
    ("Business Analyst – Trần B", "", []),               # đúng mẫu nhưng quên CV
    ("Hỏi thông tin", "Cho em hỏi hạn nộp CV vị trí DA", []),
])
def test_ambiguous_cases_go_to_llm(subject, body, files):
    r = FakeRunner()
    t = triage(subject, body, files, runner=r)
    assert t.method == "llm" and len(r.messages) == 1


def test_signals():
    s = read_signals("[Business Analyst] – Lê C", "", ["a.docx", "anh.png"])
    assert s.has_cv_file and s.subject_ok and s.job_id == "BA" and s.position == "Business Analyst"
    assert not read_signals("Lead Data Analyst – D", "", []).job_id


# ---------------- Tầng LLM: nhãn -> hành động do code quyết định ----------------
@pytest.mark.parametrize("label,files,expected", [
    (("application", "BA", "high"), ["cv.pdf"], ("screen", "BA")),      # sai tiêu đề nhưng vẫn được sàng lọc
    (("application", "BA", "high"), [], ("notify_hr", None)),           # ứng tuyển mà quên CV
    (("application", "other", "high"), ["cv.pdf"], ("notify_hr", None)),  # vị trí chưa có rubric
    (("inquiry", "unknown", "high"), [], ("notify_hr", None)),
    (("other", "unknown", "high"), ["hoa_don.pdf"], ("skip", None)),
    (("other", "unknown", "low"), ["hoa_don.pdf"], ("notify_hr", None)),  # không chắc thì để HR xem
])
def test_llm_label_to_action(label, files, expected):
    t = triage("Gửi anh chị", "Em gửi hồ sơ ứng tuyển", files, runner=FakeRunner(*label))
    assert (t.action, t.job_id) == expected


def test_llm_error_falls_back_to_hr():
    t = triage("Gửi anh chị", "Em xin ứng tuyển", ["cv.pdf"], runner=FakeRunner(error=TimeoutError("hết giờ")))
    assert (t.action, t.method, t.category) == ("notify_hr", "fallback", "unknown")


def test_llm_never_sees_name_email_phone():
    r = FakeRunner()
    triage("Ứng tuyển – Nguyễn Văn An", "Em là Nguyễn Văn An, sđt 0912 345 678, email an.nguyen@gmail.com",
           ["CV_NguyenVanAn.pdf", "Nguyen-Van-An.docx"], names=["Nguyễn Văn An"], runner=r)
    sent = r.messages[0][1][1]
    for leaked in ("Nguyễn Văn An", "NguyenVanAn", "Nguyen-Van-An", "0912", "an.nguyen@gmail.com"):
        assert leaked not in sent
    assert "[TÊN]" in sent and "<<<" in sent  # nội dung email được đóng khung là dữ liệu


def test_redact_does_not_cut_other_words():
    assert redact_names("Anh An gửi Anna", ["An"]) == "Anh [TÊN] gửi Anna"


# ---------------- Endpoint /triage ----------------
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", "t")
    monkeypatch.setattr(api, "TRIAGE_LOG", tmp_path / "triage.jsonl")
    return TestClient(api.app)


def test_triage_endpoint_logs_without_subject_or_name(client):
    r = client.post("/triage", headers={"X-API-Key": "t"},
                    json={"subject": "Data Analyst – Nguyễn Văn A", "attachments": ["cv.pdf"], "names": ["Nguyễn Văn A"]})
    assert r.status_code == 200 and r.json()["action"] == "screen" and r.json()["label"] == "Ứng tuyển"
    log = api.TRIAGE_LOG.read_text(encoding="utf-8")
    assert "Nguyễn" not in log and json.loads(log)["job_id"] == "DA"


def test_triage_endpoint_requires_token(client):
    assert client.post("/triage", json={"subject": "x"}).status_code == 401


# ---------------- File đính kèm có giống CV không (không API) ----------------
@pytest.mark.parametrize("name", ["cv_001_da_strong.docx", "cv_002_ba.pdf", "cv_003_da_2col.pdf"])
def test_sample_cvs_look_like_cv(name):
    assert extract_text(SAMPLES / name).looks_like_cv


INVOICE = ["HOA DON GIA TRI GIA TANG", "Don vi ban hang: Cong ty TNHH ABC", "Ma so thue: 0101234567",
           "Dia chi: 12 duong Le Loi, quan Hai Chau, thanh pho Da Nang",
           "Ten hang hoa: Giay in A4, so luong 20 ram, don gia 65.000", "Muc may in, so luong 5 hop, don gia 120.000",
           "Bia ho so, so luong 30 cai, don gia 8.000", "Cong tien hang: 2.140.000", "Thue suat GTGT 10%: 214.000",
           "Tong cong thanh toan: 2.354.000 dong", "Hinh thuc thanh toan: chuyen khoan ngan hang",
           "Nguoi mua hang ky ten, nguoi ban hang ky ten, dong dau"]


def make_invoice_pdf(path):
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(INVOICE):
        page.insert_text((50, 60 + 22 * i), line)
    doc.save(path)
    return path


def test_ocr_text_without_diacritics_still_looks_like_cv():
    # Chữ OCR thật từ một CV dạng ảnh: rơi dấu, dính từ
    text = "LIÊN HÊ\nHQCVN\nKÝNĂNG CHUYÊNMÔN\n- Công c & Ngôn ngũ: SQL\nDU ÁN NI BT\n- Phân tích chuồi thi gian"
    assert cv_sections(text) == ["duan", "kynang", "lienhe"]


def make_image_pdf(path):
    """PDF toàn ảnh (không có lớp chữ), giống CV xuất từ Canva."""
    src = pymupdf.open()
    src.new_page().insert_text((50, 60), "HOC VAN - KY NANG", fontsize=20)
    img = src[0].get_pixmap(dpi=72).tobytes("png")
    doc = pymupdf.open()
    doc.new_page().insert_image(pymupdf.Rect(0, 0, 595, 842), stream=img)
    doc.save(path)
    return path


VISION_TEXT = ("HỌC VẤN\n- Trường Đại học Kinh tế – Đại học Đà Nẵng | 2022 - 2026\nKỸ NĂNG CHUYÊN MÔN\n"
               "- Công cụ & Ngôn ngữ: SQL (Joins, CTEs, Window Functions), Python (Pandas, NumPy), Power BI\n"
               "DỰ ÁN NỔI BẬT\n- Thiết kế & Xây dựng CSDL Quán Cafe (SQL)\n"
               "  - Công việc: Thiết kế sơ đồ quan hệ ERD chuẩn hóa 3NF; cài đặt CSDL trên PostgreSQL/SQL Server.\n"
               "  - Kết quả: Viết các truy vấn nâng cao (CTE, Trigger, Store Procedure) tự động xuất báo cáo doanh thu.")


def test_image_pdf_is_read_by_vision_llm(tmp_path):
    seen = []

    def fake(path):
        seen.append(path)
        return f"```\n{VISION_TEXT}\n```", {"calls": 1, "pages": 1, "input_tokens": 37000, "output_tokens": 300}

    d = extract_text(make_image_pdf(tmp_path / "canva.pdf"), transcriber=fake)
    assert d.method == "vision" and len(seen) == 1 and d.looks_like_cv and d.usage["calls"] == 1
    assert "Thiết kế sơ đồ quan hệ ERD" in d.text


def test_text_pdf_never_calls_vision_llm():
    d = extract_text(SAMPLES / "cv_002_ba.pdf", transcriber=lambda p: pytest.fail("không được gọi LLM thị giác"))
    assert d.method == "docling"


def test_vision_error_falls_back_to_local_ocr(tmp_path):
    def broken(path):
        raise TimeoutError("hết giờ")

    d = extract_text(make_image_pdf(tmp_path / "canva.pdf"), transcriber=broken)
    assert d.method == "docling" and "OCR cục bộ" in d.notes[0]


def test_gemini_uses_google_endpoint_and_key(monkeypatch):
    from src import parser

    monkeypatch.setattr(config, "GOOGLE_API_KEY", "g-key")
    client = parser.vision_client("gemini")
    assert "generativelanguage.googleapis.com" in str(client.base_url) and client.api_key == "g-key"
    monkeypatch.setattr(config, "GOOGLE_API_KEY", "")
    with pytest.raises(RuntimeError, match="GOOGLE_API_KEY"):
        parser.vision_client("gemini")


def test_missing_gemini_key_falls_back_to_local_ocr(tmp_path, monkeypatch):
    from src import parser

    monkeypatch.setattr(config, "GOOGLE_API_KEY", "")
    d = extract_text(make_image_pdf(tmp_path / "canva.pdf"),
                     transcriber=lambda p: parser.vision_transcribe(p, provider="gemini"))
    assert d.method == "docling" and "RuntimeError" in d.notes[0]


def test_invoice_pdf_is_not_cv(tmp_path):
    d = extract_text(make_invoice_pdf(tmp_path / "hoa_don.pdf"))
    assert not d.needs_ocr and not d.looks_like_cv and "không giống CV" in d.notes[0]


# ---------------- Gợi ý vị trí từ tiêu đề / tên tệp (chạy thật 09/11/2026) ----------------
@pytest.mark.parametrize("subject,files,job", [
    ("DA_INTERN", ["Data Analyst (Intern) – Võ Thị X.pdf"], "DA"),
    ("DATA_INTERN", ["cv.pdf"], "DA"),
    ("Ứng tuyển", ["CV Intern Data analyst.pdf"], "DA"),
    ("BA Intern – Tên", [], "BA"),
    ("Em đã gửi CV ở Đà Nẵng", ["CV_Nguyen.pdf"], None),       # "đã", "Đà" không phải mã DA
    ("Data Analyst / Business Analyst", ["cv.pdf"], None),     # nhắc cả hai vị trí: không đoán
])
def test_position_hint(subject, files, job):
    assert tr.position_hint(subject, files) == job


def test_position_in_subject_or_filename_beats_llm_guess():
    # LLM xếp nhầm "DA_INTERN" vào Business Analyst (Intern) vì chữ "Intern"
    r = FakeRunner(position="BA")
    t = triage("DA_INTERN", "Em gửi CV", ["Data Analyst (Intern) – Võ Thị X.pdf"], runner=r)
    assert (t.action, t.job_id, t.method) == ("screen", "DA", "llm")
    assert "Intern" in r.messages[0][0][1] and "không quyết định vị trí" in r.messages[0][0][1]
