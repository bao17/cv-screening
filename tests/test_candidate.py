"""Thông tin ứng viên cho HR (src/candidate.py) và workflow nhắc HR. KHÔNG gọi API."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.candidate import contact_from_text, cv_language, find_links, find_name, find_phone, lark_fields
from src.lark import SCHEMA, T_PROFILE

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build_n8n_workflow as bw  # noqa: E402

CV = """NGUYỄN VĂN AN
Data Analyst Intern
Email: an.nguyen@gmail.com | SĐT: +84 912 345 678
linkedin.com/in/an-nguyen | https://github.com/annguyen | Portfolio: annguyen.dev/projects
HỌC VẤN
Đại học Kinh tế – GPA 3.41/4.0 (09.2022 – 06.2026). Github: [Link to GitHub]"""


@pytest.mark.parametrize("text,name", [
    (CV, "Nguyễn Văn An"),
    ("CURRICULUM VITAE\nData Analyst Intern\nTrần Thị Bích Ngọc\n0912345678", "Trần Thị Bích Ngọc"),
    ("LIÊN HỆ\nĐiện thoại: 0398830034\nHỌC VẤN", ""),               # CV Canva: tên là hình, không có trong chữ
    ("Kinh nghiệm\nNguyễn Văn A giảng viên hướng dẫn", ""),      # câu có chữ thường: không phải dòng họ tên
    ("Data Analyst Intern\nJohn Smith", ""),                         # không chắc là họ tên -> để n8n dùng tên email
])
def test_find_name(text, name):
    assert find_name(text) == name


def test_phone_links_language():
    assert find_phone(CV) == "0912345678" and find_phone("Tel 0398.830.034") == "0398830034"
    assert find_links(CV) == {"linkedin": "linkedin.com/in/an-nguyen", "github": "https://github.com/annguyen",
                              "web": "annguyen.dev/projects"}
    assert find_links("GPA 3.41/4.0, 01.2024/06.2026") == {"linkedin": "", "github": "", "web": ""}
    assert cv_language("Phân tích dữ liệu bán hàng bằng SQL và Power BI cho phòng kinh doanh") == "Tiếng Việt"
    assert cv_language("Built sales dashboards with SQL and Power BI for the business team") == "Tiếng Anh"


def test_lark_fields_match_schema_and_skip_blank():
    parsed = {"contact": contact_from_text(CV), "profile": {
        "education": [{"school": "ĐH Kinh tế", "major": "Khoa học dữ liệu", "end": "2026"}],
        "experiences": [{"title": "Thực tập sinh DA", "organization": "Yspace"}],
        "skills": ["SQL", "Python", "Power BI"], "certifications": []}}
    f = lark_fields(parsed)
    assert f["Ứng viên"] == "Nguyễn Văn An" and f["Số điện thoại"] == "0912345678"
    assert f["Kinh nghiệm gần nhất"] == "Thực tập sinh DA – Yspace" and f["Kỹ năng chính"] == "SQL, Python, Power BI"
    assert f["Link hồ sơ"] == "linkedin.com/in/an-nguyen · https://github.com/annguyen · annguyen.dev/projects"
    assert "Chứng chỉ" not in f  # trống thì không ghi
    names = {n for n, _, _ in SCHEMA[T_PROFILE]}
    assert set(f) <= names
    assert lark_fields({}) == {} and lark_fields(None) == {}
    # cố ý không có cột ngày sinh, giới tính, địa chỉ, ảnh
    assert not any(x in names for x in ("Ngày sinh", "Giới tính", "Địa chỉ", "Ảnh"))


def test_profile_record_prefers_cv_name_and_logs_thank_you():
    lark = {"app": "A", "tables": ["tP", "tC", "tL"], "receiver": "open_id:ou_hr", "cred": {"id": "c", "name": "L"}}
    bw.nodes.clear()
    bw.connections.clear()
    wf = {n["name"]: n for n in bw.localize(bw.build(), None, {}, None, None, lark)["nodes"]}
    body = wf["Lark: tạo hồ sơ"]["parameters"]["body"]
    # tên email đặt TRƯỚC bản ghi API: tên đọc từ CV (nếu có) đè lên
    assert body.index("candidate_name") < body.index(".lark.record") and "'Thư cảm ơn'" in body
    assert "'Nguồn ứng tuyển': 'Email'" in body
    assert "lark || {}).record || {})['Ứng viên']" in json.dumps(wf["Lark: hỏi duyệt thư mời"]["parameters"],
                                                                  ensure_ascii=False)
    assert "__NAME__" not in json.dumps(list(wf.values()), ensure_ascii=False)


def test_reminder_workflow():
    lark = {"app": "AppTok", "tables": ["tP", "tC", "tL"], "receiver": "open_id:ou_hr", "domain": "x.larksuite.com",
            "cred": {"id": "c", "name": "L"}}
    wf = bw.localize(bw.build_reminder(), "NhacHR", {}, None, None, lark)
    by = {n["name"]: n for n in wf["nodes"]}
    assert by["9h và 14h ngày làm việc"]["parameters"]["rule"]["interval"][0]["expression"] == "0 9,14 * * 1-5"
    search = by["Lark: hồ sơ chờ HR"]["parameters"]
    assert search["table_id"]["value"] == "tP" and all(s in search["body"] for s in bw.PENDING)
    card = by["Lark: nhắc HR"]["parameters"]
    assert card["receive_id"]["value"] == "ou_hr" and "https://x.larksuite.com/base/AppTok?table=tP" in card["content"]
    assert "LARK_" not in json.dumps(wf, ensure_ascii=False)
    if shutil.which("node"):  # chạy thử mã lọc: cũ nhất lên đầu, đánh dấu hồ sơ quá hạn, không có thì im lặng
        now = 1_800_000_000_000
        items = [{"fields": {"Ứng viên": [{"text": "An"}], "Vị trí": "DA", "Trạng thái": "Chờ duyệt",
                             "Tổng điểm": 75, "Ngày nộp": now - 30 * 3600000, "Bước chờ": "Duyệt thư mời",
                             "Link duyệt": {"link": "http://localhost:5678/form-waiting/7?signature=a", "text": "x"}}},
                 {"fields": {"Ứng viên": [{"text": "Bình"}], "Vị trí": "BA", "Trạng thái": "Cần HR quyết định",
                             "Ngày nộp": now - 2 * 3600000, "Bước chờ": "Chọn kết quả",
                             "Link duyệt": {"link": "http://localhost:5678/webhook-waiting/8?signature=b"}}},
                 {"fields": {"Ứng viên": [{"text": "Chi"}], "Vị trí": "DA", "Trạng thái": "Cần xem tay",
                             "Ngày nộp": now - 1 * 3600000}}]
        js = ("Date.now = () => " + str(now) + "; const $json = " + json.dumps({"items": items}) + ";\n"
              "const out = (() => {" + bw.REMIND_CODE + "})(); console.log(JSON.stringify(out));")
        out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8").stdout)
        assert out[0]["json"]["count"] == 3 and out[0]["json"]["late"] == 1
        els = out[0]["json"]["elements"]
        texts = [e["content"] for e in els if e["tag"] == "markdown"]
        assert texts[1].startswith("⏰ **An**") and "chờ 1 ngày" in texts[1] and texts[2].startswith("**Bình**")
        rows = [[(c["elements"][0]["text"]["content"], c["elements"][0]["behaviors"][0]["default_url"])
                 for c in e["columns"]] for e in els if e["tag"] == "column_set"]
        # An: chờ duyệt thư mời -> mở form; Bình: chờ chọn kết quả -> 2 nút approved=true/false; Chi: xem tay -> không nút
        assert rows == [[("Duyệt thư mời", "http://localhost:5678/form-waiting/7?signature=a")],
                        [("Mời phỏng vấn", "http://localhost:5678/webhook-waiting/8?signature=b&approved=true"),
                         ("Từ chối", "http://localhost:5678/webhook-waiting/8?signature=b&approved=false")]]
        empty = subprocess.run(["node", "-e", "const $json = {items: []}; console.log(JSON.stringify((() => {"
                                + bw.REMIND_CODE + "})()))"], capture_output=True, text=True, encoding="utf-8").stdout
        assert json.loads(empty) == []

