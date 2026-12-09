"""Validator Agent: kiểm tra kết quả của Assessor trước khi đưa vào tổng điểm.

Hai lớp kiểm tra:
1. Cơ học (KHÔNG API, luôn chạy):
   - Câu trích có thật sự nằm nguyên văn trong ngữ cảnh Assessor được xem không (bắt ảo giác rẻ nhất).
   - Điểm >= 1 phải có ít nhất một câu trích hợp lệ.
   - Bằng chứng toàn là câu phủ định / đang học mà chấm >= 2 là sai quy tắc rubric.
2. LLM (TỐN API, tùy chọn): một model khác đọc tiêu chí, thang điểm và câu trích, cho biết điểm có hợp lý không.

Không đạt thì scoring.py gửi lỗi về Assessor chấm lại (tối đa max_retries lần), sau đó gắn cờ cho HR xem.
"""
import re
import time
from dataclasses import asdict, dataclass, field

from pydantic import BaseModel, Field

from src import config
from src.agents.assessor import Assessment
from src.parser import normalize_text
from src.retriever import Evidence
from src.rubric import Criterion

NEGATION = re.compile(r"(?<!\w)(chưa\s+(có|từng|biết|làm|sử dụng|dùng)|không\s+có|đang\s+(tìm hiểu|tự học|học))(?!\w)",
                      re.IGNORECASE)


@dataclass
class Validation:
    ok: bool
    supported_score: int = 0  # mức cao nhất có câu trích hợp lệ chống lưng; điểm cuối không được vượt mức này
    issues: list[str] = field(default_factory=list)    # lỗi ở mức cao hơn supported_score -> chấm lại
    warnings: list[str] = field(default_factory=list)  # lỗi ở mức thấp đã được mức cao chống lưng -> chỉ ghi lại
    valid_quotes: list[dict] = field(default_factory=list)
    invalid_quotes: list[dict] = field(default_factory=list)
    llm_review: dict | None = None

    def to_dict(self):
        return asdict(self)


_PUNCT = re.compile(r"[.,;:!?\"'“”‘’()\[\]…]")


def match_form(s: str) -> str:
    """Dạng để so khớp câu trích: bỏ dấu câu và khoảng trắng thừa. LLM hay trích nửa câu rồi
    đổi dấu phẩy thành dấu chấm; khác biệt đó không phải bịa, nhưng các từ thì phải khớp đúng."""
    return normalize_text(_PUNCT.sub(" ", s))


def check_quotes(quotes: list[dict], ev: Evidence) -> tuple[list[dict], list[dict]]:
    """Tách câu trích hợp lệ (có nguyên văn trong ngữ cảnh) và không hợp lệ."""
    contexts = [match_form(c["text"]) for c in ev.contexts]
    valid, invalid = [], []
    for q in quotes:
        text = match_form(q.get("text", ""))
        src = q.get("source", 0)
        in_cited = 1 <= src <= len(contexts) and text and text in contexts[src - 1]
        in_any = text and any(text in c for c in contexts)
        (valid if (in_cited or in_any) else invalid).append(q)
    return valid, invalid


def validate(a: Assessment, ev: Evidence) -> Validation:
    """Kiểm tra từng mức được đánh dấu đạt.

    supported_score = mức cao nhất có câu trích hợp lệ chống lưng. Các mức thấp hơn được coi là đạt ngầm
    (rubric được thiết kế tăng dần: bằng chứng mức 3 cũng chứng minh mức 1, 2), nên câu trích sai ở mức thấp
    chỉ là cảnh báo. Lỗi ở mức cao hơn supported_score mới là lỗi thật và dẫn tới chấm lại.
    (Sửa sau lần chạy 18/10/2026: LLM trích chính mô tả rubric làm bằng chứng mức 1, khiến cả tiêu chí bị chấm
    lại và hạ điểm dù mức 3 đã có bằng chứng hợp lệ.)
    """
    if a.skipped_llm:  # quy tắc tra bảng hoặc không có bằng chứng: không có gì để kiểm
        return Validation(ok=True, supported_score=a.score, valid_quotes=a.quotes)
    problems: dict[int, list[str]] = {}
    all_valid, all_invalid, supported = [], [], 0
    for lv in sorted(a.levels, key=lambda x: x["level"]):
        if not lv["met"]:
            continue
        n = lv["level"]
        valid, invalid = check_quotes(lv["quotes"], ev)
        all_valid += valid
        all_invalid += invalid
        msgs = [f"Mức {n}: câu trích không có nguyên văn trong ngữ cảnh CV: \"{q.get('text', '')}\"" for q in invalid]
        usable = valid if n == 1 else [q for q in valid if not NEGATION.search(q["text"])]
        if usable:
            supported = max(supported, n)
        elif valid:
            msgs.append(f"Mức {n} được đánh dấu đạt nhưng chỉ có câu phủ định hoặc đang học làm bằng chứng")
        else:
            msgs.append(f"Mức {n} được đánh dấu đạt nhưng không có câu trích hợp lệ nào")
        problems[n] = msgs
    issues = [m for n, msgs in problems.items() if n > supported for m in msgs]
    warnings = [m for n, msgs in problems.items() if n <= supported for m in msgs]
    return Validation(ok=not issues, supported_score=supported, issues=issues, warnings=warnings,
                      valid_quotes=all_valid, invalid_quotes=all_invalid)


# ---------------------------------------------------------------------------
# Kiểm tra bằng LLM (tùy chọn, TỐN API)
# ---------------------------------------------------------------------------
class ReviewOutput(BaseModel):
    agree: bool = Field(description="True nếu điểm phù hợp với thang điểm và câu trích")
    suggested_score: int = Field(ge=0, le=3, description="Điểm bạn cho là đúng")
    reason: str = Field(description="1 câu tiếng Việt giải thích")


REVIEW_PROMPT = """Bạn kiểm tra chéo việc chấm điểm CV. Chỉ dựa vào câu trích được đưa ra, không suy đoán thêm.
Quyết định xem điểm đã chấm có đúng với mô tả các mức của tiêu chí không."""


def llm_review(c: Criterion, a: Assessment, runner=None, model: str | None = None) -> dict:
    if runner is None:
        from src.llm import structured
        runner = structured(model or config.MODEL_STRONG, ReviewOutput)
    levels = "\n".join(f"- Mức {k}: {v}" for k, v in sorted(c.levels.items()))
    quotes = "\n".join(f"- {q['text']}" for q in a.quotes) or "(không có)"
    msg = (f"Tiêu chí {c.id}: {c.name}\nThang điểm:\n- Mức 0: Không có bằng chứng\n{levels}\n\n"
           f"Câu trích:\n{quotes}\n\nĐiểm đã chấm: {a.score}\nLý do của người chấm: {a.reasoning}")
    t0 = time.perf_counter()
    out = runner.invoke([("system", REVIEW_PROMPT), ("human", msg)])
    p: ReviewOutput = out["parsed"]
    u = getattr(out["raw"], "usage_metadata", None) or {}
    return {**p.model_dump(), "usage": {"calls": 1, "input_tokens": u.get("input_tokens", 0),
                                        "output_tokens": u.get("output_tokens", 0),
                                        "seconds": round(time.perf_counter() - t0, 2)}}
