"""Parsing Agent: đọc CV (PDF/DOCX) thành văn bản, rồi dùng LLM trích ra hồ sơ có cấu trúc.

Hai bước tách rời để kiểm soát chi phí:
1. extract_text(): PDF có lớp chữ và DOCX đọc bằng Docling, chạy cục bộ, KHÔNG gọi API — model layout
   đã huấn luyện tự nhận diện bố cục (1 cột, nhiều cột, bảng, text box...).
   PDF toàn ảnh (Canva, ảnh chụp, scan): nếu được phép, LLM thị giác (mặc định Gemini Flash) chép lại chữ;
   không thì Docling OCR bằng EasyOCR (không API, kém chính xác hơn).
2. extract_profile(): gọi LLM (tốn tiền). Chỉ chạy khi truyền --llm.

Hồ sơ trích ra cố ý KHÔNG chứa họ tên, giới tính, tuổi, ảnh, liên hệ (mục 6 của rubric),
và giữ nguyên văn mô tả để bước Validator kiểm tra được câu trích dẫn.

Lần chạy đầu tiên Docling tải model layout + OCR (cần mạng, vài trăm MB); các lần sau dùng lại cache cục bộ.

Chạy thử (không API):  .venv\\Scripts\\python -m src.parser data\\samples\\cv_003_da_2col.pdf
Chạy cả LLM (tốn API): .venv\\Scripts\\python -m src.parser data\\samples\\*.pdf --llm
"""
import argparse
import json
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import EasyOcrOptions, PdfPipelineOptions, TableStructureOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from pydantic import BaseModel, Field, model_validator

from src import config

MIN_TEXT_CHARS = 300  # ít hơn mức này: trích thất bại dù đã thử OCR (file hỏng/trống/ảnh quá mờ)
# Tên các mục thường có trong CV. File có ít hơn MIN_CV_SECTIONS mục khác nhau (hóa đơn, báo giá, thư...)
# bị coi là không phải CV và chuyển HR xem, không tốn lượt gọi LLM của Parser.
# So trên chữ ĐÃ BỎ DẤU và cho phép dính chữ: CV dạng ảnh (xuất từ Canva...) phải OCR, và OCR hay làm rơi dấu
# hoặc dính từ ("KÝNĂNG", "DU ÁN", "Kin thc"). Gặp 04/11/2026 với một CV thật: bản có dấu không nhận ra mục nào.
CV_SECTIONS = re.compile(r"(?<![a-z])(hoc\s*van|kinh\s*nghiem|ky\s*nang|du\s*an|chung\s*chi|muc\s*tieu|hoat\s*dong|"
                         r"lien\s*he|education|experience|skills|projects|certifications?|objective|summary)(?![a-z])")
MIN_CV_SECTIONS = 2
# OCR cho CV dạng ảnh (xuất từ Canva...): dùng EasyOCR vì có mô hình tiếng Việt đọc đủ dấu.
# RapidOCR (mặc định của Docling) làm rơi dấu: "HỌC VẤN" -> "HQCVN", "Kiến thức" -> "Kin thc" (thử 04/11/2026).
# Lần đầu EasyOCR tải mô hình (cần mạng, khoảng 100 MB), các lần sau dùng lại cache cục bộ.
OCR_LANGS = ["vi", "en"]


# ---------------------------------------------------------------------------
# Bước 1: trích văn bản bằng Docling (không gọi API ngoài)
# ---------------------------------------------------------------------------
@dataclass
class ExtractedDoc:
    path: str
    text: str
    layout: str  # "pdf" | "docx"
    pages: int
    needs_ocr: bool  # vẫn quá ít chữ sau khi Docling đã đọc + OCR tự động -> nghi file hỏng, cần xem tay
    notes: list[str] = field(default_factory=list)
    looks_like_cv: bool = True  # có đủ tên mục thường gặp trong CV (Học vấn, Kinh nghiệm, Kỹ năng...)
    method: str = "docling"     # docling (không API) | vision (LLM đọc ảnh, TỐN API)
    usage: dict = field(default_factory=dict)  # token của bước đọc ảnh, nếu có


def _plain(text: str) -> str:
    """Chữ thường, bỏ dấu tiếng Việt (đ -> d)."""
    text = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


def cv_sections(text: str) -> list[str]:
    return sorted({re.sub(r"\s+", "", m) for m in CV_SECTIONS.findall(_plain(text))})  # "ky nang" = "kynang"


# Chấm 2 CV song song qua API (13/11/2026): tiến trình API sập (mã thoát 139, lỗi bộ nhớ trong thư viện C của
# Docling) sau khoảng 30 CV. Docling không an toàn khi hai luồng cùng đọc file; khóa này cho các bước khác (truy
# xuất, gọi LLM) vẫn chạy song song, chỉ bước đọc file đi lần lượt.
_DOCLING_LOCK = threading.Lock()


@lru_cache(maxsize=2)
def _converter(ocr: bool = True) -> DocumentConverter:
    """Dựng DocumentConverter một lần cho mỗi chế độ rồi dùng lại (nạp model layout + OCR tốn vài giây lần đầu).

    ocr=False cho PDF đã có lớp chữ: chạy thật 09/11/2026, một CV có sẵn gần 6.000 ký tự mất 211 giây ở bước đọc
    vì EasyOCR (CPU) vẫn quét mọi hình trong CV, làm n8n hết thời gian chờ 180 giây. Chữ đã có thì OCR là thừa."""
    pdf_options = PdfPipelineOptions()
    pdf_options.do_ocr = ocr  # chỉ OCR vùng ảnh không có chữ sẵn, không ép toàn trang (force_full_page_ocr=False mặc định)
    pdf_options.do_table_structure = True
    pdf_options.table_structure_options = TableStructureOptions(do_cell_matching=True)
    if ocr:
        pdf_options.ocr_options = EasyOcrOptions(lang=OCR_LANGS)
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pdf_options)})


def _clean(text: str) -> str:
    """Đổi khoảng trắng đặc biệt (NBSP, khoảng trắng hẹp) về dấu cách thường, bỏ khoảng trắng thừa cuối dòng."""
    text = re.sub(r"[   ​]", " ", text)
    return "\n".join(line.rstrip() for line in text.splitlines())


def text_layer_chars(path: Path) -> int:
    """Số ký tự trong lớp chữ của PDF. Gần 0 nghĩa là PDF toàn ảnh (xuất từ Canva, ảnh chụp, bản scan)."""
    import pymupdf

    with pymupdf.open(path) as d:
        return sum(len(p.get_text().strip()) for p in d)


def extract_text(path: str | Path, transcriber=None) -> ExtractedDoc:
    """Đọc CV thành văn bản. PDF có lớp chữ và DOCX: Docling (không API).
    PDF toàn ảnh và có `transcriber` (ví dụ vision_transcribe, TỐN API): LLM đọc ảnh từng trang;
    lỗi thì quay về OCR của Docling. Không có transcriber thì luôn dùng Docling (không API)."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in (".pdf", ".docx"):
        raise ValueError(f"Chưa hỗ trợ định dạng {suffix} (chỉ PDF, DOCX)")
    notes, method, usage = [], "docling", {}
    text = None
    image_only = suffix == ".pdf" and text_layer_chars(path) < MIN_TEXT_CHARS
    if image_only and transcriber:
        try:
            text, usage = transcriber(path)
            text, method = _clean(text), "vision"
        except Exception as e:  # LLM lỗi: vẫn đọc được bằng OCR cục bộ, chỉ kém chính xác hơn
            notes.append(f"Đọc ảnh bằng LLM lỗi ({type(e).__name__}), dùng OCR cục bộ thay thế")
            text = None
    if text is None:
        with _DOCLING_LOCK:  # mỗi lúc chỉ một file: Docling đọc song song trong cùng tiến trình làm API sập (13/11/2026)
            result = _converter(ocr=image_only).convert(path)
            text = _clean(result.document.export_to_text())
            pages = result.document.num_pages() if suffix == ".pdf" else 1
    else:
        pages = usage.get("pages", 1)
    needs_ocr = len(text) < MIN_TEXT_CHARS
    looks_like_cv = len(cv_sections(text)) >= MIN_CV_SECTIONS
    notes += (["Trích ra quá ít chữ dù đã thử đọc và OCR: có thể file hỏng/trống hoặc ảnh quá mờ, cần xem tay"]
              if needs_ocr else
              [] if looks_like_cv else
              ["File đính kèm không giống CV (không thấy các mục như Học vấn, Kinh nghiệm, Kỹ năng): cần HR xem"])
    return ExtractedDoc(str(path), text, suffix.lstrip("."), pages, needs_ocr, notes, looks_like_cv, method, usage)


# ---------------------------------------------------------------------------
# Đọc CV dạng ảnh bằng LLM thị giác (TỐN API)
# ---------------------------------------------------------------------------
# Thử 04/11/2026 với một CV thật xuất từ Canva: OCR cục bộ (EasyOCR qua Docling) đọc đúng dấu nhưng làm mất
# dòng bị ngắt ("NumPy, Scikit-learn, Power BI...") và đảo chữ giữa nhãn với nội dung ("Kết quả:"), khiến
# Parser mất câu "Thiết kế sơ đồ quan hệ ERD" và DA6 bị chấm 0. LLM thị giác đọc theo bố cục tốt hơn nhiều.
# Nhà cung cấp: VISION_PROVIDER = gemini (mặc định, gói miễn phí của Google AI Studio) hoặc openai.
# Lưu ý dữ liệu cá nhân: ảnh trang CV có cả họ tên, ảnh, liên hệ và được gửi nguyên cho nhà cung cấp; không che
# được trước như với văn bản. Gói miễn phí của Gemini có thể dùng dữ liệu để cải thiện sản phẩm, nên chỉ dùng với
# CV mẫu/CV thử nghiệm; dùng thật với ứng viên thì chuyển gói trả phí. Văn bản chép ra vẫn được che email, SĐT
# trước bước trích hồ sơ.
MAX_VISION_PAGES = 4   # giới hạn chi phí: CV dài hơn chỉ đọc 4 trang đầu
VISION_DPI = 150
VISION_PROMPT = """Bạn chép lại chữ trong ảnh các trang CV.
- Chép NGUYÊN VĂN, đúng chính tả và dấu tiếng Việt như trong ảnh. Không tóm tắt, không sửa câu, không thêm chữ
  không có trong ảnh, không mô tả hình ảnh hay biểu tượng.
- Thứ tự đọc tự nhiên: CV hai cột thì chép hết cột trái rồi mới tới cột phải.
- Tiêu đề mục (HỌC VẤN, KINH NGHIỆM, KỸ NĂNG...) nằm trên một dòng riêng.
- Mỗi gạch đầu dòng là một dòng bắt đầu bằng "- "; ý con thì thụt vào hai dấu cách. Một ý bị ngắt sang dòng sau
  chỉ vì hết chỗ thì nối lại thành một dòng. Giữ nguyên nhãn như "Công việc:", "Kết quả:" ở đầu ý.
- Bảng: mỗi hàng một dòng, các ô cách nhau bằng " | ".
- Chỉ trả về văn bản đã chép, không thêm lời dẫn."""


def render_pages(path: Path, dpi: int = VISION_DPI, max_pages: int = MAX_VISION_PAGES) -> list[bytes]:
    import pymupdf

    with pymupdf.open(path) as d:
        return [d[i].get_pixmap(dpi=dpi).tobytes("png") for i in range(min(len(d), max_pages))]


def vision_client(provider: str | None = None):
    """Client kiểu OpenAI cho bước đọc ảnh. Gemini dùng cổng tương thích OpenAI của Google, nên cùng một code gọi."""
    from openai import OpenAI

    provider = provider or config.VISION_PROVIDER
    if provider == "gemini":
        if not config.GOOGLE_API_KEY:
            raise RuntimeError("Chưa đặt GOOGLE_API_KEY trong .env")
        return OpenAI(api_key=config.GOOGLE_API_KEY, base_url=config.GEMINI_BASE_URL)
    return OpenAI(api_key=config.OPENAI_API_KEY)


def vision_transcribe(path: str | Path, model: str | None = None, provider: str | None = None) -> tuple[str, dict]:
    """Gửi ảnh các trang CV cho LLM thị giác (mặc định Gemini Flash) chép lại chữ. Có thể TỐN API."""
    import base64

    provider = provider or config.VISION_PROVIDER
    model = model or config.VISION_MODEL
    client = vision_client(provider)
    pages = render_pages(Path(path))
    content = [{"type": "text", "text": f"CV gồm {len(pages)} trang ảnh dưới đây. Hãy chép lại toàn bộ chữ."}]
    content += [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(p).decode(),
                                                     "detail": "high"}} for p in pages]
    t0 = time.perf_counter()
    resp = client.chat.completions.create(
        model=model, temperature=0, messages=[{"role": "system", "content": VISION_PROMPT},
                                              {"role": "user", "content": content}])
    text = re.sub(r"^```\w*\n|\n```$", "", (resp.choices[0].message.content or "").strip())
    u = resp.usage
    return text, {"provider": provider, "model": getattr(resp, "model", None) or model, "calls": 1, "pages": len(pages),
                  "input_tokens": getattr(u, "prompt_tokens", 0) if u else 0,
                  "output_tokens": getattr(u, "completion_tokens", 0) if u else 0,
                  "seconds": round(time.perf_counter() - t0, 2)}


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[\s.\-]?\d){8,10}(?!\d)")


def redact_contacts(text: str) -> str:
    """Che email và số điện thoại trước khi gửi văn bản ra API bên ngoài."""
    return _PHONE.sub("[SĐT]", _EMAIL.sub("[EMAIL]", text))


# ---------------------------------------------------------------------------
# Bước 2: trích hồ sơ có cấu trúc bằng LLM (tốn API)
# ---------------------------------------------------------------------------
VERBATIM = "Chép nguyên văn từ CV, không viết lại, không tóm tắt"
NEVER_EMPTY = ("Không bao giờ để trống hoặc ghi 'null'. Nếu CV viết dạng 'Tên dự án: mô tả' "
               "thì mô tả là toàn bộ phần sau dấu hai chấm")
BLANK_VALUES = {"", "null", "none", "n/a"}


def is_blank(value: str | None) -> bool:
    return value is None or value.strip().lower() in BLANK_VALUES


class _Clean(BaseModel):
    """LLM đôi khi trả chữ "null"/"None" thay vì null thật; đổi về None cho các trường không bắt buộc."""

    @model_validator(mode="before")
    @classmethod
    def _null_strings(cls, data):
        if isinstance(data, dict):
            for name, f in cls.model_fields.items():
                v = data.get(name)
                if not f.is_required() and isinstance(v, str) and is_blank(v):
                    data[name] = None
        return data


class Education(_Clean):
    school: str | None = Field(None, description="Tên trường")
    major: str | None = Field(None, description="Ngành học, ghi như trong CV")
    degree: str | None = Field(None, description="Bậc học hoặc văn bằng, ví dụ Cử nhân")
    start: str | None = None
    end: str | None = Field(None, description="Năm kết thúc hoặc dự kiến, ghi như trong CV")
    status: str | None = Field(
        None,
        description="Chỉ điền khi CV ghi rõ bằng chữ (ví dụ 'sinh viên năm 4', 'đã tốt nghiệp', 'dự kiến tốt nghiệp 2026'). "
                    "KHÔNG suy ra từ năm học. Không ghi rõ thì null",
    )


class Experience(_Clean):
    organization: str | None = None
    title: str | None = None
    start: str | None = None
    end: str | None = None
    description: str = Field(description=f"{VERBATIM}. Nhiều gạch đầu dòng thì nối bằng xuống dòng. {NEVER_EMPTY}")


class Project(_Clean):
    name: str | None = None
    role: str | None = None
    description: str = Field(description=f"{VERBATIM}. {NEVER_EMPTY}")
    technologies: list[str] = Field(default_factory=list, description="Công cụ, công nghệ được nêu trong mô tả dự án")


class CVProfile(_Clean):
    summary: str | None = Field(None, description=f"Mục tiêu hoặc tóm tắt bản thân. {VERBATIM}")
    education: list[Education] = Field(default_factory=list)
    experiences: list[Experience] = Field(default_factory=list, description="Kinh nghiệm làm việc, thực tập")
    projects: list[Project] = Field(default_factory=list, description="Dự án học tập hoặc cá nhân")
    skills: list[str] = Field(
        default_factory=list,
        description="Từng kỹ năng hoặc công cụ cụ thể. Không đưa tên nhóm hay tiêu đề cột như 'Lập trình', 'Cơ sở dữ liệu'",
    )
    certifications: list[str] = Field(default_factory=list)
    activities: list[str] = Field(default_factory=list, description=f"Hoạt động, giải thưởng. {VERBATIM}")


SYSTEM_PROMPT = """Bạn là bộ trích xuất thông tin từ CV tiếng Việt hoặc tiếng Anh.
Quy tắc:
- Chỉ dùng thông tin có trong CV. Không suy đoán, không thêm kỹ năng CV không ghi.
- Các trường mô tả phải chép nguyên văn câu chữ trong CV.
- KHÔNG trích họ tên, giới tính, tuổi, ngày sinh, ảnh, địa chỉ, số điện thoại, email.
- Thông tin không có thì để null hoặc danh sách rỗng.
- Ngày tháng ghi đúng như CV.
- Bảng kỹ năng dạng "Nhóm | công cụ, công cụ": chỉ lấy các công cụ, bỏ tên nhóm."""


def blank_descriptions(profile: CVProfile) -> list[str]:
    """Các mục kinh nghiệm/dự án mà LLM để trống mô tả (làm mất nội dung CV)."""
    return [f"kinh nghiệm '{e.title or e.organization}'" for e in profile.experiences if is_blank(e.description)] + \
           [f"dự án '{p.name}'" for p in profile.projects if is_blank(p.description)]


def extract_profile(text: str, model: str | None = None, max_retries: int = 1) -> tuple[CVProfile, dict]:
    """Gọi LLM trích hồ sơ. TỐN API. Trả về (hồ sơ, thông tin token và thời gian).

    Nếu có mô tả bị để trống, gọi lại tối đa max_retries lần kèm thông báo lỗi (mỗi lần gọi lại tốn thêm API).
    """
    from src.llm import structured as make_structured

    model = model or config.PARSER_MODEL
    structured = make_structured(model, CVProfile)
    messages = [("system", SYSTEM_PROMPT), ("human", redact_contacts(text))]
    usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "calls": 0}
    t0 = time.perf_counter()
    for attempt in range(max_retries + 1):
        out = structured.invoke(messages)
        if out.get("parsing_error"):
            raise RuntimeError(f"LLM trả về sai schema: {out['parsing_error']}")
        u = out["raw"].usage_metadata or {}
        for k in ("input_tokens", "output_tokens", "total_tokens"):
            usage[k] += u.get(k, 0)
        usage["calls"] += 1
        profile, blanks = out["parsed"], blank_descriptions(out["parsed"])
        if not blanks:
            break
        messages = messages + [("human", "Kết quả trước để trống mô tả của: " + "; ".join(blanks)
                                + ". Hãy trích lại, chép nguyên văn phần mô tả của các mục này từ CV.")]
    usage.update({"model": model, "seconds": round(time.perf_counter() - t0, 2),
                  "retries": usage["calls"] - 1, "blank_descriptions": blanks})
    return profile, usage


def normalize_text(s: str) -> str:
    return re.sub(r"[\s•·\-–—]+", " ", s).strip().lower()


def not_verbatim(profile: CVProfile, text: str) -> list[str]:
    """Các mô tả mà LLM đã viết lại thay vì chép nguyên văn (dùng để đo độ trung thực của Parser)."""
    source = normalize_text(text)
    found = []
    items = [e.description for e in profile.experiences] + [p.description for p in profile.projects]
    for desc in items:
        if is_blank(desc):
            found.append("(mô tả bị để trống)")
            continue
        for line in filter(None, (l.strip() for l in desc.split("\n"))):
            if normalize_text(line) not in source:
                found.append(line)
    return found


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Đọc CV và (tùy chọn) trích hồ sơ bằng LLM")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--llm", action="store_true", help="Gọi LLM trích hồ sơ (TỐN API)")
    ap.add_argument("--model", default=None)
    ap.add_argument("--show", type=int, default=800, help="Số ký tự văn bản in ra để xem")
    args = ap.parse_args()

    out_dir = config.LOGS_DIR / "parsed"
    for f in args.files:
        doc = extract_text(f, transcriber=vision_transcribe if args.llm and config.VISION_OCR != "off" else None)
        print(f"\n=== {Path(f).name} | {doc.layout} | {doc.pages} trang | {len(doc.text)} ký tự"
              f"{' | CẦN XEM TAY' if doc.needs_ocr else ''}")
        for n in doc.notes:
            print("  !", n)
        print(doc.text[: args.show])
        if not args.llm:
            continue
        profile, usage = extract_profile(doc.text, args.model)
        rewritten = not_verbatim(profile, doc.text)
        out_dir.mkdir(parents=True, exist_ok=True)
        result = {
            "source": doc.path, "layout": doc.layout, "needs_ocr": doc.needs_ocr,
            "usage": usage, "not_verbatim": rewritten, "profile": profile.model_dump(),
        }
        out_path = out_dir / f"{Path(f).stem}.json"
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"--> {out_path} | {usage['calls']} lượt gọi | token vào {usage['input_tokens']} ra {usage['output_tokens']}"
              f" | {usage['seconds']} giây | {len(rewritten)} mô tả không nguyên văn"
              f"{' | VẪN TRỐNG: ' + '; '.join(usage['blank_descriptions']) if usage['blank_descriptions'] else ''}")


if __name__ == "__main__":
    main()
