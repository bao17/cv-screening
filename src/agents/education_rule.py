"""Chấm tiêu chí ngành học (BA7) bằng quy tắc tra bảng, KHÔNG dùng LLM.

Lý do (chạy thử 18/10/2026): LLM chấm "Hệ thống thông tin quản lý" là mức 3 vì nhầm với "Hệ thống thông tin",
trong khi rubric ghi rõ là mức 2. Ngành học là thông tin có cấu trúc, tra bảng thì minh bạch, tái lập được và miễn phí.

Quy tắc (lấy từ criterion.rules trong rubric JSON):
- Tìm mọi cụm ngành trong bảng xuất hiện trong mục học vấn; cụm DÀI NHẤT thắng.
- Có nhiều mục học vấn thì lấy mức cao nhất.
- Không khớp ngành nào nhưng có chứng chỉ chứa từ khóa liên quan -> mức 1.
"""
from src.agents.assessor import Assessment
from src.retriever import Evidence
from src.rubric import Criterion


def match_major(text: str, major_levels: dict[str, list[str]]) -> tuple[int, str | None]:
    """Trả về (mức, cụm ngành khớp) theo nguyên tắc cụm dài nhất thắng."""
    low = text.lower()
    hits = [(len(term), int(level), term) for level, terms in major_levels.items() for term in terms
            if term.lower() in low]
    if not hits:
        return 0, None
    _, level, term = max(hits)
    return level, term


def assess_education(c: Criterion, ev: Evidence) -> Assessment:
    rules = c.rules or {}
    major_levels = rules.get("major_levels", {})
    cert_keywords = [k.lower() for k in rules.get("level1_cert_keywords", [])]

    best, quote_src, quote_text, how = 0, None, None, "Không có mục học vấn khớp bảng ngành"
    for i, ctx in enumerate(ev.contexts, 1):
        if ":education#" not in ctx["parent"]:
            continue
        level, term = match_major(ctx["text"], major_levels)
        if level > best:
            best, quote_src, quote_text, how = level, i, ctx["text"], f"Ngành khớp '{term}' trong bảng mức {level}"

    if best == 0:
        for i, ctx in enumerate(ev.contexts, 1):
            if ":certification#" in ctx["parent"] and any(k in ctx["text"].lower() for k in cert_keywords):
                best, quote_src, quote_text, how = 1, i, ctx["text"], "Ngành không khớp bảng nhưng có chứng chỉ liên quan"
                break

    levels = [{"level": lv, "met": best >= lv, "quotes": [], "missing": None} for lv in (1, 2, 3)]
    if best:
        levels[best - 1]["quotes"] = [{"source": quote_src, "text": quote_text}]
    quotes = [{"source": quote_src, "text": quote_text}] if best else []
    return Assessment(c.id, best, quotes, f"Quy tắc tra bảng: {how}.", "high", skipped_llm=True,
                      usage={"calls": 0}, levels=levels, method="rule")
