"""Test luồng vị trí mới: HR nhập JD trên Lark -> Rubric Agent soạn rubric -> HR sửa, duyệt -> vị trí dùng được ngay.
KHÔNG gọi API (Rubric Agent dùng runner giả)."""
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src import api, config
from src.agents import rubric_agent as ra
from src.agents import triage as tr
from src.rubric import job_ids, resolve_job_id

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "test-token"
H = {"X-API-Key": TOKEN}

JD = """Thực tập sinh Kinh doanh (Sale Intern)
Yêu cầu: Kỹ năng giao tiếp và thuyết phục khách hàng. Tìm kiếm khách hàng tiềm năng qua mạng xã hội.
Sử dụng thành thạo Excel để theo dõi doanh số. Ưu tiên: đã có kinh nghiệm bán hàng; biết dùng CRM.
Mô tả công việc: hỗ trợ đội kinh doanh chăm sóc khách hàng, cập nhật báo cáo doanh số hằng tuần, tham gia các buổi
gặp khách hàng cùng trưởng nhóm. Làm việc tại văn phòng Đà Nẵng, thực tập toàn thời gian 3 tháng."""


def crit(name, evidence, type_="required", weight=20):
    return ra.CriterionDraft(name=name, type=type_, weight=weight, jd_evidence=evidence,
                             query=f"Ứng viên đã làm {name} trong việc gì?", query_en=f"What {name} has the candidate done?",
                             keywords=[name.split()[0]], synonyms=["sales"], level_1=f"Nhắc tới {name}",
                             level_2=f"Đã làm {name} trong công việc", level_3=f"Làm {name} có kết quả đo được")


DRAFT = ra.RubricDraft(
    aliases=["Sale Intern", "Thực tập sinh kinh doanh", "Sales Intern"],
    criteria=[crit("Giao tiếp", "Kỹ năng giao tiếp và thuyết phục khách hàng", weight=30),
              crit("Tìm khách hàng", "Tìm kiếm khách hàng tiềm năng qua mạng xã hội", weight=25),
              crit("Excel", "Sử dụng thành thạo Excel để theo dõi doanh số", weight=20),
              crit("Bán hàng", "đã có kinh nghiệm bán hàng", "preferred", 15),
              crit("CRM", "biết dùng CRM", "preferred", 10)])


class Runner:
    def __init__(self, out):
        self.out, self.calls = out, []

    def invoke(self, messages):
        self.calls.append(messages)
        return {"parsed": self.out, "raw": SimpleNamespace(usage_metadata={"input_tokens": 900, "output_tokens": 700}),
                "parsing_error": None}


@pytest.fixture
def env(tmp_path, monkeypatch):
    rubrics = tmp_path / "rubric"
    rubrics.mkdir()
    for j in ("DA", "BA"):
        shutil.copy(ROOT / "data" / "rubric" / f"{j}.json", rubrics / f"{j}.json")
    (tmp_path / "jd").mkdir()
    monkeypatch.setattr(config, "RUBRIC_DIR", rubrics)
    monkeypatch.setattr(config, "JD_DIR", tmp_path / "jd")
    monkeypatch.setattr(ra, "DRAFT_DIR", rubrics / "drafts")
    monkeypatch.setattr(config, "API_TOKEN", TOKEN)
    runner = Runner(DRAFT)
    monkeypatch.setattr(ra, "make_runner", lambda model=None: runner)
    return SimpleNamespace(client=TestClient(api.app), runner=runner, dir=tmp_path)


def test_positions_come_from_rubric_folder(env):
    assert job_ids() == ["BA", "DA"]
    (config.RUBRIC_DIR / "drafts").mkdir()
    shutil.copy(config.RUBRIC_DIR / "DA.json", config.RUBRIC_DIR / "drafts" / "X.json")
    assert job_ids() == ["BA", "DA"]  # bản nháp chưa duyệt không phải vị trí đang tuyển


def test_slug_job_id():
    assert ra.slug_job_id("Sale Intern") == "SALE_INTERN"
    assert ra.slug_job_id("Thực tập sinh Kinh doanh – Đà Nẵng") == "THUC_TAP_SINH_KINH_DOANH"


def test_new_position_from_jd_end_to_end(env):
    c = env.client
    r = c.post("/positions/draft", json={"title": "Sale Intern", "jd": JD, "record_id": "recPOS"}, headers=H)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["job_id"] == "SALE_INTERN" and d["round"] == 1 and d["check"].endswith("Đạt kiểm tra tự động")
    assert len(d["rows"]) == 5 and d["rows"][0]["Vị trí"] == ["recPOS"] and d["rows"][0]["Loại"] == "Bắt buộc"
    assert "SALE_INTERN" not in job_ids()  # chưa duyệt thì chưa nhận CV

    # HR sửa trên Lark: đổi trọng số (vẫn tổng 100), viết lại mô tả mức 3; ô văn bản Lark trả về danh sách đoạn chữ,
    # n8n gửi nguyên các dòng như đọc được
    rows = [dict(x) for x in d["rows"]]
    rows[0]["Trọng số"], rows[4]["Trọng số"] = 35, 5
    rows[0]["Mức 3"] = [{"type": "text", "text": "Thuyết phục được khách hàng ký hợp đồng"}]
    r = c.post("/positions/approve", json={"job_id": "SALE_INTERN", "rows": [{"fields": x} for x in rows]}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["criteria"] == 5

    # Từ giờ vị trí mới dùng được ở mọi nơi, không sửa code
    assert "SALE_INTERN" in job_ids()
    assert resolve_job_id("Sale Intern – Nguyễn Văn A") == "SALE_INTERN"
    assert resolve_job_id("Thực tập sinh kinh doanh") == "SALE_INTERN"
    assert tr.position_hint("Ứng tuyển", ["CV Sales Intern.pdf"]) == "SALE_INTERN"
    assert "SALE_INTERN" in c.get("/health").json()["rubrics"]
    assert "Sale Intern (mã SALE_INTERN)" in tr.system_prompt()
    saved = json.loads((config.RUBRIC_DIR / "SALE_INTERN.json").read_text(encoding="utf-8"))
    assert saved["criteria"][0]["levels"]["3"] == "Thuyết phục được khách hàng ký hợp đồng"
    assert saved["criteria"][0]["weight"] == 35 and "jd_text" not in saved


def test_approve_rejects_bad_edits_with_readable_reasons(env):
    c = env.client
    rows = c.post("/positions/draft", json={"title": "Sale Intern", "jd": JD}, headers=H).json()["rows"]
    rows[0]["Trọng số"] = 50  # tổng thành 120
    r = c.post("/positions/approve", json={"job_id": "SALE_INTERN", "rows": rows}, headers=H)
    assert r.status_code == 422 and "Tổng trọng số là 120" in r.json()["detail"]
    r = c.post("/positions/approve", json={"job_id": "SALE_INTERN", "rows": rows[1:]}, headers=H)  # xóa còn 4 dòng
    assert r.status_code == 422 and "cần từ 5 đến 10" in r.json()["detail"]
    rows[0]["Trọng số"], rows[1]["Căn cứ trong JD"] = 30, "Có bằng thạc sĩ"  # căn cứ không có trong JD
    r = c.post("/positions/approve", json={"job_id": "SALE_INTERN", "rows": rows}, headers=H)
    assert r.status_code == 422 and "không có nguyên văn trong JD" in r.json()["detail"]
    assert "SALE_INTERN" not in job_ids()


def test_redraft_with_hr_feedback_and_latest_round_only(env):
    c = env.client
    first = c.post("/positions/draft", json={"title": "Sale Intern", "jd": JD}, headers=H).json()
    second = c.post("/positions/draft", json={"title": "Sale Intern", "jd": JD, "feedback": "Bỏ tiêu chí CRM"},
                    headers=H).json()
    assert second["round"] == 2 and "Bỏ tiêu chí CRM" in env.runner.calls[-1][-1][1]
    # Lark còn dòng của cả hai lần soạn: chỉ lần mới nhất được dùng
    r = c.post("/positions/approve", json={"job_id": "SALE_INTERN", "rows": first["rows"] + second["rows"]},
               headers=H)
    assert r.status_code == 200 and r.json()["criteria"] == 5


def test_existing_position_cannot_be_redrafted(env):
    r = env.client.post("/positions/draft", json={"title": "DA", "jd": JD}, headers=H)
    assert r.status_code == 409


LARK_URL = "https://internal-api-drive-stream-sg.larksuite.com/space/api/box/stream/download/authcode/?code=x"


def test_draft_from_attached_jd_file(env, monkeypatch):
    """HR đính kèm file JD trên Lark: n8n gửi link tải tạm, API tự tải và trích chữ."""
    monkeypatch.setattr(api, "_download", lambda url: JD.encode("utf-8"))
    r = env.client.post("/positions/draft", json={"title": "Sale Intern", "jd_url": LARK_URL,
                                                  "jd_name": "JD Sale Intern.txt"}, headers=H)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["jd_chars"] == len(JD) and d["check"].startswith(f"JD đọc được {len(JD)} ký tự")
    assert (config.JD_DIR / "files" / "SALE_INTERN.txt").exists()
    assert "Thực tập sinh Kinh doanh" in (config.JD_DIR / "SALE_INTERN.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("body, reason", [
    ({"jd_url": LARK_URL, "jd_name": "jd.txt"}, "ký tự, cần ít nhất 300"),
    ({"jd_url": LARK_URL, "jd_name": "jd.doc"}, "chưa hỗ trợ"),
    ({"jd_url": "https://evil.example.com/jd.pdf", "jd_name": "jd.pdf"}, "không phải link tải của Lark"),
    ({}, "Chưa có file JD"),
    ({"jd_error": "403 no permission"}, "Lark báo: 403 no permission"),
])
def test_bad_jd_file_is_reported_without_calling_llm(env, monkeypatch, body, reason):
    monkeypatch.setattr(api, "_download", lambda url: "JD ngắn, thiếu nội dung".encode("utf-8"))
    r = env.client.post("/positions/draft", json={"title": "Sale Intern", **body}, headers=H)
    assert r.status_code == 422 and reason in r.json()["detail"], r.text
    assert env.runner.calls == []  # chưa tốn API


def test_subject_matching_without_accents_and_short_codes(env):
    from src.rubric import clean_title, match_positions

    assert match_positions("CV ung tuyen phan tich du lieu - Nguyen A") == {"DA"}   # không dấu, tên nhiều chữ
    assert match_positions("Toi da gui CV") == set()          # "đã" không dấu không bị nhận là mã DA
    assert match_positions("Ứng tuyển DA - Lê C") == {"DA"}    # mã viết tắt in hoa vẫn khớp
    assert match_positions("Đà Nẵng, ứng tuyển ba tháng") == set()
    assert clean_title("Thực tập sinh chuyển đổi số ( Intern)  ") == "Thực tập sinh chuyển đổi số (Intern)"


def test_hr_edited_aliases_on_lark_replace_agent_aliases(env):
    c = env.client
    rows = c.post("/positions/draft", json={"title": "Sale  Intern ", "jd": JD}, headers=H).json()["rows"]
    r = c.post("/positions/approve", json={"job_id": "SALE_INTERN", "rows": rows,
                                           "aliases": "Nhân viên kinh doanh thực tập, Sales Intern"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["aliases"] == ["Nhân viên kinh doanh thực tập", "Sales Intern"]
    assert resolve_job_id("Ung tuyen nhan vien kinh doanh thuc tap - Pham D") == "SALE_INTERN"
