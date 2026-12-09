import re
"""Test email HTML (src/emails.py), endpoint /render-email và node gửi thư HTML trong workflow. KHÔNG gọi API."""
import base64
import html
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src import api, config, graph
from src.emails import VN, candidate_email, hr_review_html, notice_html, parse_interview
from src.rubric import load_rubric

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build_n8n_workflow as bw  # noqa: E402

NOW = datetime(2026, 11, 7, 10, 0, tzinfo=VN)
BODY = ("Chào bạn,\n\nCảm ơn bạn đã ứng tuyển vị trí Data Analyst.\n\n"
        "Chúng tôi mời bạn phỏng vấn vào [thời gian phỏng vấn].\n\nTrân trọng,\nBộ phận Tuyển dụng Yspace")


@pytest.mark.parametrize("text,expected", [
    ("9h00 thứ Hai 16/11/2026", (2026, 11, 16, 9, 0)),
    ("14:30 ngày 20/11", (2026, 11, 20, 14, 30)),
    ("2 giờ chiều 18/11/2026", (2026, 11, 18, 14, 0)),
    ("9h 05/01", (2027, 1, 5, 9, 0)),  # không ghi năm, ngày đã qua -> năm sau
    ("9 2/12/2026", (2026, 12, 2, 9, 0)),  # chỉ gõ số giờ, không có chữ h
])
def test_parse_interview(text, expected):
    dt = parse_interview(text, NOW)
    assert (dt.year, dt.month, dt.day, dt.hour, dt.minute) == expected


@pytest.mark.parametrize("text", ["sáng thứ Hai", "", "KHÔNG", "99/99/2026 9h"])
def test_parse_interview_unreadable(text):
    assert parse_interview(text, NOW) is None


def test_invite_has_calendar_map_and_ics():
    m = candidate_email("pass", "Thư mời", BODY, "Data Analyst", "Nguyễn Văn An", "9h00 thứ Hai 16/11/2026")
    assert "Chào Nguyễn Văn An," in m["html"] and "Chào bạn," not in m["html"]
    assert "[thời gian phỏng vấn]" not in m["html"] and "09:00, Thứ Hai 16/11/2026" in m["html"]
    assert "calendar.google.com" in m["gcal_url"] and "20261116T020000Z" in m["gcal_url"]  # 9h giờ VN = 2h UTC
    assert "google.com/maps" in m["maps_url"] and html.escape(m["maps_url"]) in m["html"]  # & trong href viết &amp;
    ics = base64.b64decode(m["ics_b64"]).decode()
    assert "BEGIN:VEVENT" in ics and "DTSTART:20261116T020000Z" in ics and "\r\n" in ics
    assert m["html"].count("Trân trọng") == 1  # chữ ký của LLM bị thay bằng chữ ký của khung


def test_invite_without_readable_time_still_sends_without_calendar():
    m = candidate_email("pass", "Thư mời", BODY, "Data Analyst", "", "sáng thứ Hai tuần sau")
    assert m["ics_b64"] is None and m["gcal_url"] is None and "sáng thứ Hai tuần sau" in m["html"]
    assert "Chào bạn," in m["html"]


def test_reject_email_has_no_calendar():
    m = candidate_email("reject", "Kết quả", "Chào bạn,\n\nCảm ơn bạn.\n\nTrân trọng,", "Business Analyst")
    assert m["ics_b64"] is None and "KẾT QUẢ ỨNG TUYỂN" in m["html"] and "<script" not in m["html"]


def test_html_escapes_untrusted_text():
    m = candidate_email("reject", "x", "Chào bạn,\n\n<script>alert(1)</script>", "BA", "<b>Tên</b>")
    assert "<script>" not in m["html"] and "&lt;b&gt;Tên&lt;/b&gt;" in m["html"]
    assert "<img" not in notice_html("t", [("Lý do", "<img src=x>")])


def test_hr_review_html_without_criteria_and_manual_review():
    assert "36,67" in hr_review_html({"decision": "reject", "total": 36.67, "required_zero": []}, "DA", "cv_x")
    assert "không đọc được" in hr_review_html(None, "DA", "cv_x", notes=["CV không đọc được"])


def test_render_email_endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", "t")
    monkeypatch.setattr(graph, "RUNS_DIR", tmp_path)
    (tmp_path / "cv_abc__DA.json").write_text(json.dumps({"feedback": {
        "outcome": "pass", "email": {"subject": "Thư mời", "body": BODY}}}, ensure_ascii=False), encoding="utf-8")
    c = TestClient(api.app)
    r = c.post("/render-email", headers={"X-API-Key": "t"},
               json={"cv_id": "cv_abc", "job_id": "DA", "name": "An", "interview": "9h00 16/11/2030"})
    assert r.status_code == 200 and r.json()["ics_b64"] and "Chào An," in r.json()["html"]
    assert c.post("/render-email", headers={"X-API-Key": "t"}, json={"cv_id": "cv_zz", "job_id": "DA"}).status_code == 404


def test_workflow_sends_html_with_calendar_attachment():
    bw.nodes.clear()
    bw.connections.clear()
    wf = {n["name"]: n for n in bw.build()["nodes"]}
    invite = wf["Gửi thư mời"]["parameters"]
    assert invite["emailFormat"] == "both" and invite["options"]["fileAttachments"] == "ics"
    assert wf["Soạn thư mời (HTML)"]["parameters"]["url"].endswith("/render-email")
    assert wf["Gửi thư từ chối"]["parameters"]["emailFormat"] == "both"
    assert "__NGUOI_GUI__" in wf["Báo HR: cần xem email"]["parameters"]["html"]


def test_render_email_returns_lark_event_only_when_time_is_readable(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", "t")
    monkeypatch.setattr(graph, "RUNS_DIR", tmp_path)
    (tmp_path / "cv_abc__DA.json").write_text(json.dumps({"feedback": {
        "outcome": "pass", "email": {"subject": "Thư mời", "body": BODY}}}, ensure_ascii=False), encoding="utf-8")
    c = TestClient(api.app)
    ev = c.post("/render-email", headers={"X-API-Key": "t"},
                json={"cv_id": "cv_abc", "job_id": "DA", "name": "An", "interview": "9h00 01/12/2030"}).json()["lark_event"]
    assert ev["start_time"]["timestamp"] == str(int(datetime(2030, 12, 1, 9, 0, tzinfo=VN).timestamp()))
    assert "An" in ev["summary"] and "cv_abc" in ev["description"]
    r = c.post("/render-email", headers={"X-API-Key": "t"},
               json={"cv_id": "cv_abc", "job_id": "DA", "interview": "sáng mai"}).json()
    assert r["lark_event"] is None


def test_ack_email_is_neutral_and_automatic(monkeypatch):
    from src.emails import ack_email
    m = ack_email("Data Analyst (Intern)", "An")
    assert "đã nhận hồ sơ" in m["subject"] and "Chào An," in m["text"] and "Chào An," in m["html"]
    # Chân thư chỉ có tên và liên hệ, không có dòng "Email này được gửi ..." (HR yêu cầu bỏ, 30/11/2026)
    assert "Email này được gửi" not in m["html"] and "HR@Yspace.vn" in m["html"]
    assert "Chào bạn," in ack_email("BA")["text"]
    assert re.search(r"\(\d{2}:\d{2} \d{2}/\d{2}/\d{4}\)$", m["subject"])  # giờ nhận: Gmail không gộp thư
    assert "<b>" not in ack_email("BA", "<b>x</b>")["html"].split("ĐÃ NHẬN HỒ SƠ")[1]  # tên được escape
    monkeypatch.setattr(config, "API_TOKEN", "t")
    c = TestClient(api.app)
    r = c.post("/ack-email", headers={"X-API-Key": "t"}, json={"job_id": "DA", "name": "An"})
    assert r.status_code == 200 and load_rubric("DA").title + " (" in r.json()["subject"]
    assert c.post("/ack-email", headers={"X-API-Key": "t"}, json={"job_id": "KHONG_CO"}).status_code == 404
    assert c.post("/ack-email", json={"job_id": "DA"}).status_code in (401, 403)


def test_workflow_sends_thank_you_before_scoring():
    bw.nodes.clear()
    bw.connections.clear()
    wf = bw.build()
    by, conns = {n["name"]: n for n in wf["nodes"]}, wf["connections"]
    after_route = [d["node"] for d in conns["Hướng xử lý"]["main"][0]]
    assert "Soạn thư cảm ơn" in after_route and bw.ATTACH in after_route
    assert [d["node"] for d in conns["Soạn thư cảm ơn"]["main"][0]] == ["Gửi thư cảm ơn"]
    assert by["Soạn thư cảm ơn"]["parameters"]["url"].endswith("/ack-email")
    assert by["Gửi thư cảm ơn"]["onError"] == "continueRegularOutput"  # lỗi gửi thư không làm dừng việc chấm
    # n8n (executionOrder v1) chạy nhánh nằm cao hơn trước: thư cảm ơn đi trước khi chấm
    assert by["Soạn thư cảm ơn"]["position"][1] < by[bw.ATTACH]["position"][1]
