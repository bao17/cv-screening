"""Dữ liệu cho Lark: cấu trúc 3 bảng Base, bản ghi kết quả chấm và thẻ thông báo cho HR (KHÔNG gọi API).

Python không ghi thẳng vào Lark: n8n ghi bằng node Lark (credential của app Lark nằm trong n8n). Python chỉ
chuẩn bị dữ liệu ĐÚNG tên trường để node Lark đưa nguyên khối vào, n8n không phải ghép dữ liệu.

- SCHEMA: tên, kiểu trường của 3 bảng. Workflow "Thiết lập Base" (scripts/build_n8n_workflow.py) tạo bảng từ đây,
  nên tên trường ở bảng và ở bản ghi luôn khớp nhau.
- screening_payload(): bản ghi Hồ sơ ứng tuyển, 9 dòng Điểm tiêu chí, 1 dòng Nhật ký, thẻ thông báo.
Họ tên, email ứng viên KHÔNG có ở đây (API không nhận): n8n tự thêm vào bản ghi Hồ sơ trước khi ghi.
"""
import time
from datetime import datetime, timedelta

from src.candidate import lark_fields
from src.rubric import job_ids

# Mã kiểu trường của Lark Base (bitable): 1 văn bản, 2 số, 3 chọn một, 5 ngày giờ, 7 hộp kiểm, 11 người,
# 15 đường link, 17 tệp đính kèm, 18 liên kết bảng
TEXT, NUMBER, SELECT, DATE, CHECKBOX, USER, URL, ATTACHMENT, LINK = 1, 2, 3, 5, 7, 11, 15, 17, 18
T_PROFILE, T_CRITERIA, T_LOG = "Hồ sơ ứng tuyển", "Điểm tiêu chí", "Nhật ký"
# Vị trí mới: HR nhập JD ở T_POSITION, Rubric Agent ghi tiêu chí nháp vào T_POS_CRITERIA để HR xem, sửa, duyệt
T_POSITION, T_POS_CRITERIA = "Vị trí tuyển dụng", "Tiêu chí vị trí"
# HR tạo dòng mới (trạng thái trống hoặc "Mới"), sau đó chỉ cần chọn "HR duyệt" hoặc "Làm lại"; còn lại do hệ thống
POSITION_STATUSES = ["Mới", "Đang soạn rubric", "Chờ HR duyệt", "HR duyệt", "Làm lại", "Đang tuyển", "Lỗi",
                     "Tạm dừng"]

DECISION_VI = {"pass": "Đạt", "review": "Sát ngưỡng", "reject": "Không đạt",
               "reject_flag": "Không đạt (thiếu tiêu chí bắt buộc)", "needs_review": "Cần HR xem (bị gắn cờ)"}
STATUS_VI = {"draft_waiting_hr": "Chờ duyệt", "waiting_hr_decision": "Cần HR quyết định", "manual_review": "Cần xem tay"}
STATUSES = list(STATUS_VI.values()) + ["Đã mời PV", "Đã gửi thư từ chối", "Đã hủy thư", "Đã PV", "Trúng tuyển", "Rớt"]
CARD_COLOR = {"pass": "green", "review": "orange", "needs_review": "orange", "reject": "grey", "reject_flag": "grey"}


def _select(*names):
    return {"options": [{"name": n} for n in names]}


# (tên trường, kiểu, thuộc tính). Trường đầu tiên là trường chính của bảng.
SCHEMA = {
    T_PROFILE: [
        ("Mã hồ sơ", TEXT, None), ("Ứng viên", TEXT, None), ("Email", TEXT, None), ("File CV", ATTACHMENT, None),
        # Thông tin ứng viên cho HR: tìm bằng quy tắc trong CV hoặc lấy từ hồ sơ đã trích (src/candidate.py)
        ("Số điện thoại", TEXT, None), ("Link hồ sơ", TEXT, None),
        ("Trường", TEXT, None), ("Chuyên ngành", TEXT, None), ("Năm tốt nghiệp", TEXT, None),
        ("Kinh nghiệm gần nhất", TEXT, None), ("Kỹ năng chính", TEXT, None), ("Chứng chỉ", TEXT, None),
        ("Ngôn ngữ CV", SELECT, _select("Tiếng Việt", "Tiếng Anh")),
        ("Nguồn ứng tuyển", SELECT, _select("Email", "Giới thiệu", "Mạng xã hội", "Khác")),
        ("Thư cảm ơn", CHECKBOX, None),  # đã gửi thư "đã nhận hồ sơ" tự động
        # bước duyệt đang chờ + link của nút duyệt (n8n ghi khi gửi thẻ) để thẻ nhắc việc có nút duyệt
        ("Bước chờ", SELECT, _select("Chọn kết quả", "Duyệt thư mời", "Duyệt thư từ chối")), ("Link duyệt", URL, None),
        ("Ghi chú HR", TEXT, None),
        ("Vị trí", SELECT, _select(*job_ids())), ("Ngày nộp", DATE, {"date_formatter": "yyyy/MM/dd HH:mm"}),
        ("Tổng điểm", NUMBER, {"formatter": "0.00"}), ("Đề xuất AI", SELECT, _select(*DECISION_VI.values())),
        ("Tiêu chí bắt buộc thiếu", TEXT, None), ("Bị gắn cờ", CHECKBOX, None),
        ("Trạng thái", SELECT, _select(*STATUSES)),
        ("Quyết định HR", SELECT, _select("Mời phỏng vấn", "Từ chối", "Không gửi")),
        ("Giờ duyệt", DATE, {"date_formatter": "yyyy/MM/dd HH:mm"}), ("Thời gian phỏng vấn", TEXT, None),
        ("Lịch phỏng vấn", URL, None), ("Giải thích", TEXT, None), ("Phản thực", TEXT, None), ("Tóm tắt cho HR", TEXT, None),
        ("Reviewer chấm lại", CHECKBOX, None), ("Cách đọc CV", SELECT, _select("docling", "vision")),
        ("Model chấm", TEXT, None), ("Thời gian chấm (giây)", NUMBER, {"formatter": "0.0"}),
        ("Token vào", NUMBER, {"formatter": "0"}), ("Token ra", NUMBER, {"formatter": "0"}),
    ],
    T_CRITERIA: [
        ("Tiêu chí", TEXT, None), ("Hồ sơ", LINK, {"table_id": "{" + T_PROFILE + "}", "multiple": False}),
        ("Mã hồ sơ", TEXT, None), ("Loại", SELECT, _select("Bắt buộc", "Ưu tiên")),
        ("Trọng số", NUMBER, {"formatter": "0"}), ("Điểm AI", NUMBER, {"formatter": "0"}),
        ("Điểm đóng góp", NUMBER, {"formatter": "0.00"}), ("SHAP", NUMBER, {"formatter": "0.00"}),
        ("Câu trích bằng chứng", TEXT, None), ("Còn thiếu để lên mức", TEXT, None),
        ("Cách chấm", SELECT, _select("LLM", "Quy tắc", "Không có bằng chứng")),
        ("Reviewer chấm lại", CHECKBOX, None), ("Điểm Reviewer", NUMBER, {"formatter": "0"}),
        ("Điểm phỏng vấn", NUMBER, {"formatter": "0"}),
    ],
    T_POSITION: [
        ("Vị trí", TEXT, None), ("File JD", ATTACHMENT, None),
        ("Trạng thái", SELECT, _select(*POSITION_STATUSES)), ("Góp ý của HR", TEXT, None),
        ("Mã vị trí", TEXT, None), ("Kết quả kiểm tra", TEXT, None), ("Số tiêu chí", NUMBER, {"formatter": "0"}),
        ("Lần soạn", NUMBER, {"formatter": "0"}), ("Tên gọi khác", TEXT, None),
        ("Ngày mở", DATE, {"date_formatter": "yyyy/MM/dd HH:mm"}),
        # Người được mời tự động vào lịch phỏng vấn của vị trí (cùng HR nhận thẻ duyệt)
        ("Người phỏng vấn", USER, {"multiple": True}),
    ],
    T_POS_CRITERIA: [
        ("Tiêu chí", TEXT, None), ("Vị trí", LINK, {"table_id": "{" + T_POSITION + "}", "multiple": False}),
        ("Mã vị trí", TEXT, None), ("Mã tiêu chí", TEXT, None), ("Loại", SELECT, _select("Bắt buộc", "Ưu tiên")),
        ("Trọng số", NUMBER, {"formatter": "0"}), ("Căn cứ trong JD", TEXT, None),
        ("Mức 1", TEXT, None), ("Mức 2", TEXT, None), ("Mức 3", TEXT, None),
        ("Từ khóa", TEXT, None), ("Từ đồng nghĩa", TEXT, None), ("Lần soạn", NUMBER, {"formatter": "0"}),
    ],
    T_LOG: [
        ("Sự kiện", TEXT, None), ("Hồ sơ", LINK, {"table_id": "{" + T_PROFILE + "}", "multiple": False}),
        ("Mã hồ sơ", TEXT, None), ("Ai", TEXT, None),
        ("Thời điểm", DATE, {"date_formatter": "yyyy/MM/dd HH:mm"}), ("Chi tiết", TEXT, None),
    ],
}


def table_body(table: str, linked_table_id: str = "") -> dict:
    """Body cho API tạo bảng (kèm trường). Trường liên kết trỏ tới bảng Hồ sơ đã tạo trước (linked_table_id)."""
    fields = []
    for name, ftype, prop in SCHEMA[table]:
        f = {"field_name": name, "type": ftype}
        if prop:
            f["property"] = {**prop, "table_id": linked_table_id} if ftype == LINK else prop
        fields.append(f)
    return {"table": {"name": table, "default_view_name": "Tất cả", "fields": fields}}


def _now_ms() -> int:
    return int(time.time() * 1000)


def screening_payload(final: dict) -> dict:
    """Từ kết quả graph.run: bản ghi cho 3 bảng + thẻ thông báo. Dùng trong /screen."""
    res, fb = final.get("result") or {}, final.get("feedback") or {}
    exp = res.get("explanation") or {}
    cf = (exp.get("counterfactual_to_pass") or exp.get("counterfactual_to_fail") or [None])[0]
    usage = res.get("usage", {})
    parse = next((s for s in final.get("steps", []) if s["node"] == "parse"), {})
    decision = res.get("decision")
    record = {
        "Mã hồ sơ": final["cv_id"], "Vị trí": final["job_id"], "Ngày nộp": _now_ms(),
        "Trạng thái": STATUS_VI.get(final.get("status"), "Chờ duyệt"),
        "Tóm tắt cho HR": fb.get("hr_summary", ""), "Thời gian chấm (giây)": final.get("seconds") or 0,
        "Cách đọc CV": parse.get("read_method", "docling"),
    }
    record.update(lark_fields(final.get("parsed")))  # họ tên, SĐT, trường, kỹ năng... (không qua LLM)
    if res:
        record.update({
            "Tổng điểm": res["total"], "Đề xuất AI": DECISION_VI.get(decision, decision),
            "Tiêu chí bắt buộc thiếu": ", ".join(res.get("required_zero", [])),
            "Bị gắn cờ": bool(res.get("flagged_criteria")), "Giải thích": exp.get("text", ""),
            "Phản thực": ", ".join(f"{x['criterion_id']} {x['from']}→{x['to']}" for x in cf["changes"]) if cf else "",
            "Reviewer chấm lại": bool((res.get("review") or {}).get("reviewed")), "Model chấm": res.get("model", ""),
            "Token vào": usage.get("input_tokens", 0), "Token ra": usage.get("output_tokens", 0)})
    shap = {c["criterion_id"]: c for c in exp.get("contributions", [])}
    criteria = []
    for r in res.get("criteria", []):
        c, rv = shap.get(r["criterion_id"], {}), r.get("review")
        row = {"Tiêu chí": f"{r['criterion_id']} {r['name']}", "Mã hồ sơ": final["cv_id"],
               "Loại": "Bắt buộc" if r["type"] == "required" else "Ưu tiên", "Trọng số": r["weight"],
               "Điểm AI": r["score"], "Điểm đóng góp": c.get("points", 0), "SHAP": c.get("shap", 0),
               "Câu trích bằng chứng": c.get("evidence", ""), "Còn thiếu để lên mức": c.get("missing_for_next", ""),
               "Cách chấm": {"llm": "LLM", "rule": "Quy tắc"}.get(r["method"], "Không có bằng chứng"),
               "Reviewer chấm lại": bool(rv)}
        if rv and rv.get("reviewer_score") is not None:
            row["Điểm Reviewer"] = rv["reviewer_score"]
        criteria.append(row)
    log = {"Sự kiện": f"AI chấm {res['total']} điểm, đề xuất {DECISION_VI.get(decision, decision)}" if res
           else "Không chấm được, chuyển HR xem tay",
           "Mã hồ sơ": final["cv_id"], "Ai": "Hệ thống", "Thời điểm": _now_ms(),
           "Chi tiết": f"{len(criteria)} tiêu chí; {final.get('seconds')} giây"}
    return {"record": record, "criteria": criteria, "log": log, "card": hr_card(final, record)}


def _num(x: float, sign: bool = False) -> str:
    """Số kiểu Việt Nam: dấu phẩy thập phân, dấu trừ thật (−)."""
    t = f"{x:+.1f}" if sign else f"{x:.1f}".rstrip("0").rstrip(".")
    return t.replace(".", ",").replace("-", "−")


def _short(text: str, n: int = 90) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _md(text: str) -> dict:
    return {"tag": "div", "text": {"tag": "lark_md", "content": text}}


REASON_VI = {"pass": "Điểm vượt ngưỡng đạt.", "review": "Điểm sát ngưỡng, HR nên xem CV rồi quyết định.",
             "reject": "Điểm dưới ngưỡng đạt.",
             "reject_flag": "Thiếu tiêu chí bắt buộc, nên không đạt dù tổng điểm thế nào.",
             "needs_review": "Reviewer chấm khác AI ở tiêu chí ảnh hưởng tới kết quả, cần HR xem."}


def hr_card(final: dict, record: dict) -> dict:
    """Thẻ tin nhắn Lark báo HR có hồ sơ mới. Bố cục: số liệu chính -> vì sao -> điểm mạnh -> còn yếu -> cần gì
    để đạt. Mỗi ý một dòng, câu trích ngắn gọn; chi tiết đủ từng tiêu chí nằm ở bảng Điểm tiêu chí."""
    res = final.get("result") or {}
    decision = res.get("decision", "manual_review")
    verdict = record.get("Đề xuất AI", "Cần xem tay")
    title = f"Hồ sơ mới · {final['job_id']} · {verdict}"
    elements = [{"tag": "div", "fields": [
        {"is_short": True, "text": {"tag": "lark_md", "content": "**Tổng điểm**\n"
                                    + (f"{_num(res['total'])}/100" if res else "Chưa chấm")}},
        {"is_short": True, "text": {"tag": "lark_md", "content": f"**Đề xuất AI**\n{verdict}"}},
        {"is_short": True, "text": {"tag": "lark_md", "content": f"**Trạng thái**\n{record['Trạng thái']}"}},
        {"is_short": True, "text": {"tag": "lark_md", "content": f"**Mã hồ sơ**\n{final['cv_id']}"}}]}]
    if not res:
        elements += [{"tag": "hr"}, _md("**Vì sao cần HR xem**\n" + (record.get("Tóm tắt cho HR")
                                                                       or "Không đọc được CV, cần xem tay."))]
    else:
        exp = res.get("explanation") or {}
        scores = {r["criterion_id"]: r["score"] for r in res.get("criteria", [])}
        contrib = [{**c, "score": c.get("score", scores.get(c["criterion_id"], 0)),
                    "name": c.get("name", c["criterion_id"])} for c in exp.get("contributions", [])]
        flagged = res.get("flagged_criteria") or []
        why = [("Reviewer chấm khác AI ở " + ", ".join(flagged) + ", đều là tiêu chí ảnh hưởng tới kết quả, "
                "nên cần HR xem.") if decision == "needs_review" and flagged else REASON_VI.get(decision, "")]
        if res.get("required_zero"):
            why.append("Thiếu tiêu chí bắt buộc: " + ", ".join(res["required_zero"]) + ".")
        if flagged and decision != "needs_review":
            why.append("Reviewer chấm khác AI ở: " + ", ".join(flagged) + ".")
        if exp.get("base_value") is not None:
            diff = res["total"] - exp["base_value"]
            why.append(f"So với mức tham chiếu {_num(exp['base_value'])} điểm ({exp.get('reference', 'hồ sơ đã chấm')}): "
                       f"{'cao hơn' if diff >= 0 else 'thấp hơn'} {_num(abs(diff))} điểm.")
        elements += [{"tag": "hr"}, _md("**Vì sao**\n" + "\n".join(w for w in why if w))]
        good = sorted((c for c in contrib if c.get("shap", 0) > 0.05), key=lambda c: -c["shap"])[:3]
        bad = sorted((c for c in contrib if c.get("shap", 0) < -0.05), key=lambda c: c["shap"])[:3]
        if good:
            elements.append(_md("**Điểm mạnh**\n" + "\n".join(
                f"✅ **{c.get('name', c['criterion_id'])}** · mức {c['score']}/3 ({_num(c['shap'], True)})"
                + (f"\n     _“{_short(c.get('evidence'))}”_" if c.get("evidence") else "") for c in good)))
        if bad:
            elements.append(_md("**Còn yếu**\n" + "\n".join(
                f"⚠️ **{c.get('name', c['criterion_id'])}** · mức {c['score']}/3 ({_num(c['shap'], True)})"
                + (f"\n     Còn thiếu: {_short(c['missing_for_next'])}" if c.get("missing_for_next")
                   else "\n     Không thấy bằng chứng trong CV" if not c.get("evidence") else "") for c in bad)))
        cf = (exp.get("counterfactual_to_pass") or [None])[0]
        if cf and decision != "pass":
            steps = ", ".join(f"{x.get('name', x['criterion_id'])} từ mức {x['from']} lên {x['to']}" for x in cf["changes"])
            gain = f" thì được {_num(cf['new_total'])} điểm" if cf.get("new_total") is not None else " thì đạt"
            elements.append(_md(f"**Cần gì để đạt**\nNâng {steps}{gain}."))
    elements.append({"tag": "note", "elements": [{"tag": "plain_text", "content":
                     "Đủ bằng chứng từng tiêu chí ở bảng Điểm tiêu chí trên Lark Base."}]})
    return {"config": {"wide_screen_mode": True},
            "header": {"template": CARD_COLOR.get(decision, "blue"), "title": {"tag": "plain_text", "content": title}},
            "elements": elements}


# ---------------------------------------------------------------------------
# Lịch phỏng vấn trên Lark Calendar: n8n tạo sự kiện trong lịch của bot rồi mời HR và người phỏng vấn
# (Lark tự gửi lời mời và nhắc lịch cho người được mời). Python chỉ dựng nội dung sự kiện.
# ---------------------------------------------------------------------------
INTERVIEW_REMINDERS = [1440, 60]  # nhắc trước 1 ngày và trước 1 giờ (phút)


def interview_event(start: datetime, minutes: int, job_title: str, cv_id: str, name: str = "",
                    company: dict | None = None) -> dict:
    """Body cho API tạo sự kiện Lark (calendar/v4 events). Tên ứng viên chỉ hiện với HR và người phỏng vấn
    (sự kiện riêng tư trong lịch công ty), không gửi cho LLM."""
    c = company or {}
    who = name or "ứng viên"
    end = start + timedelta(minutes=minutes)
    lines = [f"Ứng viên: {who}", f"Vị trí: {job_title}", f"Mã hồ sơ: {cv_id}",
             "Kết quả chấm, điểm từng tiêu chí và file CV: bảng Hồ sơ ứng tuyển trên Lark Base (tìm theo mã hồ sơ).",
             "Ứng viên đã nhận thư mời kèm file lịch .ics qua email."]
    ev = {"summary": f"Phỏng vấn {who} – {job_title}", "description": "\n".join(lines),
          "start_time": {"timestamp": str(int(start.timestamp())), "timezone": "Asia/Ho_Chi_Minh"},
          "end_time": {"timestamp": str(int(end.timestamp())), "timezone": "Asia/Ho_Chi_Minh"},
          "visibility": "private", "attendee_ability": "can_modify_event", "free_busy_status": "busy",
          "reminders": [{"minutes": m} for m in INTERVIEW_REMINDERS], "need_notification": True}
    if c.get("address"):
        ev["location"] = {"name": c.get("name", ""), "address": c["address"]}
    return ev
