"""Rubric Agent (A): đọc JD của một vị trí mới, đề xuất rubric nháp; HR duyệt rồi hệ thống mới dùng.

Đây là phần "thích ứng động" của đề tài: thêm vị trí mới không cần viết rubric tay từ đầu.
1. LLM (TỐN API, mặc định gpt-4o) đọc JD và đề xuất 5–10 tiêu chí: tên, bắt buộc/ưu tiên, trọng số,
   câu căn cứ trong JD, câu hỏi truy xuất, từ khóa, từ đồng nghĩa, mô tả mức 1–3.
2. Code kiểm tra bản nháp (không API):
   - câu căn cứ phải có NGUYÊN VĂN trong JD (tiêu chí bám JD, không tự nghĩ ra yêu cầu);
   - không có tiêu chí về tuổi, giới tính, ngoại hình, quê quán... hay danh tiếng trường;
   - 3 mức phải khác nhau, có từ khóa, có câu hỏi truy xuất, có ít nhất một tiêu chí bắt buộc;
   - trọng số được chuẩn hóa về bội số của 5, tổng 100.
   Có lỗi thì gửi lỗi về LLM sửa một lần; vẫn lỗi thì giữ lỗi trong bản nháp để HR thấy.
3. Bản nháp lưu ở data/rubric/drafts/ với trạng thái chờ HR duyệt. load_rubric() KHÔNG đọc thư mục này.
   HR sửa file nếu cần rồi chạy lệnh approve: kiểm tra lại toàn bộ, đạt mới chép sang data/rubric/.

Soạn nháp (TỐN API):  .venv\\Scripts\\python -m src.agents.rubric_agent draft data\\jd\\DA.md --job-id DA_AUTO --yes
HR duyệt (không API): .venv\\Scripts\\python -m src.agents.rubric_agent approve data\\rubric\\drafts\\DA_AUTO.json data\\jd\\DA.md
"""
import argparse
import json
import re
import time
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from src import config
from src.agents.validator import match_form
from src.rubric import Rubric

DRAFT_DIR = config.RUBRIC_DIR / "drafts"
WEIGHT_STEP = 5
FORBIDDEN = re.compile(r"(?<!\w)(tuổi|độ tuổi|giới tính|nam giới|nữ giới|ngoại hình|chiều cao|cân nặng|quê quán|"
                       r"hôn nhân|tôn giáo|dân tộc|sức khỏe|trường top|trường danh tiếng|trường nổi tiếng|"
                       r"age|gender|appearance)(?!\w)", re.I)


class CriterionDraft(BaseModel):
    name: str = Field(description="Tên ngắn của năng lực, ví dụ 'SQL và cơ sở dữ liệu quan hệ'")
    type: Literal["required", "preferred"] = Field(
        description="required nếu JD ghi là yêu cầu/bắt buộc/thành thạo; preferred nếu là ưu tiên, điểm cộng")
    weight: int = Field(ge=5, le=40, description="Trọng số, bội số của 5; tổng mọi tiêu chí là 100")
    jd_evidence: str = Field(description="Cụm từ CHÉP NGUYÊN VĂN từ JD làm căn cứ cho tiêu chí này")
    query: str = Field(description="Câu hỏi để tìm bằng chứng trong CV, ví dụ 'Ứng viên đã dùng SQL trong việc gì?'")
    query_en: str = Field(default="", description="Cùng câu hỏi bằng tiếng Anh, để tìm bằng chứng trong CV viết tiếng Anh")
    keywords: list[str] = Field(description="2–4 từ khóa chính, có tên công cụ/kỹ năng gốc trong JD")
    synonyms: list[str] = Field(description="Cách nói khác, công cụ tương đương mà CV có thể ghi, cả tiếng Việt và tiếng Anh")
    level_1: str = Field(description="Mức 1 (cơ bản): thường là CV có nhắc tới kỹ năng")
    level_2: str = Field(description="Mức 2: đã dùng trong đồ án hoặc công việc cụ thể")
    level_3: str = Field(description="Mức 3: dùng thành thạo, có kết quả, quy mô hoặc độ phức tạp nêu rõ")


class RubricDraft(BaseModel):
    criteria: list[CriterionDraft] = Field(description="5 đến 10 tiêu chí")
    aliases: list[str] = Field(default_factory=list, description=(
        "3–6 cách gọi khác của vị trí mà ứng viên hay ghi trong tiêu đề email hoặc tên file CV: "
        "tiếng Việt, tiếng Anh, viết tắt (ví dụ 'Sale Intern', 'Thực tập sinh kinh doanh', 'Sales')"))


SYSTEM_PROMPT = """Bạn là chuyên viên tuyển dụng, xây rubric chấm CV từ JD.
Quy tắc:
- Mỗi tiêu chí là MỘT năng lực kiểm chứng được qua CV, lấy từ JD. Không tự thêm yêu cầu JD không có.
- jd_evidence phải chép NGUYÊN VĂN một cụm từ trong JD.
- Mô tả mức phải quan sát được trong CV (việc đã làm, công cụ, kết quả), tăng dần từ mức 1 tới mức 3,
  không đòi số năm kinh nghiệm (vị trí có thể dành cho sinh viên, thực tập sinh).
- Không có tiêu chí về tuổi, giới tính, ngoại hình, quê quán, hôn nhân, tôn giáo, dân tộc, sức khỏe,
  hay danh tiếng của trường.
- Từ khóa phải có tên kỹ năng/công cụ gốc trong JD; từ đồng nghĩa là cách CV hay ghi khác đi.
- CV có thể viết tiếng Việt hoặc tiếng Anh: từ đồng nghĩa gồm cả hai thứ tiếng, và query_en là câu hỏi tiếng Anh.
- Trọng số là bội số của 5, tổng bằng 100; năng lực cốt lõi của vị trí có trọng số lớn hơn.
- aliases: các tên gọi khác của CHÍNH vị trí này, không lấy tên vị trí khác."""


# ---------------------------------------------------------------------------
# Kiểm tra và chuẩn hóa (không API)
# ---------------------------------------------------------------------------
def normalize_weights(weights: list[float], step: int = WEIGHT_STEP) -> list[int]:
    """Đưa trọng số về bội số của step, tổng 100, giữ tỉ lệ (chia phần dư lớn nhất), mỗi tiêu chí ít nhất 1 step."""
    units = 100 // step
    total = sum(weights) or 1
    raw = [w / total * units for w in weights]
    out = [max(1, int(r)) for r in raw]
    order = sorted(range(len(raw)), key=lambda i: raw[i] - int(raw[i]), reverse=True)
    i = 0
    while sum(out) < units:
        out[order[i % len(out)]] += 1
        i += 1
    while sum(out) > units:  # do làm tròn lên mức tối thiểu
        j = max(range(len(out)), key=lambda k: out[k])
        out[j] -= 1
    return [u * step for u in out]


def check_draft(draft: RubricDraft, jd_text: str) -> list[str]:
    issues = []
    jd = match_form(jd_text)
    if not 5 <= len(draft.criteria) <= 10:
        issues.append(f"Có {len(draft.criteria)} tiêu chí, cần từ 5 đến 10")
    if not any(c.type == "required" for c in draft.criteria):
        issues.append("Không có tiêu chí bắt buộc nào")
    names = [c.name.strip().lower() for c in draft.criteria]
    if len(names) != len(set(names)):
        issues.append("Có tiêu chí trùng tên")
    for i, c in enumerate(draft.criteria, 1):
        tag = f"Tiêu chí {i} ({c.name})"
        if not match_form(c.jd_evidence) or match_form(c.jd_evidence) not in jd:
            issues.append(f"{tag}: căn cứ \"{c.jd_evidence}\" không có nguyên văn trong JD")
        text = " ".join([c.name, c.query, c.level_1, c.level_2, c.level_3])
        if m := FORBIDDEN.search(text):
            issues.append(f"{tag}: nhắc tới đặc điểm không được dùng để chấm ('{m.group(0)}')")
        if len({match_form(x) for x in (c.level_1, c.level_2, c.level_3)}) < 3:
            issues.append(f"{tag}: ba mức phải có mô tả khác nhau")
        if not c.keywords:
            issues.append(f"{tag}: thiếu từ khóa")
        if not c.query.strip():
            issues.append(f"{tag}: thiếu câu hỏi truy xuất")
    return issues


def to_rubric_dict(draft: RubricDraft, job_id: str, title: str, source_url: str = "",
                   issues: list[str] | None = None, model: str = "") -> dict:
    weights = normalize_weights([c.weight for c in draft.criteria])
    return {
        "job_id": job_id, "title": title, "version": "0.1.0-agent-draft",
        "status": "draft_waiting_hr", "source_url": source_url, "retrieved": date.today().isoformat(),
        "thresholds": {"pass": 70, "review": 50},
        "criteria": [{"id": f"{job_id}{i}", "name": c.name, "type": c.type, "weight": w,
                      "jd_evidence": c.jd_evidence, "query": c.query, "query_en": c.query_en or None,
                      "keywords": c.keywords, "synonyms": c.synonyms,
                      "levels": {"1": c.level_1, "2": c.level_2, "3": c.level_3}}
                     for i, (c, w) in enumerate(zip(draft.criteria, weights), 1)],
        "aliases": [a for a in dict.fromkeys(x.strip() for x in draft.aliases) if a],
        "changelog": [f"{date.today().isoformat()}: Rubric Agent ({model}) soạn nháp từ JD; chờ HR duyệt."],
        "agent_issues": issues or [],
    }


# ---------------------------------------------------------------------------
# Soạn nháp (TỐN API)
# ---------------------------------------------------------------------------
def make_runner(model: str | None = None):
    from src.llm import structured

    return structured(model or config.RUBRIC_AGENT_MODEL, RubricDraft)


def draft_rubric(jd_text: str, job_id: str, title: str, source_url: str = "", runner=None,
                 model: str | None = None, max_retries: int = 1, feedback: str = "") -> tuple[dict, dict]:
    """Trả về (rubric nháp dạng dict, thông tin token). Lỗi còn lại nằm trong rubric["agent_issues"].
    feedback: góp ý của HR khi yêu cầu soạn lại (HR đổi trạng thái vị trí trên Lark thành "Làm lại")."""
    model = model or config.RUBRIC_AGENT_MODEL
    runner = runner or make_runner(model)
    ask = f"Vị trí: {title}\n\nJD:\n{jd_text}"
    if feedback.strip():
        ask += f"\n\nGóp ý của HR cho bản nháp trước (làm theo, miễn không trái các quy tắc trên):\n{feedback.strip()}"
    messages = [("system", SYSTEM_PROMPT), ("human", ask)]
    usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "model": model}
    t0 = time.perf_counter()
    for _ in range(max_retries + 1):
        out = runner.invoke(messages)
        if out.get("parsing_error"):
            raise RuntimeError(f"Rubric Agent trả sai schema: {out['parsing_error']}")
        u = getattr(out["raw"], "usage_metadata", None) or {}
        usage["calls"] += 1
        usage["input_tokens"] += u.get("input_tokens", 0)
        usage["output_tokens"] += u.get("output_tokens", 0)
        draft: RubricDraft = out["parsed"]
        issues = check_draft(draft, jd_text)
        if not issues:
            break
        messages = messages + [("human", "Bản rubric trước có lỗi:\n- " + "\n- ".join(issues) + "\nHãy sửa và trả lại đủ rubric.")]
    usage["seconds"] = round(time.perf_counter() - t0, 2)
    return to_rubric_dict(draft, job_id, title, source_url, issues, model), usage


def approve(draft_path: Path, jd_text: str) -> Path:
    """HR duyệt: kiểm tra lại bản nháp (có thể đã sửa tay), đạt thì chép sang data/rubric/<job_id>.json."""
    return approve_data(json.loads(Path(draft_path).read_text(encoding="utf-8")), jd_text)


DRAFT_ONLY = ("agent_issues", "jd_text", "jd_source", "draft_round", "usage")  # trường chỉ có trong bản nháp


def approve_data(data: dict, jd_text: str) -> Path:
    """Kiểm tra rubric (dict) theo đúng quy tắc của bản nháp; đạt thì ghi data/rubric/<job_id>.json để dùng ngay.
    Lỗi -> ValueError liệt kê từng lỗi (HR đọc được trên Lark)."""
    data = {k: v for k, v in data.items() if k not in DRAFT_ONLY}
    crits = data.get("criteria", [])
    # Gom MỌI lỗi một lần để HR sửa trên Lark một lượt
    issues = []
    total = sum(float(c.get("weight") or 0) for c in crits)
    if abs(total - 100) > 1e-6:
        issues.append(f"Tổng trọng số là {total:g}, phải bằng 100")
    lv = lambda c, k: (c.get("levels") or {}).get(k, "")
    issues += check_draft(RubricDraft.model_construct(aliases=data.get("aliases", []), criteria=[
        CriterionDraft.model_construct(
            name=c.get("name", ""), type=c.get("type", "preferred"), weight=int(float(c.get("weight") or 0)),
            jd_evidence=c.get("jd_evidence", ""), query=c.get("query") or "", query_en=c.get("query_en") or "",
            keywords=c.get("keywords", []), synonyms=c.get("synonyms", []),
            level_1=lv(c, "1"), level_2=lv(c, "2"), level_3=lv(c, "3")) for c in crits]), jd_text)
    if issues:
        raise ValueError("Chưa duyệt được, còn lỗi:\n- " + "\n- ".join(issues))
    try:
        rubric = Rubric.model_validate(data)
    except Exception as e:  # lỗi cấu trúc còn lại (thiếu mức, trọng số âm...) do sửa tay
        raise ValueError(f"Chưa duyệt được, còn lỗi:\n- Rubric không hợp lệ: {e}") from e
    target = config.RUBRIC_DIR / f"{rubric.job_id}.json"
    if target.exists():
        raise FileExistsError(f"Vị trí {rubric.job_id} đã đang tuyển: muốn đổi rubric thì tạm dừng vị trí cũ trước")
    data.update({"status": f"HR đã duyệt {date.today().isoformat()}"})
    data["changelog"] = data.get("changelog", []) + [f"{date.today().isoformat()}: HR duyệt, đưa vào sử dụng."]
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


# ---------------------------------------------------------------------------
# Làm việc với Lark: HR nhập JD và duyệt rubric trên Base (n8n ghi/đọc, Python chỉ chuẩn bị dữ liệu)
# ---------------------------------------------------------------------------
def slug_job_id(title: str, max_len: int = 24) -> str:
    """Mã vị trí từ tên: bỏ dấu, chữ hoa, nối bằng '_' ("Sale Intern" -> "SALE_INTERN")."""
    import unicodedata

    plain = unicodedata.normalize("NFD", title.replace("đ", "d").replace("Đ", "D"))
    plain = "".join(ch for ch in plain if unicodedata.category(ch) != "Mn")
    slug = re.sub(r"[^A-Za-z0-9]+", "_", plain).strip("_").upper()[:max_len].strip("_")
    if not slug:
        raise ValueError("Tên vị trí phải có chữ cái hoặc số")
    return slug


TYPE_VI = {"required": "Bắt buộc", "preferred": "Ưu tiên"}
TYPE_EN = {v: k for k, v in TYPE_VI.items()}


def lark_rows(rubric: dict, round_no: int = 1) -> list[dict]:
    """Mỗi tiêu chí -> một dòng bảng "Tiêu chí vị trí" để HR xem và sửa ngay trên Lark."""
    return [{"Tiêu chí": c["name"], "Mã vị trí": rubric["job_id"], "Mã tiêu chí": c["id"],
             "Loại": TYPE_VI[c["type"]], "Trọng số": c["weight"], "Căn cứ trong JD": c["jd_evidence"],
             "Mức 1": c["levels"]["1"], "Mức 2": c["levels"]["2"], "Mức 3": c["levels"]["3"],
             "Từ khóa": ", ".join(c.get("keywords", [])), "Từ đồng nghĩa": ", ".join(c.get("synonyms", [])),
             "Lần soạn": round_no} for c in rubric["criteria"]]


def _text(v) -> str:
    """Giá trị ô Lark -> chữ: ô văn bản trả về danh sách đoạn [{'text': ...}], ô chọn trả về chuỗi."""
    if v is None:
        return ""
    if isinstance(v, list):
        return "".join(x.get("text", "") if isinstance(x, dict) else str(x) for x in v)
    return str(v)


def apply_rows(draft: dict, rows: list[dict]) -> dict:
    """Ghép các chỉnh sửa của HR trên Lark vào bản nháp. Chỉ lấy các dòng của lần soạn mới nhất.
    HR được sửa tên, loại, trọng số, căn cứ JD, mô tả mức, từ khóa, từ đồng nghĩa; xóa dòng = bỏ tiêu chí;
    thêm dòng mới (không có mã) = thêm tiêu chí, câu hỏi truy xuất tạo từ tên tiêu chí."""
    rows = [r.get("fields", r) for r in rows]
    latest = max((int(float(_text(r.get("Lần soạn")) or 0)) for r in rows), default=0)
    rows = [r for r in rows if int(float(_text(r.get("Lần soạn")) or 0)) == latest]
    old = {c["id"]: c for c in draft["criteria"]}
    split = lambda s: [x.strip() for x in re.split(r"[,;\n]", s) if x.strip()]
    criteria, used = [], set(old)
    for r in rows:
        cid = _text(r.get("Mã tiêu chí")).strip()
        base = dict(old.get(cid) or {})
        if not base:
            n = len(used) + 1
            while f"{draft['job_id']}{n}" in used:
                n += 1
            cid = f"{draft['job_id']}{n}"
            used.add(cid)
            base = {"id": cid, "source": "retrieval"}
        name = _text(r.get("Tiêu chí")).strip() or base.get("name", "")
        base.update({
            "name": name,
            "type": TYPE_EN.get(_text(r.get("Loại")).strip(), base.get("type", "preferred")),
            "weight": float(_text(r.get("Trọng số")) or base.get("weight") or 0),
            "jd_evidence": _text(r.get("Căn cứ trong JD")).strip() or base.get("jd_evidence", ""),
            "levels": {k: _text(r.get(f"Mức {k}")).strip() or base.get("levels", {}).get(k, "") for k in "123"},
            "keywords": split(_text(r.get("Từ khóa"))) or base.get("keywords", []),
            "synonyms": split(_text(r.get("Từ đồng nghĩa"))) or base.get("synonyms", []),
        })
        base.setdefault("query", f"Ứng viên đã thể hiện năng lực {name.lower()} qua việc gì?")
        criteria.append(base)
    return {**draft, "criteria": criteria}


def _read_jd(path: str) -> tuple[str, dict]:
    """Đọc JD markdown; phần đầu giữa hai dòng '---' (job_id, title, source) là thông tin đi kèm."""
    text = Path(path).read_text(encoding="utf-8")
    meta = {}
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip().strip('"')
        text = text[m.end():]
    return text, meta


def main():
    ap = argparse.ArgumentParser(description="Rubric Agent: soạn rubric nháp từ JD và cho HR duyệt")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draft", help="Soạn nháp (TỐN API)")
    d.add_argument("jd")
    d.add_argument("--job-id", required=True, help="Mã vị trí mới, ví dụ MKT hoặc DA_AUTO")
    d.add_argument("--title")
    d.add_argument("--model")
    d.add_argument("--yes", action="store_true")
    a = sub.add_parser("approve", help="HR duyệt bản nháp (không API)")
    a.add_argument("draft")
    a.add_argument("jd")
    args = ap.parse_args()

    if args.cmd == "approve":
        jd, _ = _read_jd(args.jd)
        print(f"Đã duyệt -> {approve(Path(args.draft), jd)}")
        return
    jd, meta = _read_jd(args.jd)
    title = args.title or meta.get("title") or args.job_id
    print(f"JD {args.jd}: {len(jd)} ký tự, vị trí '{title}', model {args.model or config.RUBRIC_AGENT_MODEL}")
    if not args.yes:
        print("Chưa gọi API. Thêm --yes để soạn nháp.")
        return
    rubric, usage = draft_rubric(jd, args.job_id, title, meta.get("source", ""), model=args.model)
    DRAFT_DIR.mkdir(parents=True, exist_ok=True)
    out = DRAFT_DIR / f"{args.job_id}.json"
    out.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"-> {out} | {len(rubric['criteria'])} tiêu chí | {usage}")
    for c in rubric["criteria"]:
        print(f"  {c['id']:7} {c['type']:9} {c['weight']:>3}  {c['name']}  [căn cứ: {c['jd_evidence'][:60]}]")
    for i in rubric["agent_issues"]:
        print("  ! " + i)


if __name__ == "__main__":
    main()
