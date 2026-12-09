"""Email HTML theo nhận diện Yspace (KHÔNG gọi API).

- candidate_email(): thư gửi ứng viên. Nội dung chữ vẫn do Feedback Agent soạn (đã qua bước kiểm tra), file này
  chỉ đặt nội dung vào khung HTML: thư mời có thẻ lịch phỏng vấn, nút "Thêm vào Google Calendar", "Chỉ đường"
  (Google Maps theo toạ độ văn phòng) và file lịch .ics đính kèm; thư từ chối có khung lời cảm ơn, giữ kết nối.
- hr_review_html(): nội dung email duyệt gửi HR (điểm, đề xuất, điểm mạnh có câu trích, điểm còn thiếu,
  giải thích SHAP/phản thực, bản xem trước thư gửi ứng viên).
- notice_html(): email báo HR (CV cần xem tay, email cần người đọc...).

Email không chạy được bản đồ tương tác (Gmail chặn script, iframe), nên địa điểm là thẻ địa chỉ kèm nút mở
Google Maps. Toàn bộ style viết inline, bố cục bằng bảng để hiển thị đúng trên Gmail, Outlook, điện thoại.
Thông tin công ty (địa chỉ, toạ độ, hotline, màu) ở data/company.json.
"""
import base64
import html
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from urllib.parse import quote, urlencode

from src import config

COMPANY_FILE = config.DATA_DIR / "company.json"
VN = timezone(timedelta(hours=7))
WEEKDAYS = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ nhật"]
FONT = "font-family:'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
DECISION_STYLE = {  # nhãn, màu chữ, màu nền
    "pass": ("Đạt", "#0F6E56", "#E1F5EE"), "review": ("Sát ngưỡng", "#854F0B", "#FAEEDA"),
    "needs_review": ("Cần HR xem", "#854F0B", "#FAEEDA"), "reject": ("Không đạt", "#444441", "#F1EFE8"),
    "reject_flag": ("Không đạt – thiếu tiêu chí bắt buộc", "#791F1F", "#FCEBEB"),
}


@lru_cache(maxsize=1)
def company() -> dict:
    return json.loads(COMPANY_FILE.read_text(encoding="utf-8"))


def esc(s) -> str:
    return html.escape(str(s or ""))


def maps_url(c: dict | None = None) -> str:
    c = c or company()
    if c.get("lat") is not None and c.get("lng") is not None:
        return f"https://www.google.com/maps/search/?api=1&query={c['lat']},{c['lng']}"
    return "https://www.google.com/maps/search/?api=1&query=" + quote(c.get("address") or c["name"])


# ---------------------------------------------------------------------------
# Thời gian phỏng vấn: HR nhập tự do trong email duyệt ("9h00 thứ Hai 27/10/2026", "14:30 05/11")
# ---------------------------------------------------------------------------
def parse_interview(text: str, now: datetime | None = None) -> datetime | None:
    """Đọc giờ + ngày từ chữ HR nhập. Không đọc được thì trả None (thư vẫn gửi, chỉ không có nút lịch)."""
    if not text:
        return None
    t = text.lower()
    d = re.search(r"(?<!\d)(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?(?!\d)", t)
    h = re.search(r"(?<![\d/.-])(\d{1,2})\s*(?:h|g|giờ|:)\s*(\d{2})?(?![\d/])", t)
    if not h:  # "9 2/12/2026": chỉ gõ số giờ rồi tới ngày
        h = re.search(r"^\s*(\d{1,2})()\s+(?=\d{1,2}[/.-]\d{1,2})", t)
    if not d or not h:
        return None
    now = now or datetime.now(VN)
    day, month = int(d.group(1)), int(d.group(2))
    year = int(d.group(3)) if d.group(3) else now.year
    year += 2000 if year < 100 else 0
    hour, minute = int(h.group(1)), int(h.group(2) or 0)
    if ("chiều" in t or "pm" in t) and hour < 12:
        hour += 12
    try:
        dt = datetime(year, month, day, hour, minute, tzinfo=VN)
    except ValueError:
        return None
    if not d.group(3) and dt < now - timedelta(days=1):  # không ghi năm và ngày đã qua -> năm sau
        dt = dt.replace(year=year + 1)
    return dt


def fmt_vn(dt: datetime) -> str:
    return f"{dt:%H:%M}, {WEEKDAYS[dt.weekday()]} {dt:%d/%m/%Y}"


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def gcal_url(dt: datetime, minutes: int, title: str, details: str, location: str) -> str:
    return "https://calendar.google.com/calendar/render?" + urlencode({
        "action": "TEMPLATE", "text": title, "details": details, "location": location,
        "dates": f"{_utc(dt)}/{_utc(dt + timedelta(minutes=minutes))}"})


def ics_file(dt: datetime, minutes: int, title: str, details: str, location: str, organizer: str) -> str:
    """File lịch chuẩn iCalendar (Outlook, Apple Calendar, Google, Lark Calendar mở được), nhắc trước 1 giờ."""
    def v(s):
        return str(s).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Yspace//Sang loc CV//VI", "METHOD:PUBLISH",
             "BEGIN:VEVENT", f"UID:{uuid.uuid4()}@yspace.vn", f"DTSTAMP:{_utc(datetime.now(VN))}",
             f"DTSTART:{_utc(dt)}", f"DTEND:{_utc(dt + timedelta(minutes=minutes))}", f"SUMMARY:{v(title)}",
             f"DESCRIPTION:{v(details)}", f"LOCATION:{v(location)}", f"ORGANIZER;CN=Yspace:mailto:{organizer}",
             "BEGIN:VALARM", "TRIGGER:-PT1H", "ACTION:DISPLAY", f"DESCRIPTION:{v(title)}", "END:VALARM",
             "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"


# ---------------------------------------------------------------------------
# Khung email
# ---------------------------------------------------------------------------
def button(label: str, href: str, primary: bool = True) -> str:
    c = company()["colors"]
    style = (f"background:{c['accent']};color:#ffffff;border:1px solid {c['accent']}" if primary
             else f"background:#ffffff;color:{c['primary']};border:1px solid {c['primary']}")
    return (f'<a href="{esc(href)}" style="{style};display:inline-block;padding:10px 18px;border-radius:8px;'
            f'text-decoration:none;font-size:14px;font-weight:600;margin:4px 8px 4px 0;{FONT}">{esc(label)}</a>')


def layout(preheader: str, inner: str) -> str:
    """Khung chung: dải tiêu đề xanh Yspace, viền hồng, nội dung trắng, chân trang liên hệ."""
    c = company()
    col = c["colors"]
    contact = " · ".join(esc(x) for x in (c.get("hr_email"), c.get("phone"), c.get("website", "").replace("https://", "")) if x)
    return f"""<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:{col['soft']};{FONT}">
<span style="display:none;max-height:0;overflow:hidden;opacity:0">{esc(preheader)}</span>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{col['soft']};padding:24px 12px">
<tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #E3EAF6">
<tr><td style="background:{col['primary']};padding:20px 28px">
  <table role="presentation" width="100%"><tr>
  <td style="color:#ffffff;font-size:24px;font-weight:700;letter-spacing:.5px;{FONT}">{esc(c['name'])}</td>
  <td align="right" style="color:{col['light']};font-size:12px;{FONT}">{esc(c.get('tagline', ''))}</td>
  </tr></table></td></tr>
<tr><td style="background:{col['accent']};height:4px;line-height:4px;font-size:0">&nbsp;</td></tr>
<tr><td style="padding:28px 28px 8px;color:#1F2A3D;font-size:15px;line-height:1.65;{FONT}">{inner}</td></tr>
<tr><td style="padding:16px 28px 24px;border-top:1px solid #EEF2F8;color:#6B778C;font-size:12px;line-height:1.6;{FONT}">
  {esc(c['name'])} – Bộ phận Tuyển dụng<br>{contact}
</td></tr></table></td></tr></table></body></html>"""


def badge(text: str, fg: str, bg: str) -> str:
    return (f'<span style="display:inline-block;background:{bg};color:{fg};font-size:12px;font-weight:600;'
            f'letter-spacing:.4px;padding:4px 10px;border-radius:999px">{esc(text)}</span>')


def _paragraphs(text: str) -> str:
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    return "".join(f'<p style="margin:0 0 14px">{esc(b).replace(chr(10), "<br>")}</p>' for b in blocks)


def _strip_greeting_and_signature(body: str) -> str:
    """Bỏ lời chào đầu và chữ ký cuối do Feedback Agent viết: khung HTML có lời chào, chữ ký riêng."""
    lines = body.strip().splitlines()
    if lines and re.match(r"^(chào|kính gửi|thân gửi)\b", lines[0].strip(), re.I):
        lines = lines[1:]
    cut = next((i for i, l in enumerate(lines) if re.match(r"^(trân trọng|thân mến|best regards)", l.strip(), re.I)), None)
    return "\n".join(lines[:cut] if cut is not None else lines).strip()


# ---------------------------------------------------------------------------
# Thư xác nhận đã nhận hồ sơ: gửi TỰ ĐỘNG ngay khi Triage Agent xác định email là hồ sơ ứng tuyển (trước khi
# chấm). Nội dung cố định, không gọi LLM, không nói gì về kết quả; HR không cần duyệt.
# ---------------------------------------------------------------------------
def ack_email(job_title: str, name: str = "") -> dict:
    c = company()
    col = c["colors"]
    days = int(c.get("reply_days", 5))
    greet = f"Chào {name}," if name else "Chào bạn,"
    paras = [f"Cảm ơn bạn đã quan tâm và gửi hồ sơ ứng tuyển vị trí {job_title} tại {c['name']}. "
             "Chúng tôi xác nhận đã nhận được hồ sơ của bạn.",
             f"Bộ phận Tuyển dụng sẽ xem xét hồ sơ và phản hồi kết quả qua email trong khoảng {days} ngày làm việc. "
             "Nếu hồ sơ phù hợp, bạn sẽ nhận được thư mời phỏng vấn kèm thời gian và địa điểm cụ thể.",
             "Bạn không cần gửi lại hồ sơ. Nếu muốn bổ sung thông tin, bạn có thể trả lời trực tiếp email này."]
    signature = (f'<p style="margin:18px 0 6px">Trân trọng,<br><strong style="color:{col["primary"]}">'
                 f'Bộ phận Tuyển dụng {esc(c["name"])}</strong></p>')
    inner = (badge("ĐÃ NHẬN HỒ SƠ", col["primary"], col["light"])
             + f'<h1 style="margin:14px 0 6px;font-size:22px;line-height:1.35;color:{col["primary"]}">'
               f'Cảm ơn bạn đã ứng tuyển vị trí {esc(job_title)}</h1>'
             + f'<p style="margin:0 0 14px;font-weight:600">{esc(greet)}</p>' + _paragraphs("\n\n".join(paras))
             + signature)
    subject = f"{c['name']} đã nhận hồ sơ ứng tuyển vị trí {job_title}"
    # Gmail gộp các thư cùng tiêu đề thành một chuỗi; thêm giờ nhận để mỗi lần nộp là một thư riêng
    return {"subject": f"{subject} ({datetime.now(VN):%H:%M %d/%m/%Y})",
            "html": layout(subject, inner),
            "text": f"{greet}\n\n" + "\n\n".join(paras) + f"\n\nTrân trọng,\nBộ phận Tuyển dụng {c['name']}"}


# ---------------------------------------------------------------------------
# Thư gửi ứng viên
# ---------------------------------------------------------------------------
def candidate_email(outcome: str, subject: str, body: str, job_title: str, name: str = "",
                    interview_text: str | None = None) -> dict:
    c = company()
    col = c["colors"]
    greet = f"Chào {esc(name)}," if name else "Chào bạn,"
    dt = parse_interview(interview_text) if outcome == "pass" else None
    when = fmt_vn(dt) if dt else (interview_text or "").strip()
    text_body = _strip_greeting_and_signature(body).replace("[thời gian phỏng vấn]", when or "thời gian bộ phận Tuyển dụng sẽ thông báo")
    signature = (f'<p style="margin:18px 0 6px">Trân trọng,<br><strong style="color:{col["primary"]}">'
                 f'Bộ phận Tuyển dụng {esc(c["name"])}</strong></p>')
    out = {"subject": subject, "interview_at": dt.isoformat() if dt else None, "maps_url": maps_url(c),
           "gcal_url": None, "ics_b64": None}

    if outcome == "pass":
        minutes = int(c.get("interview_minutes", 60))
        title = f"Phỏng vấn {job_title} – {c['name']}"
        details = f"Buổi phỏng vấn vị trí {job_title} tại {c['name']}. Liên hệ: {c.get('hr_email', '')}"
        buttons = ""
        if dt:
            out["gcal_url"] = gcal_url(dt, minutes, title, details, c.get("address", ""))
            out["ics_b64"] = base64.b64encode(
                ics_file(dt, minutes, title, details, c.get("address", ""), c.get("hr_email", "")).encode()).decode()
            buttons += button("Thêm vào Google Calendar", out["gcal_url"])
        buttons += button("Chỉ đường trên Google Maps", out["maps_url"], primary=not dt)
        row = lambda icon, label, value: (
            f'<tr><td style="padding:6px 0;width:110px;color:#6B778C;font-size:13px;vertical-align:top">{icon}&nbsp; {label}</td>'
            f'<td style="padding:6px 0;color:#1F2A3D;font-weight:600;font-size:14px">{value}</td></tr>')
        card = (f'<table role="presentation" width="100%" style="background:{col["soft"]};border:1px solid {col["light"]};'
                f'border-left:4px solid {col["primary"]};border-radius:10px;margin:6px 0 16px"><tr><td style="padding:14px 18px">'
                f'<table role="presentation" width="100%">'
                + row("🗓", "Thời gian", esc(when) if when else "Bộ phận Tuyển dụng sẽ thông báo")
                + row("⏱", "Thời lượng", f"khoảng {minutes} phút")
                + row("📍", "Địa điểm", f'{esc(c.get("address"))}<br><a href="{esc(out["maps_url"])}" '
                                       f'style="color:{col["primary"]};font-weight:400;font-size:13px">Xem bản đồ</a>')
                + row("✉", "Liên hệ", esc(c.get("hr_email")) + (f" · {esc(c['phone'])}" if c.get("phone") else ""))
                + '</table></td></tr></table>')
        notes = "".join(f'<li style="margin:0 0 6px">{esc(n)}</li>' for n in c.get("interview_notes", []))
        inner = (badge("THƯ MỜI PHỎNG VẤN", col["primary"], col["light"])
                 + f'<h1 style="margin:14px 0 6px;font-size:22px;line-height:1.35;color:{col["primary"]}">'
                   f'Mời bạn tham gia phỏng vấn vị trí {esc(job_title)}</h1>'
                 + f'<p style="margin:0 0 14px;font-weight:600">{greet}</p>' + _paragraphs(text_body) + card
                 + f'<div style="margin:0 0 14px">{buttons}</div>'
                 + (f'<p style="margin:10px 0 6px;font-weight:600;color:{col["primary"]}">Bạn nên chuẩn bị</p>'
                    f'<ul style="margin:0 0 6px;padding-left:20px;color:#3A4659">{notes}</ul>' if notes else "")
                 + (f'<p style="margin:6px 0 0;color:#6B778C;font-size:13px">Đính kèm: file lịch phỏng vấn (.ics) – '
                    f'mở để thêm vào Outlook, Apple Calendar hoặc Lark.</p>' if dt else "")
                 + signature)
        preheader = f"Mời bạn phỏng vấn vị trí {job_title}" + (f" lúc {when}" if when else "")
        text = (f"{greet}\n\n{text_body}\n\nThời gian: {when or 'sẽ thông báo'}\nĐịa điểm: {c.get('address')}\n"
                f"Bản đồ: {out['maps_url']}\n" + (f"Thêm vào lịch: {out['gcal_url']}\n" if dt else "")
                + f"\n\nTrân trọng,\nBộ phận Tuyển dụng {c['name']}")
    else:
        keep = (f'<table role="presentation" width="100%" style="background:{col["soft"]};border-radius:10px;margin:8px 0 14px">'
                f'<tr><td style="padding:14px 18px;font-size:14px;color:#3A4659">'
                f'<strong style="color:{col["primary"]}">Giữ kết nối với {esc(c["name"])}</strong><br>'
                f'Hồ sơ của bạn được lưu lại để chúng tôi liên hệ khi có vị trí phù hợp hơn. '
                f'Bạn có thể theo dõi các vị trí mới tại <a href="{esc(c.get("website"))}" style="color:{col["primary"]}">'
                f'{esc(c.get("website", "").replace("https://", ""))}</a>.</td></tr></table>')
        inner = (badge("KẾT QUẢ ỨNG TUYỂN", "#444441", "#F1EFE8")
                 + f'<h1 style="margin:14px 0 6px;font-size:22px;line-height:1.35;color:{col["primary"]}">'
                   f'Cảm ơn bạn đã ứng tuyển vị trí {esc(job_title)}</h1>'
                 + f'<p style="margin:0 0 14px;font-weight:600">{greet}</p>' + _paragraphs(text_body) + keep + signature)
        preheader = f"Kết quả ứng tuyển vị trí {job_title} tại {c['name']}"
        text = f"{greet}\n\n{text_body}\n\nTrân trọng,\nBộ phận Tuyển dụng {c['name']}"
    out.update({"html": layout(preheader, inner), "text": text})
    return out


# ---------------------------------------------------------------------------
# Email cho HR
# ---------------------------------------------------------------------------
def _section(title: str, body: str, color: str) -> str:
    return (f'<p style="margin:16px 0 6px;font-size:13px;font-weight:700;letter-spacing:.4px;color:{color}">'
            f'{esc(title).upper()}</p>{body}')


def hr_review_html(result: dict | None, job_title: str, cv_id: str, hr_summary: str = "",
                   draft: dict | None = None, notes: list[str] | None = None) -> str:
    """Nội dung email duyệt/tóm tắt cho HR (đặt vào khung email duyệt của n8n, nên chỉ là đoạn HTML)."""
    from src.agents.feedback import collect_points

    col = company()["colors"]
    head = (f'<div style="{FONT};color:#1F2A3D;font-size:14px;line-height:1.6;max-width:640px">'
            f'<div style="background:{col["primary"]};color:#fff;padding:14px 18px;border-radius:10px 10px 0 0">'
            f'<span style="font-size:18px;font-weight:700">{esc(job_title)}</span>'
            f'<span style="float:right;font-size:12px;color:{col["light"]}">Mã hồ sơ {esc(cv_id)}</span></div>'
            f'<div style="border:1px solid #E3EAF6;border-top:0;border-radius:0 0 10px 10px;padding:14px 18px">')
    if not result:
        return head + "".join(f"<p style='margin:0 0 8px'>{esc(n)}</p>" for n in (notes or [hr_summary])) + "</div></div>"
    label, fg, bg = DECISION_STYLE.get(result["decision"], (result["decision"], "#444441", "#F1EFE8"))
    out = [head, f'<table role="presentation" width="100%"><tr><td><span style="font-size:30px;font-weight:700;color:{col["primary"]}">'
                 f'{str(result["total"]).replace(".", ",")}</span><span style="color:#6B778C"> /100</span></td>'
                 f'<td align="right">{badge(label, fg, bg)}</td></tr></table>']
    if result.get("required_zero"):
        out.append(f'<p style="margin:6px 0;color:#791F1F">Thiếu tiêu chí bắt buộc: <b>{esc(", ".join(result["required_zero"]))}</b></p>')
    for r in result.get("criteria", []):
        rv = r.get("review")
        if rv and rv.get("error"):
            out.append(f'<p style="margin:6px 0;color:#854F0B">Reviewer lỗi khi chấm lại {esc(r["criterion_id"])} '
                       f'({esc(rv["error"])}): giữ điểm Assessor mức {rv["assessor_score"]}, cần HR xem.</p>')
        elif rv and not rv["agree"]:
            out.append(f'<p style="margin:6px 0;color:#854F0B">Reviewer ({esc(rv["model"])}) chấm {esc(r["criterion_id"])} mức '
                       f'{rv["reviewer_score"]}, Assessor mức {rv["assessor_score"]}: {esc(rv["reasoning"][:160])}</p>')
    strengths, gaps = collect_points(result) if result.get("criteria") and result.get("job_id") else ([], [])
    if strengths:
        out.append(_section("Điểm mạnh (có câu trích từ CV)", "".join(
            f'<p style="margin:0 0 8px">✅ <b>{esc(s["criterion"])}</b><br><span style="color:#3A4659;font-style:italic">'
            f'“{esc(s["evidence"][:200])}”</span></p>' for s in strengths), "#0F6E56"))
    if gaps:
        out.append(_section("CV chưa thể hiện", "".join(
            f'<p style="margin:0 0 8px">⚠️ <b>{esc(g["criterion"])}</b>{" (bắt buộc)" if g["required"] else ""}'
            f'<br><span style="color:#6B778C">{esc(g["assessor_note"][:200])}</span></p>' for g in gaps), "#854F0B"))
    exp = (result.get("explanation") or {}).get("text")
    if exp:
        out.append(_section("Vì sao AI đề xuất như vậy", f'<div style="background:{col["soft"]};border-radius:8px;padding:10px 14px;'
                                                        f'color:#3A4659;font-size:13px">{esc(exp).replace(chr(10), "<br>")}</div>',
                            col["primary"]))
    if draft:
        out.append(_section("Bản nháp thư gửi ứng viên", f'<div style="border:1px dashed {col["sky"]};border-radius:8px;padding:10px 14px;'
                                                        f'font-size:13px;color:#3A4659"><b>{esc(draft.get("subject"))}</b><br><br>'
                                                        f'{esc(draft.get("body")).replace(chr(10), "<br>")}</div>', col["primary"]))
    out.append("</div></div>")
    return "".join(out)


def notice_html(title: str, rows: list[tuple[str, str]], body: str = "", tone: str = "accent") -> str:
    """Email báo HR (đầy đủ khung): tiêu đề, bảng thông tin, nội dung email gốc nếu có."""
    col = company()["colors"]
    table = "".join(f'<tr><td style="padding:6px 12px 6px 0;color:#6B778C;font-size:13px;vertical-align:top;white-space:nowrap">{esc(k)}</td>'
                    f'<td style="padding:6px 0;font-size:14px">{esc(v)}</td></tr>' for k, v in rows)
    inner = (badge("THÔNG BÁO CHO HR", "#ffffff", col[tone])
             + f'<h1 style="margin:14px 0 10px;font-size:20px;color:{col["primary"]}">{esc(title)}</h1>'
             + f'<table role="presentation" style="margin:0 0 12px">{table}</table>'
             + (f'<div style="border-left:3px solid {col["light"]};padding:6px 12px;color:#3A4659;font-size:13px;'
                f'white-space:pre-wrap">{esc(body[:2000])}</div>' if body else ""))
    return layout(title, inner)
