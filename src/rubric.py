"""Đọc rubric từ data/rubric/<job_id>.json, kiểm tra tính hợp lệ và tính điểm tổng.

Quy tắc tính điểm theo mục 5 của tài liệu rubric:
    điểm tổng = tổng (điểm tiêu chí / 3 × trọng số), thang 0–100
    - có tiêu chí bắt buộc bằng 0  -> "reject_flag" (không đạt, gắn cờ cho HR xem kỹ)
    - điểm tổng >= thresholds.pass  -> "pass"
    - điểm tổng >= thresholds.review -> "review" (sát ngưỡng)
    - còn lại                        -> "reject"
"""
import json
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from src import config

MAX_LEVEL = 3


class Criterion(BaseModel):
    id: str
    name: str
    type: Literal["required", "preferred"]
    weight: float = Field(gt=0)
    jd_evidence: str
    # "retrieval": tìm bằng chứng trong CV qua RAG; "education": chấm từ mục học vấn đã trích
    source: Literal["retrieval", "education"] = "retrieval"
    query: str | None = None
    # Cùng câu hỏi bằng tiếng Anh: CV viết tiếng Anh thì câu hỏi tiếng Việt cho cosine thấp, có thể rơi khỏi cổng lọc
    query_en: str | None = None
    keywords: list[str] = []   # từ khóa chính lấy từ tên tiêu chí và JD (ví dụ "SQL", "API")
    synonyms: list[str] = []   # cách nói khác, công cụ tương đương (cột "Biểu hiện tương đương")
    rules: dict | None = None  # quy tắc chấm không dùng LLM (ví dụ BA7: tra bảng ngành)

    @property
    def terms(self) -> list[str]:
        """Từ khóa chính + từ đồng nghĩa, bỏ trùng (không phân biệt hoa thường), giữ thứ tự."""
        seen, out = set(), []
        for t in self.keywords + self.synonyms:
            if t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
        return out
    levels: dict[Literal["1", "2", "3"], str]

    @model_validator(mode="after")
    def _check(self):
        if self.source == "retrieval" and not self.query:
            raise ValueError(f"{self.id}: tiêu chí truy xuất phải có query")
        if set(self.levels) != {"1", "2", "3"}:
            raise ValueError(f"{self.id}: phải mô tả đủ mức 1, 2, 3")
        return self


class Thresholds(BaseModel):
    pass_: float = Field(alias="pass")
    review: float

    @model_validator(mode="after")
    def _check(self):
        if not 0 <= self.review < self.pass_ <= 100:
            raise ValueError("Ngưỡng phải thỏa 0 <= review < pass <= 100")
        return self


class Rubric(BaseModel):
    job_id: str
    title: str
    version: str
    status: str
    source_url: str
    retrieved: str
    thresholds: Thresholds
    criteria: list[Criterion]
    changelog: list[str] = []
    # Tên gọi của vị trí để nhận diện trong tiêu đề email, tên tệp ("Data Analyst", "Phân tích dữ liệu", "DA").
    aliases: list[str] = []
    # Từ gợi ý yếu (ví dụ "data"): chỉ dùng để đoán vị trí khi tiêu đề sai mẫu, không dùng cho tiêu đề đúng mẫu
    hints: list[str] = []

    @model_validator(mode="after")
    def _check(self):
        ids = [c.id for c in self.criteria]
        if len(ids) != len(set(ids)):
            raise ValueError(f"{self.job_id}: mã tiêu chí bị trùng")
        total = sum(c.weight for c in self.criteria)
        if abs(total - 100) > 1e-6:
            raise ValueError(f"{self.job_id}: tổng trọng số là {total}, phải bằng 100")
        return self

    def get(self, criterion_id: str) -> Criterion:
        return next(c for c in self.criteria if c.id == criterion_id)


def load_rubric(job_id: str) -> Rubric:
    path = config.RUBRIC_DIR / f"{job_id}.json"
    with open(path, encoding="utf-8") as f:
        return Rubric.model_validate(json.load(f))


def job_ids() -> list[str]:
    """Các vị trí đang tuyển = các rubric đã duyệt trong data/rubric/ (không tính bản nháp trong drafts/).
    Thêm vị trí mới chỉ cần thêm rubric (Rubric Agent soạn từ JD, HR duyệt), không sửa code."""
    return sorted(p.stem for p in config.RUBRIC_DIR.glob("*.json"))


# Ranh giới từ tính trên chữ thường CÓ DẤU: "đã", "Đà Nẵng" không bị nhầm với mã "DA", "database" không khớp "data"
_WORD = "a-z0-9à-ỹđ"


def _words(s: str) -> list[str]:
    """Chữ thường, coi dấu gạch, chấm, ngoặc, gạch chéo như khoảng trắng ("DA_INTERN" -> ["da", "intern"])."""
    return re.sub(r"[_\-–—.,:;()\[\]/|]+", " ", (s or "").lower()).split()


def _phrase_rx(phrases: list[str]) -> re.Pattern | None:
    alts = sorted({r"\s*".join(map(re.escape, w)) for w in map(_words, phrases) if w}, key=len, reverse=True)
    return re.compile(rf"(?<![{_WORD}])({'|'.join(alts)})(?![{_WORD}])") if alts else None


def fold(s: str) -> str:
    """Bỏ dấu tiếng Việt ("chuyển đổi số" -> "chuyen doi so")."""
    s = unicodedata.normalize("NFD", (s or "").replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn")


def clean_title(s: str) -> str:
    """Tên vị trí gọn: bỏ khoảng trắng thừa, kể cả sát ngoặc ("Thực tập sinh ( Intern)" -> "... (Intern)")."""
    s = re.sub(r"\s+", " ", (s or "").strip())
    return re.sub(r"\(\s+", "(", re.sub(r"\s+\)", ")", s))


def match_positions(text: str, weak: bool = False) -> set[str]:
    """Các vị trí được nhắc tới trong text, theo tên vị trí và aliases của rubric (weak=True: thêm cả hints).
    Tiêu đề viết không dấu ("ung tuyen chuyen doi so") vẫn khớp, nhưng chỉ với tên từ 2 chữ trở lên: so khớp
    không dấu với tên một chữ dễ nhầm ("DA" với "đã").
    Mã viết tắt ngắn (một chữ, tối đa 3 ký tự: DA, BA) chỉ khớp khi viết IN HOA: "Toi da gui CV" (không dấu của
    "Tôi đã gửi CV") không bị nhận là vị trí DA."""
    raw = " ".join(re.sub(r"[_\-–—.,:;()\[\]/|]+", " ", text or "").split())
    text = " ".join(_words(text))
    folded = fold(text)
    hits = set()
    for job in job_ids():
        r = load_rubric(job)
        phrases = [r.title, job] + r.aliases + (r.hints if weak else [])
        short = {p.strip() for p in phrases if len(_words(p)) == 1 and len(p.strip()) <= 3}
        rx = _phrase_rx([p for p in phrases if p.strip() not in short])
        rx_fold = _phrase_rx([fold(p) for p in phrases if len(_words(p)) >= 2])
        rx_code = re.compile(rf"(?<![A-Za-z0-9])({'|'.join(map(re.escape, {s.upper() for s in short}))})"
                             rf"(?![A-Za-z0-9])") if short else None
        if (rx and rx.search(text)) or (rx_fold and rx_fold.search(folded)) or (rx_code and rx_code.search(raw)):
            hits.add(job)
    return hits


def resolve_job_id(position: str) -> str | None:
    """Tên vị trí (tiêu đề email, câu trả lời của tác tử phân loại) -> mã rubric. Vị trí khác hoặc khớp hai vị trí
    trở lên thì trả None (để HR xem)."""
    p = (position or "").lower()
    hits = match_positions(position or "")  # giữ chữ hoa: mã viết tắt (DA, BA) chỉ khớp khi viết in hoa
    if len(hits) != 1:
        return None
    job = hits.pop()
    # Cấp quản lý là vị trí khác (Lead Data Analyst khác Data Analyst), trừ khi chính rubric là vị trí cấp đó
    senior = re.search(rf"(?<![{_WORD}])(lead|senior|trưởng nhóm|trưởng phòng)(?![{_WORD}])", p)
    if senior and senior.group(1) not in load_rubric(job).title.lower():
        return None
    return job


def aggregate(rubric: Rubric, scores: dict[str, int]) -> dict:
    """Gộp điểm từng tiêu chí (0–3) thành điểm tổng và đề xuất của hệ thống."""
    missing = [c.id for c in rubric.criteria if c.id not in scores]
    if missing:
        raise ValueError(f"Thiếu điểm cho tiêu chí: {missing}")
    for cid, s in scores.items():
        if not 0 <= s <= MAX_LEVEL:
            raise ValueError(f"{cid}: điểm {s} nằm ngoài thang 0–{MAX_LEVEL}")

    # Làm tròn trước khi so ngưỡng để quyết định khớp với điểm hiển thị (tránh 69,9999 < 70 do sai số dấu phẩy động)
    total = round(sum(scores[c.id] / MAX_LEVEL * c.weight for c in rubric.criteria), 2)
    required_zero = [c.id for c in rubric.criteria if c.type == "required" and scores[c.id] == 0]

    if required_zero:
        decision = "reject_flag"
    elif total >= rubric.thresholds.pass_:
        decision = "pass"
    elif total >= rubric.thresholds.review:
        decision = "review"
    else:
        decision = "reject"

    return {
        "job_id": rubric.job_id,
        "total": round(total, 2),
        "decision": decision,
        "required_zero": required_zero,
    }
