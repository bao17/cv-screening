"""Thông tin liên hệ và tóm tắt ứng viên cho HR (cột của bảng Hồ sơ ứng tuyển trên Lark). KHÔNG gọi API.

- Họ tên, số điện thoại, đường link: tìm bằng quy tắc trong văn bản CV ngay lúc đọc CV (Parser che email, số điện
  thoại và LLM được dặn không trích họ tên, nên hồ sơ có cấu trúc dùng để chấm không có các thông tin này).
- Trường, ngành, năm tốt nghiệp, kinh nghiệm gần nhất, kỹ năng, chứng chỉ: lấy từ hồ sơ Parser đã trích.

Chỉ dùng để HR liên hệ và thống kê; các giá trị này không đi vào bước chấm điểm. Cố ý KHÔNG lấy ngày sinh, giới
tính, ảnh, địa chỉ (tối thiểu hóa dữ liệu, tránh thiên kiến); HR cần thì mở file CV gốc.
"""
import re
import unicodedata

# Họ phổ biến của người Việt (so khớp không dấu): dòng đầu CV bắt đầu bằng họ này thì gần như chắc là họ tên
SURNAMES = {"nguyen", "tran", "le", "pham", "hoang", "huynh", "phan", "vu", "vo", "dang", "bui", "do", "ho", "ngo",
            "duong", "ly", "dinh", "truong", "mai", "cao", "lam", "to", "ha", "doan", "ta", "luong", "vuong", "trinh",
            "chau", "kieu", "quach", "thai", "tang", "la", "luu", "tong", "dao", "giang", "khuc", "nghiem", "phung",
            "trieu", "van", "lai", "lu", "ung", "au", "diep", "dong", "kha", "khong", "mac", "on", "quan", "thach"}
# Dòng tiêu đề hay gặp ở đầu CV, không phải họ tên
NOT_NAME = re.compile(r"\b(cv|curriculum|resume|hồ sơ|thông tin|liên hệ|contact|mục tiêu|objective|profile|"
                      r"analyst|intern|thực tập|developer|engineer|kinh nghiệm|kỹ năng|học vấn|education|skills?|"
                      r"experience|summary|giới thiệu|about|chuyên viên|nhân viên|sinh viên|student)\b", re.I)
PHONE = re.compile(r"(?<![\d+])(?:\+?84|0)(?:[\s.-]?\d){8,10}(?!\d)")
# Tên miền phải có đuôi chữ (.com, .vn, .io...) để không nhận nhầm "GPA 3.41/4.0" hay ngày "01.2024/..."
URL = re.compile(r"(?:https?://)?(?:www\.)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[^\s,;)\]|]*)?", re.I)


def fold(s: str) -> str:
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in s if unicodedata.category(c) != "Mn").lower()


def _clean_line(line: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[#*_|•·>]+", " ", line)).strip(" -–:")


def find_name(text: str, max_lines: int = 15) -> str:
    """Họ tên ứng viên: dòng 2–5 chữ ở đầu CV, không số, không ký hiệu liên hệ, bắt đầu bằng họ người Việt.
    Không chắc thì trả "" (n8n dùng tên trong tiêu đề email hoặc tên người gửi)."""
    lines = [_clean_line(l) for l in (text or "").splitlines()]
    for line in [l for l in lines if l][:max_lines]:
        words = line.split()
        if not 2 <= len(words) <= 5 or re.search(r"[\d@:/]", line) or NOT_NAME.search(line):
            continue
        if not all(w[:1].isalpha() and w[:1].isupper() for w in words):
            continue
        if fold(words[0]) in SURNAMES:
            return " ".join(w if not w.isupper() or len(w) == 1 else w.capitalize() for w in words)
    return ""


def find_phone(text: str) -> str:
    m = PHONE.search(text or "")
    if not m:
        return ""
    digits = re.sub(r"\D", "", m.group(0))
    return "0" + digits[2:] if digits.startswith("84") else digits


def find_links(text: str) -> dict:
    """LinkedIn, GitHub và một trang cá nhân khác (bỏ qua địa chỉ email và link mẫu chưa điền)."""
    out = {"linkedin": "", "github": "", "web": ""}
    for m in URL.finditer(text or ""):
        u = m.group(0).rstrip(".")
        start = m.start()
        if start > 0 and text[start - 1] == "@":  # phần tên miền của email
            continue
        low = u.lower()
        if "linkedin.com/" in low and not out["linkedin"]:
            out["linkedin"] = u
        elif "github.com/" in low and not out["github"]:
            out["github"] = u
        elif (not out["web"] and "." in low and "/" in low and not any(x in low for x in ("linkedin.", "github.")))\
                and not re.search(r"\.(pdf|docx?|png|jpe?g)$", low):
            out["web"] = u
    return out


def contact_from_text(text: str) -> dict:
    """Gọi lúc đọc CV (Parser), lưu cùng hồ sơ đã trích. Văn bản gốc không được lưu lại."""
    return {"name": find_name(text), "phone": find_phone(text), **find_links(text),
            "language": cv_language(text)}


def cv_language(text: str) -> str:
    letters = [c for c in (text or "") if c.isalpha()]
    if not letters:
        return ""
    marked = sum(1 for c in letters if unicodedata.normalize("NFD", c) != c or c in "đĐ")
    return "Tiếng Việt" if marked / len(letters) > 0.03 else "Tiếng Anh"


def _join(items, n=None) -> str:
    items = [str(x).strip() for x in items if x and str(x).strip()]
    return ", ".join(items[:n] if n else items)


def lark_fields(parsed: dict) -> dict:
    """Các cột thông tin ứng viên cho bảng Hồ sơ ứng tuyển (giá trị trống thì bỏ, để không ghi đè dữ liệu HR sửa)."""
    parsed = parsed or {}
    prof, ct = parsed.get("profile") or {}, parsed.get("contact") or {}
    edu = (prof.get("education") or [{}])[0] or {}
    exp = (prof.get("experiences") or [{}])[0] or {}
    latest = " – ".join(x for x in (exp.get("title"), exp.get("organization")) if x)
    fields = {"Ứng viên": ct.get("name", ""), "Số điện thoại": ct.get("phone", ""),
              # LinkedIn, GitHub, trang cá nhân gộp một cột: đo 30/11/2026 chỉ 2,5% CV có LinkedIn, 12,5% có GitHub
              "Link hồ sơ": " · ".join(x for x in (ct.get("linkedin"), ct.get("github"), ct.get("web")) if x),
              "Trường": edu.get("school") or "", "Chuyên ngành": edu.get("major") or "",
              "Năm tốt nghiệp": edu.get("end") or "", "Kinh nghiệm gần nhất": latest,
              "Kỹ năng chính": _join(prof.get("skills") or [], 10), "Chứng chỉ": _join(prof.get("certifications") or []),
              "Ngôn ngữ CV": ct.get("language", "")}
    return {k: v for k, v in fields.items() if v}
