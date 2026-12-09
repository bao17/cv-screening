"""API cho n8n gọi.

- GET  /health   : kiểm tra server sống, phiên bản rubric, model đang dùng (không API, không cần khóa).
- POST /triage   : Triage Agent phân loại email: sàng lọc / báo HR / bỏ qua. Ca rõ ràng xử lý bằng quy tắc,
                   chỉ ca mập mờ mới gọi LLM. Mỗi quyết định ghi vào logs/triage.jsonl (không ghi tên, email).
- POST /screen   : nhận file CV (PDF/DOCX) + vị trí, chạy cả đồ thị, trả quyết định + email nháp + tóm tắt cho HR.
                   dry_run=true chỉ trả kế hoạch và ước tính chi phí (không API).
- POST /feedback : sau khi HR quyết định ca sát ngưỡng, soạn email nháp cho kết quả HR chọn.
- POST /ack-email    : thư tự động xác nhận đã nhận hồ sơ (gửi ngay sau Triage, trước khi chấm).
- POST /render-email : thư gửi ứng viên dạng HTML (nhận diện Yspace, lịch, bản đồ, file .ics) từ bản nháp đã duyệt.
Các phản hồi có thêm hr_html / notice_html: nội dung email cho HR dạng HTML (xem src/emails.py).

Bảo mật và dữ liệu cá nhân:
- Mọi endpoint tốn tiền bắt buộc header X-API-Key = SCREENING_API_TOKEN trong .env.
- /screen KHÔNG nhận tên hay email ứng viên. /triage nhận tên người gửi chỉ để che tên khỏi nội dung
  trước khi đưa LLM; tên không được lưu lại.
- File CV lưu ở data/cv/incoming/ (không đưa lên git). cv_id = băm nội dung file, nên gửi lại đúng file
  đó sẽ dùng lại kết quả parse và kho vector, không tốn API lần hai.

Chạy: .venv\\Scripts\\python -m uvicorn src.api:app --host 0.0.0.0 --port 8000
"""
import hashlib
import json
import re
import secrets
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import httpx
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field

from src import config, graph
from src.agents.feedback import draft_feedback
from src.agents.triage import MAX_BODY_CHARS, triage
from src.emails import ack_email, candidate_email, company, hr_review_html, notice_html
from src.lark import interview_event, screening_payload
from src.agents import rubric_agent
from src.rubric import clean_title, job_ids, load_rubric, resolve_job_id

INCOMING = config.CV_DIR / "incoming"
TRIAGE_LOG = config.LOGS_DIR / "triage.jsonl"
MAX_BYTES = 5 * 1024 * 1024
ALLOWED = {".pdf", ".docx"}

app = FastAPI(title="CV Screening API", version="0.1",
              description="Sàng lọc CV đa tác tử: Parser -> Retriever -> Assessor -> Validator -> Feedback")


def require_token(x_api_key: str | None = Header(None)):
    if not config.API_TOKEN:
        raise HTTPException(500, "Chưa đặt SCREENING_API_TOKEN trong file .env")
    if not x_api_key or not secrets.compare_digest(x_api_key, config.API_TOKEN):
        raise HTTPException(401, "Sai hoặc thiếu header X-API-Key")


SENDER = "__NGUOI_GUI__"  # n8n thay bằng tên, email người gửi (API không nhận thông tin này)


def _summary(final: dict) -> dict:
    res, fb = final.get("result") or {}, final.get("feedback") or {}
    title = load_rubric(final["job_id"]).title
    notes = (final.get("parsed") or {}).get("notes") or []
    hr_html = hr_review_html(res or None, title, final["cv_id"], fb.get("hr_summary", ""), fb.get("email"), notes)
    notice = None if res else notice_html("CV cần xem tay", [("Vị trí", title), ("Mã hồ sơ", final["cv_id"]),
                                                             ("Người gửi", SENDER), ("Lý do", " ".join(notes))])
    return {"cv_id": final["cv_id"], "job_id": final["job_id"], "status": final["status"],
            "hr_html": hr_html, "notice_html": notice,
            "decision": res.get("decision"), "total": res.get("total"),
            "required_zero": res.get("required_zero", []), "flagged_criteria": res.get("flagged_criteria", []),
            "outcome": fb.get("outcome"), "email": fb.get("email"), "email_mode": fb.get("mode"),
            "email_issues": fb.get("issues", []), "hr_summary": fb.get("hr_summary", ""),
            "explanation": res.get("explanation"), "review": res.get("review"),
            "lark": screening_payload(final),  # bản ghi đúng tên trường Base + thẻ thông báo, n8n ghi vào Lark
            "steps": final.get("steps", []), "seconds": final.get("seconds"), "run_file": final.get("saved_to")}


@app.get("/health")
def health():
    return {"status": "ok", "rubrics": {j: load_rubric(j).version for j in job_ids()},
            "assessor_model": config.ASSESSOR_MODEL, "feedback_mode": config.FEEDBACK_MODE,
            "review_mode": config.REVIEW_MODE, "reviewer_model": config.REVIEWER_MODEL,
            "token_configured": bool(config.API_TOKEN)}


class TriageRequest(BaseModel):
    subject: str = ""
    body: str = ""
    attachments: list[str] = Field(default_factory=list)  # tên các file đính kèm
    names: list[str] = Field(default_factory=list)        # tên người gửi, chỉ dùng để che trước khi gửi LLM


@app.post("/triage", dependencies=[Depends(require_token)])
def triage_email(req: TriageRequest):
    t = triage(req.subject, req.body[:MAX_BODY_CHARS], req.attachments, req.names, model=config.MODEL_SMALL)
    TRIAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(TRIAGE_LOG, "a", encoding="utf-8") as fh:  # không ghi tiêu đề, tên, email: tiêu đề có họ tên
        fh.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), **asdict(t)},
                            ensure_ascii=False) + "\n")
    notice = notice_html(f"Email cần người xem: {t.label}", [
        ("Tiêu đề", req.subject), ("Người gửi", SENDER), ("Phân loại", t.label), ("Lý do", t.reason),
        ("Tệp đính kèm", ", ".join(req.attachments) or "không có")], req.body) if t.action == "notify_hr" else None
    return {**asdict(t), "label": t.label, "notice_html": notice}


@app.post("/screen", dependencies=[Depends(require_token)])
def screen(file: UploadFile = File(...), position: str = Form(...), dry_run: bool = Form(False)):
    job_id = resolve_job_id(position)
    if not job_id:
        raise HTTPException(422, f"Chưa có rubric cho vị trí '{position}' (hỗ trợ: Data Analyst, Business Analyst)")
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED:
        raise HTTPException(415, f"Chỉ nhận file PDF hoặc DOCX, nhận được '{suffix or 'không rõ'}'")
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "File lớn hơn 5 MB")
    cv_id = "cv_" + hashlib.sha1(data).hexdigest()[:12]
    INCOMING.mkdir(parents=True, exist_ok=True)
    path = INCOMING / f"{cv_id}{suffix}"
    if not path.exists():
        path.write_bytes(data)
    if dry_run:
        return {"cv_id": cv_id, "job_id": job_id, "plan": graph.plan(str(path), job_id, config.FEEDBACK_MODE)}
    deps = graph.Deps(model=config.ASSESSOR_MODEL, feedback_mode=config.FEEDBACK_MODE)
    return _summary(graph.run(path, job_id, deps, cv_id=cv_id))


class FeedbackRequest(BaseModel):
    cv_id: str
    job_id: str
    outcome: Literal["pass", "reject"]  # quyết định của HR
    mode: Literal["template", "llm"] = "template"


def _known_job(job_id: str):
    if job_id not in job_ids():
        raise HTTPException(404, f"Vị trí '{job_id}' chưa có rubric đã duyệt")


@app.post("/feedback", dependencies=[Depends(require_token)])
def feedback(req: FeedbackRequest):
    _known_job(req.job_id)
    run_file = graph.RUNS_DIR / f"{req.cv_id}__{req.job_id}.json"
    if not re.fullmatch(r"[\w-]+", req.cv_id) or not run_file.exists():
        raise HTTPException(404, "Không tìm thấy lượt chấm của CV này")
    run = json.loads(run_file.read_text(encoding="utf-8"))
    if not run.get("result"):
        raise HTTPException(409, "CV này chưa được chấm (ví dụ: không đọc được chữ, cần xem tay), không soạn email tự động được")
    fb = draft_feedback(run["result"], load_rubric(req.job_id).title, req.outcome, mode=req.mode)
    run.update({"hr_decision": req.outcome, "feedback": fb, "status": "draft_waiting_hr"})
    run_file.write_text(json.dumps(run, ensure_ascii=False, indent=2), encoding="utf-8")
    title = load_rubric(req.job_id).title
    return {"cv_id": req.cv_id, "job_id": req.job_id, "status": "draft_waiting_hr", "outcome": req.outcome,
            "email": fb["email"], "email_mode": fb["mode"], "email_issues": fb["issues"],
            "hr_summary": fb["hr_summary"],
            "hr_html": hr_review_html(run["result"], title, req.cv_id, fb["hr_summary"], fb["email"])}


class AckRequest(BaseModel):
    job_id: str
    name: str = ""  # tên trong tiêu đề đúng mẫu; trống thì chào "bạn"


@app.post("/ack-email", dependencies=[Depends(require_token)])
def ack(req: AckRequest):
    """Thư xác nhận đã nhận hồ sơ (n8n gửi tự động ngay sau Triage, trước khi chấm). Không gọi LLM."""
    _known_job(req.job_id)
    return ack_email(load_rubric(req.job_id).title, req.name)


class RenderRequest(BaseModel):
    cv_id: str
    job_id: str
    name: str = ""       # tên ứng viên (chỉ khi lấy được từ tiêu đề đúng mẫu); trống thì chào "bạn"
    interview: str = ""  # thời gian phỏng vấn HR nhập, ví dụ "9h00 thứ Hai 27/10/2026"


@app.post("/render-email", dependencies=[Depends(require_token)])
def render_email(req: RenderRequest):
    _known_job(req.job_id)
    """Thư gửi ứng viên dạng HTML theo nhận diện Yspace từ bản nháp đã được HR duyệt (không gọi LLM).
    Thư mời có thêm link Google Calendar, Google Maps và file lịch .ics (base64) để n8n đính kèm."""
    run_file = graph.RUNS_DIR / f"{req.cv_id}__{req.job_id}.json"
    if not re.fullmatch(r"[\w-]+", req.cv_id) or not run_file.exists():
        raise HTTPException(404, "Không tìm thấy lượt chấm của CV này")
    fb = json.loads(run_file.read_text(encoding="utf-8")).get("feedback") or {}
    if not fb.get("email"):
        raise HTTPException(409, "CV này chưa có bản nháp thư")
    title = load_rubric(req.job_id).title
    out = candidate_email(fb["outcome"], fb["email"]["subject"], fb["email"]["body"], title, req.name, req.interview)
    # Thư mời đọc được giờ phỏng vấn: kèm nội dung sự kiện để n8n tạo lịch trên Lark Calendar, mời HR và
    # người phỏng vấn. Không đọc được giờ thì None (n8n báo HR tạo lịch tay).
    out["lark_event"] = None
    if out.get("interview_at"):
        c = company()
        out["lark_event"] = interview_event(datetime.fromisoformat(out["interview_at"]),
                                            int(c.get("interview_minutes", 60)), title, req.cv_id, req.name, c)
    return out


# ---------------------------------------------------------------------------
# Vị trí mới: HR nhập tên vị trí + JD vào bảng "Vị trí tuyển dụng" trên Lark; n8n gọi /positions/draft để
# Rubric Agent soạn rubric (TỐN API, gpt-4o), ghi từng tiêu chí ra bảng "Tiêu chí vị trí" cho HR xem/sửa.
# HR đổi trạng thái thành "HR duyệt" -> n8n gửi các dòng (đã sửa) tới /positions/approve -> rubric được kiểm tra
# và đưa vào data/rubric/: từ lúc đó Triage, /screen, Lark nhận vị trí mới, không sửa code.
# ---------------------------------------------------------------------------
# HR đính kèm file JD (PDF, DOCX, TXT) ở cột "File JD"; n8n xin link tải tạm của file từ Lark rồi gửi jd_url.
# API tự tải, trích chữ (Docling, không tốn API; PDF dạng ảnh thì OCR cục bộ) và chỉ soạn rubric khi JD đủ dài.
MIN_JD_CHARS = 300               # ít hơn: file trống, ảnh quá mờ hoặc không phải JD -> báo HR, không gọi Rubric Agent
MAX_JD_BYTES = 10 * 1024 * 1024
JD_EXTS = (".pdf", ".docx", ".txt", ".md")
JD_HOSTS = ("larksuite.com", "larkoffice.com", "larksuitecdn.com", "feishu.cn", "feishucdn.com")


class PositionDraftRequest(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    jd: str = Field("", description="Toàn văn JD (khi gọi trực tiếp, không qua file)")
    jd_url: str = Field("", description="Link tải tạm của file JD đính kèm trên Lark")
    jd_name: str = Field("", description="Tên file JD, để biết định dạng")
    jd_error: str = ""      # n8n không lấy được link tải từ Lark: lý do, để báo lại HR
    feedback: str = ""      # góp ý của HR khi yêu cầu soạn lại
    record_id: str = ""     # bản ghi vị trí trên Lark, để dòng tiêu chí liên kết về đúng vị trí


class PositionApproveRequest(BaseModel):
    job_id: str
    rows: list[dict] = Field(description="Các dòng bảng Tiêu chí vị trí (đã qua chỉnh sửa của HR)")
    aliases: str = Field("", description="Cột Tên gọi khác trên Lark (HR có thể sửa), cách nhau bằng dấu phẩy")


def _draft_path(job_id: str):
    if not re.fullmatch(r"[A-Z0-9_]+", job_id):
        raise HTTPException(422, "Mã vị trí không hợp lệ")
    return rubric_agent.DRAFT_DIR / f"{job_id}.json"


def _download(url: str) -> bytes:
    r = httpx.get(url, timeout=60, follow_redirects=True)
    r.raise_for_status()
    return r.content


def _jd_text(req: PositionDraftRequest, job_id: str) -> tuple[str, str]:
    """(văn bản JD, nguồn). Lỗi nào cũng trả 422 kèm lý do HR đọc hiểu được (n8n ghi vào cột Kết quả kiểm tra)."""
    if not req.jd_url:
        if req.jd.strip():
            return req.jd.strip(), "văn bản"
        raise HTTPException(422, "Chưa có file JD" + (f" (Lark báo: {req.jd_error})" if req.jd_error else
                                                      ": đính kèm file JD (PDF, DOCX) vào cột File JD"))
    ext = Path(req.jd_name).suffix.lower()
    if ext not in JD_EXTS:
        raise HTTPException(422, f"File JD '{req.jd_name}' chưa hỗ trợ: lưu lại dạng PDF hoặc DOCX rồi đính kèm lại")
    u = urlparse(req.jd_url)
    host = (u.hostname or "").lower()
    if u.scheme != "https" or not any(host == h or host.endswith("." + h) for h in JD_HOSTS):
        raise HTTPException(422, "Link file JD không phải link tải của Lark")
    try:
        data = _download(req.jd_url)
    except httpx.HTTPError as e:
        raise HTTPException(422, f"Không tải được file JD từ Lark ({type(e).__name__})")
    if len(data) > MAX_JD_BYTES:
        raise HTTPException(422, f"File JD quá lớn ({len(data) // 1024 // 1024} MB, tối đa 10 MB)")
    dest = config.JD_DIR / "files" / f"{job_id}{ext}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    if ext in (".txt", ".md"):
        return data.decode("utf-8", errors="replace").strip(), req.jd_name
    from src.parser import extract_text  # Docling nặng: chỉ nạp khi thật sự có file cần đọc
    try:
        return extract_text(dest).text.strip(), req.jd_name
    except Exception as e:
        raise HTTPException(422, f"Không đọc được file JD '{req.jd_name}' ({type(e).__name__}): file hỏng hoặc có mật khẩu")


@app.get("/positions", dependencies=[Depends(require_token)])
def positions():
    return [{"job_id": j, "title": load_rubric(j).title, "version": load_rubric(j).version,
             "aliases": load_rubric(j).aliases} for j in job_ids()]


@app.post("/positions/draft", dependencies=[Depends(require_token)])
def position_draft(req: PositionDraftRequest):
    req.title = clean_title(req.title)  # HR gõ "( Intern)" -> "(Intern)"
    job_id = rubric_agent.slug_job_id(req.title)
    if job_id in job_ids():
        raise HTTPException(409, f"Vị trí {job_id} đã đang tuyển (đã có rubric được duyệt)")
    path = _draft_path(job_id)
    jd, source = _jd_text(req, job_id)
    if len(jd) < MIN_JD_CHARS:
        raise HTTPException(422, f"JD chỉ đọc được {len(jd)} ký tự, cần ít nhất {MIN_JD_CHARS}: file có thể trống, "
                                 "là ảnh quá mờ hoặc không phải JD. Chưa gọi Rubric Agent.")
    prev = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    rubric, usage = rubric_agent.draft_rubric(jd, job_id, req.title.strip(), feedback=req.feedback)
    round_no = int(prev.get("draft_round", 0)) + 1
    rubric.update({"jd_text": jd, "jd_source": source, "draft_round": round_no, "usage": usage})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
    jd_md = f"---\njob_id: {job_id}\ntitle: {req.title.strip()}\nsource: {source}\n---\n{jd}"
    (config.JD_DIR / f"{job_id}.md").write_text(jd_md, encoding="utf-8")
    rows = rubric_agent.lark_rows(rubric, round_no)
    if req.record_id:
        for r in rows:
            r["Vị trí"] = [req.record_id]
    issues = rubric.get("agent_issues", [])
    return {"job_id": job_id, "title": rubric["title"], "round": round_no, "rows": rows, "issues": issues,
            "aliases": rubric.get("aliases", []), "usage": usage, "jd_chars": len(jd),
            "check": (f"JD đọc được {len(jd):,} ký tự. ".replace(",", ".")
                      + ("Đạt kiểm tra tự động" if not issues else "Cần HR xem: " + "; ".join(issues)))}


@app.post("/positions/approve", dependencies=[Depends(require_token)])
def position_approve(req: PositionApproveRequest):
    path = _draft_path(req.job_id)
    if not path.exists():
        raise HTTPException(404, f"Chưa có bản nháp rubric cho {req.job_id}")
    draft = json.loads(path.read_text(encoding="utf-8"))
    data = rubric_agent.apply_rows(draft, req.rows) if req.rows else draft
    names = [clean_title(a) for a in re.split(r"[,;\n]", req.aliases or "") if a.strip()]
    if names:  # HR sửa cột Tên gọi khác trên Lark: dùng danh sách của HR thay cho danh sách Rubric Agent soạn
        data = {**data, "aliases": list(dict.fromkeys(names))}
    try:
        target = rubric_agent.approve_data(data, draft.get("jd_text", ""))
    except FileExistsError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    r = load_rubric(req.job_id)
    return {"job_id": r.job_id, "title": r.title, "criteria": len(r.criteria), "aliases": r.aliases,
            "rubric_file": str(target)}
