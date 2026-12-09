"""Xem trước các mẫu email HTML (không API): thư cảm ơn, thư mời, thư từ chối, email duyệt cho HR, email báo HR.

Dùng kết quả chấm đã lưu trong logs/runs. Ghi file vào docs/email-preview/ để mở bằng trình duyệt.
Chạy: .venv\\Scripts\\python scripts\\preview_emails.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402
from src.agents.feedback import draft_feedback  # noqa: E402
from src.emails import ack_email, candidate_email, hr_review_html, layout, notice_html  # noqa: E402
from src.rubric import load_rubric  # noqa: E402

OUT = ROOT / "docs" / "email-preview"


def pick_run(decisions: tuple[str, ...]):
    for f in sorted((config.LOGS_DIR / "runs").glob("*.json")):
        run = json.loads(f.read_text(encoding="utf-8"))
        if (run.get("result") or {}).get("decision") in decisions:
            return run
    return None


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    written = []
    for name, decisions, outcome, interview in (("thu-moi", ("pass",), "pass", "9h00 thứ Hai 16/11/2026"),
                                                ("thu-tu-choi", ("reject_flag", "reject"), "reject", "")):
        run = pick_run(decisions)
        if not run:
            continue
        title = load_rubric(run["job_id"]).title
        fb = draft_feedback(run["result"], title, outcome, mode="template")  # mẫu cố định: không gọi API
        mail = candidate_email(outcome, fb["email"]["subject"], fb["email"]["body"], title, "Nguyễn Văn An", interview)
        (OUT / f"{name}.html").write_text(mail["html"], encoding="utf-8")
        written.append(f"{name}.html")
        if outcome == "reject":
            hr = hr_review_html(run["result"], title, run["cv_id"], fb["hr_summary"], fb["email"])
            (OUT / "duyet-cho-hr.html").write_text(layout("Email duyệt cho HR", hr), encoding="utf-8")
            written.append("duyet-cho-hr.html")
    (OUT / "thu-cam-on.html").write_text(ack_email("Data Analyst", "Nguyễn Văn An")["html"], encoding="utf-8")
    written.append("thu-cam-on.html")
    notice = notice_html("Email cần người xem: Ứng tuyển", [
        ("Tiêu đề", "Business Analyst – Trần Thị B"), ("Người gửi", "Trần Thị B – b@example.com"),
        ("Phân loại", "Ứng tuyển"), ("Lý do", "Email ứng tuyển nhưng không đính kèm CV dạng PDF hoặc DOCX"),
        ("Tệp đính kèm", "không có")], "Em chào anh chị, em xin ứng tuyển vị trí Business Analyst ạ.")
    (OUT / "bao-hr.html").write_text(notice, encoding="utf-8")
    written.append("bao-hr.html")
    print("Đã ghi:", ", ".join(str(OUT / w) for w in written))


if __name__ == "__main__":
    main()
