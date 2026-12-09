"""Tạo bộ đáp án tham chiếu cho thí nghiệm, KHÔNG phụ thuộc Retriever.

Một model mạnh (mặc định gpt-5.5) đọc TOÀN BỘ các đoạn của CV (không qua RAG) và với từng tiêu chí cho biết:
- những đoạn nào là bằng chứng (dùng để đo Recall@k, MRR của các model embedding);
- mức 0–3 theo rubric (dùng làm điểm tham chiếu khi so sánh các model chấm điểm).
Vì không đi qua Retriever, bộ đáp án không bị lỗi bỏ sót của Retriever "tự xác nhận".

Đây là đáp án BẠC (do model tạo), không phải nhãn người gán. Mở file JSON trong data/eval/gold/ để xem lại,
sửa "level" hoặc "evidence" nếu thấy sai và đặt "reviewed_by_human": true; báo cáo ghi rõ số file đã soát tay.

Xem trước (không API):  .venv\\Scripts\\python scripts\\make_gold.py
Chạy (TỐN API):         .venv\\Scripts\\python scripts\\make_gold.py --yes
"""
import argparse
import json
import sys
import time
from pathlib import Path

from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config  # noqa: E402
from src.indexer import build_chunks, estimate_tokens, load_parsed  # noqa: E402
from src.llm import structured  # noqa: E402
from src.prices import cost_usd  # noqa: E402
from src.rubric import load_rubric  # noqa: E402

EVAL_DIR = config.DATA_DIR / "eval"
GOLD_DIR = EVAL_DIR / "gold"
DEFAULT_MODEL = "gpt-5.5"


class GoldItem(BaseModel):
    criterion_id: str
    evidence: list[int] = Field(description="Số thứ tự các đoạn CV chứng minh tiêu chí này (kể cả chỉ liệt kê kỹ năng); không có thì để rỗng")
    level: int = Field(ge=0, le=3, description="Mức theo thang của tiêu chí; 0 nếu CV không có bằng chứng")
    reason: str = Field(description="Một câu giải thích")


class GoldOut(BaseModel):
    items: list[GoldItem]


SYSTEM = """Bạn là chuyên gia tuyển dụng, tạo đáp án tham chiếu để kiểm tra một hệ thống chấm CV.
Đọc TOÀN BỘ các đoạn CV được đánh số. Với MỖI tiêu chí:
- evidence: liệt kê số thứ tự MỌI đoạn có thông tin liên quan tới tiêu chí (kể cả đoạn kỹ năng chỉ liệt kê tên công cụ).
- level: mức cao nhất mà CV chứng minh được theo đúng mô tả mức; điều kiện nào CV không viết thì coi như chưa có.
  Câu phủ định hoặc "đang học" không chứng minh được mức 2, 3. Không dựa vào tên trường, công ty, giới tính, tuổi.
Trả về đủ mọi tiêu chí được hỏi."""


def build_message(cv_id: str, profile, rubric) -> tuple[str, list]:
    chunks = build_chunks(cv_id, profile)
    lines = "\n".join(f"[{i}] {c.text.replace(chr(10), ' | ')}" for i, c in enumerate(chunks, 1))
    crits = "\n\n".join(
        f"{c.id}: {c.name}\n- Mức 1: {c.levels['1']}\n- Mức 2: {c.levels['2']}\n- Mức 3: {c.levels['3']}"
        for c in rubric.criteria)
    return f"=== CÁC ĐOẠN CV ===\n{lines}\n\n=== TIÊU CHÍ ({rubric.title}) ===\n{crits}", chunks


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--force", action="store_true", help="Tạo lại cả file đã có (ghi đè chỉnh sửa tay!)")
    args = ap.parse_args()

    manifest = json.loads((EVAL_DIR / "manifest.json").read_text(encoding="utf-8"))
    jobs = [(cv, job) for cv, js in manifest.items() for job in js
            if (config.LOGS_DIR / "parsed" / f"{cv}.json").exists()]
    todo = [(cv, job) for cv, job in jobs if args.force or not (GOLD_DIR / f"{cv}__{job}.json").exists()]
    tokens = sum(estimate_tokens([SYSTEM, build_message(cv, load_parsed(config.LOGS_DIR / "parsed" / f"{cv}.json")[1],
                                                        load_rubric(job))[0]]) for cv, job in todo)
    est = cost_usd(args.model, tokens, 1500 * len(todo))
    print(f"{len(jobs)} cặp CV × vị trí, cần tạo {len(todo)} | model {args.model} | ~{tokens} token vào"
          f" | ước tính {'chưa có giá' if est is None else f'{est:.3f} USD'} (chưa tính token suy luận)")
    if not args.yes:
        print("Chưa gọi API. Thêm --yes để chạy.")
        return
    GOLD_DIR.mkdir(parents=True, exist_ok=True)
    runner = structured(args.model, GoldOut)
    for cv, job in todo:
        rubric = load_rubric(job)
        _, profile = load_parsed(config.LOGS_DIR / "parsed" / f"{cv}.json")
        msg, chunks = build_message(cv, profile, rubric)
        t0 = time.perf_counter()
        out = runner.invoke([("system", SYSTEM), ("human", msg)])
        if out.get("parsing_error"):
            print(f"  LỖI {cv} × {job}: {out['parsing_error']}")
            continue
        u = getattr(out["raw"], "usage_metadata", None) or {}
        got = {it.criterion_id: it for it in out["parsed"].items}
        items = {}
        for c in rubric.criteria:
            it = got.get(c.id)
            ids = [chunks[i - 1].id for i in (it.evidence if it else []) if 1 <= i <= len(chunks)]
            items[c.id] = {"level": it.level if it else None, "evidence": ids,
                           "evidence_texts": [chunks[i - 1].text for i in (it.evidence if it else []) if 1 <= i <= len(chunks)],
                           "reason": it.reason if it else "model không trả tiêu chí này"}
        (GOLD_DIR / f"{cv}__{job}.json").write_text(json.dumps({
            "cv_id": cv, "job_id": job, "model": args.model, "reviewed_by_human": False,
            "usage": {"input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0),
                      "seconds": round(time.perf_counter() - t0, 2)},
            "items": items}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  {cv} × {job}: " + " ".join(f"{k}={v['level']}" for k, v in items.items()))


if __name__ == "__main__":
    main()
