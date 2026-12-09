"""Feedback Agent: soạn BẢN NHÁP email đậu/rớt cho ứng viên và tóm tắt cho HR từ kết quả chấm điểm.

Nguyên tắc:
- Chỉ là bản nháp: HR duyệt trong n8n rồi mới gửi. Hệ thống không tự gửi.
- Thư gửi ỨNG VIÊN trung tính: chỉ báo kết quả (mời phỏng vấn / chưa phù hợp), KHÔNG nêu nhận xét hồ sơ,
  tiêu chí, điểm mạnh hay lý do đậu/rớt (yêu cầu ngày 09/11/2026: lý do đánh giá là thông tin nội bộ).
  Điểm mạnh, điểm còn thiếu kèm câu trích chỉ nằm trong tóm tắt cho HR.
- Không nhắc điểm số nội bộ, AI, rubric; không nhắc tuổi, giới tính, quê quán...
- Không gửi tên ứng viên cho LLM: lời chào là "Chào bạn," (n8n có thể thay bằng tên lấy từ email).

Hai chế độ:
- template: mẫu cố định, KHÔNG gọi API.
- llm: LLM viết thư trung tính cho tự nhiên (chỉ biết vị trí và kết quả), có kiểm tra cơ học, sai thì quay về
  mẫu cố định (TỐN API).
"""
import re
import time

from pydantic import BaseModel, Field

from src import config

FORBIDDEN = ["tuổi", "giới tính", "quê quán", "hôn nhân", "tôn giáo", "dân tộc", "ngoại hình",
             "rubric", "điểm số", "trí tuệ nhân tạo", "mô hình ngôn ngữ"]
OUTCOMES = ("pass", "reject")


class EmailDraft(BaseModel):
    subject: str = Field(description="Tiêu đề email, tiếng Việt, ngắn gọn")
    body: str = Field(description="Nội dung email tiếng Việt, lịch sự, không quá 200 chữ")


def outcome_of(decision: str) -> str | None:
    """Quyết định của hệ thống -> loại email. None = cần HR quyết định trước khi soạn email."""
    return {"pass": "pass", "reject": "reject", "reject_flag": "reject"}.get(decision)


def collect_points(result: dict, k: int = 3) -> tuple[list[dict], list[dict]]:
    """Điểm mạnh (điểm >= 2, kèm câu trích) và điểm còn thiếu (tiêu chí bắt buộc điểm thấp đứng trước).

    Với điểm còn thiếu, `expected` là yêu cầu nguyên văn trong JD (chính xác, công khai, dùng được trong email),
    còn `assessor_note` là ghi chú của Assessor (có thể sai, chỉ đưa vào tóm tắt cho HR).
    """
    from src.rubric import load_rubric

    rubric = load_rubric(result["job_id"])
    rows = result["criteria"]
    strengths = []
    for r in sorted((r for r in rows if r["score"] >= 2), key=lambda r: (-r["score"], -r["weight"])):
        lv = next((x for x in r["assessment"]["levels"] if x["level"] == r["score"]), None)
        quote = lv["quotes"][0]["text"] if lv and lv["quotes"] else ""
        strengths.append({"criterion": r["name"], "evidence": quote})
    gaps = []
    for r in sorted((r for r in rows if r["score"] <= 1),
                    key=lambda r: (r["type"] != "required", r["score"], -r["weight"])):
        nxt = next((x for x in r["assessment"]["levels"] if x["level"] == r["score"] + 1), None)
        gaps.append({"criterion": r["name"], "required": r["type"] == "required",
                     "expected": rubric.get(r["criterion_id"]).jd_evidence,
                     "assessor_note": (nxt or {}).get("missing") or ""})
    return strengths[:k], gaps[:k]


def template_email(outcome: str, job_title: str, company: str = config.COMPANY_NAME) -> EmailDraft:
    """Mẫu cố định, trung tính (không nêu lý do đánh giá), không gọi API."""
    sign = f"\n\nTrân trọng,\nBộ phận Tuyển dụng {company}"
    if outcome == "pass":
        body = (f"Chào bạn,\n\nCảm ơn bạn đã quan tâm và ứng tuyển vị trí {job_title} tại {company}. "
                f"Chúng tôi trân trọng mời bạn tham gia vòng phỏng vấn vào [thời gian phỏng vấn].\n\n"
                f"Buổi phỏng vấn là dịp để hai bên trao đổi kỹ hơn về công việc, môi trường làm việc và định hướng "
                f"của bạn. Bạn vui lòng phản hồi email này để xác nhận tham gia.{sign}")
        return EmailDraft(subject=f"[{company}] Mời phỏng vấn vị trí {job_title}", body=body)
    body = (f"Chào bạn,\n\nCảm ơn bạn đã dành thời gian quan tâm và ứng tuyển vị trí {job_title} tại {company}. "
            f"Sau khi cân nhắc, chúng tôi rất tiếc chưa thể tiếp tục với hồ sơ của bạn ở đợt tuyển dụng này.\n\n"
            f"Chúng tôi trân trọng sự quan tâm của bạn dành cho {company} và mong có dịp đồng hành cùng bạn ở "
            f"những cơ hội phù hợp hơn trong tương lai. Chúc bạn nhiều sức khỏe và thành công.{sign}")
    return EmailDraft(subject=f"[{company}] Kết quả ứng tuyển vị trí {job_title}", body=body)


SYSTEM_PROMPT = """Bạn là chuyên viên tuyển dụng, viết email phản hồi cho ứng viên bằng tiếng Việt.
Quy tắc:
1. Chỉ thông báo kết quả. KHÔNG nhận xét hồ sơ, KHÔNG nêu kỹ năng, tiêu chí, điểm mạnh, điểm còn thiếu
   hay lý do vì sao được mời / chưa phù hợp.
2. Không nhắc điểm số, thang điểm, rubric, AI hay hệ thống tự động.
3. Không nhắc tuổi, giới tính, quê quán, hôn nhân, tôn giáo, dân tộc, ngoại hình.
4. Mở đầu bằng "Chào bạn,". Kết thúc bằng "Trân trọng," và tên bộ phận tuyển dụng được cung cấp.
5. Email mời phỏng vấn giữ nguyên cụm "[thời gian phỏng vấn]" để HR điền.
6. Lịch sự, ấm áp, ngắn gọn, khoảng 80–150 chữ."""


def llm_email(outcome: str, job_title: str, runner=None, model: str | None = None,
              company: str = config.COMPANY_NAME) -> tuple[EmailDraft, dict]:
    """LLM viết email trung tính (TỐN API). LLM chỉ biết vị trí và kết quả, không thấy kết quả chấm."""
    if runner is None:
        from src.llm import structured
        runner = structured(model or config.MODEL_SMALL, EmailDraft, temperature=0.3)
    kind = "MỜI PHỎNG VẤN" if outcome == "pass" else "TỪ CHỐI LỊCH SỰ"
    points = f"Loại email: {kind}\nVị trí: {job_title}\nCông ty: {company}\nBộ phận tuyển dụng: Bộ phận Tuyển dụng {company}"
    t0 = time.perf_counter()
    out = runner.invoke([("system", SYSTEM_PROMPT), ("human", points)])
    if out.get("parsing_error"):
        raise RuntimeError(f"Feedback trả sai schema: {out['parsing_error']}")
    u = getattr(out["raw"], "usage_metadata", None) or {}
    return out["parsed"], {"calls": 1, "input_tokens": u.get("input_tokens", 0),
                           "output_tokens": u.get("output_tokens", 0), "seconds": round(time.perf_counter() - t0, 2)}


def check_email(draft: EmailDraft, outcome: str) -> list[str]:
    """Kiểm tra cơ học bản nháp trước khi đưa HR (không API)."""
    text = f"{draft.subject}\n{draft.body}".lower()
    issues = [f"Nhắc tới nội dung không được phép: '{w}'" for w in FORBIDDEN
              if re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text)]
    # Điểm nội bộ dạng "2/3", "85/100", "3 điểm" (không bắt nhầm ngày "07/2024")
    if re.search(r"(?<![\d/])\d+([.,]\d+)?\s*/\s*(3|100)(?![\d/])|\d+([.,]\d+)?\s*điểm(?!\w)", text):
        issues.append("Có vẻ nhắc điểm số nội bộ")
    if outcome == "reject" and re.search(r"(trúng tuyển|mời (bạn )?(tham gia )?(vòng )?phỏng vấn)", text):
        issues.append("Email từ chối nhưng có câu mời phỏng vấn / trúng tuyển")
    if outcome == "pass" and "[thời gian phỏng vấn]" not in draft.body:
        issues.append("Email mời phỏng vấn thiếu chỗ để HR điền [thời gian phỏng vấn]")
    # Thư gửi ứng viên không nêu nhận xét, lý do đánh giá hồ sơ (thư mời từng nêu điểm còn thiếu, chạy thật 18/10/2026)
    if re.search(r"chưa thể hiện|còn thiếu|chưa đáp ứng|điểm mạnh|đánh giá cao|tiêu chí|thế mạnh|kinh nghiệm (về|với|trong)"
                 r"|kỹ năng|(vì|do) (cv|hồ sơ)", text):
        issues.append("Thư gửi ứng viên không được nêu nhận xét hồ sơ hay lý do đậu/rớt")
    if not 200 <= len(draft.body) <= 2500:
        issues.append(f"Độ dài nội dung bất thường: {len(draft.body)} ký tự")
    return issues


def hr_summary(result: dict, strengths: list[dict], gaps: list[dict]) -> str:
    """Tóm tắt cho HR khi duyệt (không API)."""
    lines = [f"Đề xuất: {result['decision']} | tổng {result['total']}/100 (rubric {result['rubric_version']})"]
    if result["required_zero"]:
        lines.append("Thiếu tiêu chí bắt buộc: " + ", ".join(result["required_zero"]))
    if result["flagged_criteria"]:
        lines.append("Cần xem kỹ (bị gắn cờ): " + ", ".join(
            f"{r['criterion_id']} [{', '.join(r['flags'])}]" for r in result["criteria"] if r["flags"]))
    for r in result["criteria"]:  # kết quả kiểm tra chéo của Reviewer Agent
        rv = r.get("review")
        if rv and rv.get("error"):
            lines.append(f"Reviewer lỗi khi chấm lại {r['criterion_id']} ({rv['error']}): giữ điểm Assessor mức "
                         f"{rv['assessor_score']}, cần HR xem.")
        elif rv and not rv["agree"]:
            lines.append(f"Reviewer ({rv['model']}) chấm {r['criterion_id']} mức {rv['reviewer_score']}, "
                         f"Assessor mức {rv['assessor_score']}: {rv['reasoning'][:120]}")
    lines += [f"+ {s['criterion']}: \"{s['evidence'][:120]}\"" for s in strengths]
    lines += [f"- {g['criterion']} (ghi chú Assessor: {g['assessor_note'][:120]})" for g in gaps]
    if result.get("explanation"):
        lines += ["", result["explanation"]["text"]]
    return "\n".join(lines)


def draft_feedback(result: dict, job_title: str, outcome: str, mode: str = "template", runner=None,
                   model: str | None = None) -> dict:
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome phải là một trong {OUTCOMES}")
    strengths, gaps = collect_points(result)  # chỉ dùng cho tóm tắt HR, không đưa vào thư gửi ứng viên
    usage = {"calls": 0}
    if mode == "llm":
        draft, usage = llm_email(outcome, job_title, runner=runner, model=model)
        issues = check_email(draft, outcome)
        if issues:  # LLM viết sai quy tắc -> dùng mẫu cố định, ghi lại lý do
            fallback = template_email(outcome, job_title)
            return {"outcome": outcome, "mode": "template_fallback", "email": fallback.model_dump(),
                    "rejected_llm_email": draft.model_dump(), "issues": issues, "usage": usage,
                    "hr_summary": hr_summary(result, strengths, gaps), "status": "draft_waiting_hr"}
    else:
        draft = template_email(outcome, job_title)
    return {"outcome": outcome, "mode": mode, "email": draft.model_dump(), "issues": check_email(draft, outcome),
            "usage": usage, "hr_summary": hr_summary(result, strengths, gaps), "status": "draft_waiting_hr"}
