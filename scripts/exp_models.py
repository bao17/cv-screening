"""Thí nghiệm 2: so sánh cấu hình chấm điểm (model của Assessor, số lần chấm lặp).

Bằng chứng truy xuất MỘT lần cho mỗi CV rồi dùng chung cho mọi cấu hình, nên khác biệt chỉ đến từ bước chấm.
Mỗi cấu hình chạy `--repeats` lần (không gọi Reviewer, để đo riêng Assessor + Validator). Số đo:
- Khớp tham chiếu: tỉ lệ tiêu chí cùng mức với đáp án tham chiếu (data/eval/gold, xem make_gold.py);
  "lệch ≤1": chênh không quá một mức;
- Khớp quyết định: đề xuất (đạt / sát ngưỡng / không đạt) giống đề xuất tính từ điểm tham chiếu
  ("không đạt" và "không đạt vì thiếu tiêu chí bắt buộc" tính là một);
- Độ ổn định: tỉ lệ tiêu chí cùng điểm giữa các lần chạy lặp của cùng cấu hình;
- Câu trích sai: số câu trích Validator phải loại; lượt chấm lại;
- Thời gian, token, chi phí trung bình mỗi CV.

Cấu hình viết dạng TÊN=model:số_lần_chấm, cách nhau bằng dấu phẩy.
Xem trước (không API): .venv\\Scripts\\python scripts\\exp_models.py
Chạy (TỐN API):        .venv\\Scripts\\python scripts\\exp_models.py --yes
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config  # noqa: E402
from src.agents.assessor import SYSTEM_PROMPT, build_prompt  # noqa: E402
from src.indexer import build_chunks, embed_texts, estimate_tokens, get_collection, load_parsed, store_chunks  # noqa: E402
from src.prices import cost_usd  # noqa: E402
from src.retriever import retrieve_all  # noqa: E402
from src.rubric import aggregate, load_rubric  # noqa: E402
from src.scoring import needs_llm, score_evidences  # noqa: E402

GOLD_DIR = config.DATA_DIR / "eval" / "gold"
OUT_DIR = config.LOGS_DIR / "exp"
DEFAULT_CONFIGS = "A=gpt-4o-mini:1,B=gpt-5.4-mini:1,C=gpt-5.4:3"
OUTCOME = {"pass": "đạt", "review": "sát ngưỡng", "reject": "không đạt", "reject_flag": "không đạt"}


def ensure_index(cv_id: str, model: str):
    """Embedding các đoạn CV vào kho chính nếu chưa có hoặc đã cũ (model OpenAI: tốn vài phần trăm cent)."""
    _, profile = load_parsed(config.LOGS_DIR / "parsed" / f"{cv_id}.json")
    chunks = build_chunks(cv_id, profile)
    col = get_collection(model=model)
    stored = col.get(where={"cv_id": cv_id}, include=["documents"])
    if dict(zip(stored["ids"], stored["documents"])) != {c.id: c.text for c in chunks}:
        store_chunks(col, chunks, embed_texts([c.text for c in chunks], model)[0])


def parse_configs(s: str) -> list[dict]:
    out = []
    for part in s.split(","):
        name, rest = part.split("=", 1)
        model, samples = rest.rsplit(":", 1)
        out.append({"name": name.strip(), "model": model.strip(), "samples": int(samples)})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--configs", default=DEFAULT_CONFIGS)
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--embedding", default=config.EMBEDDING_MODEL, help="Model embedding cho bước truy xuất")
    ap.add_argument("--limit", type=int, default=0, help="Chỉ chạy N cặp CV × vị trí đầu (để đo thử chi phí)")
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args()
    configs = parse_configs(args.configs)
    golds = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(GOLD_DIR.glob("*.json"))]
    if args.limit:
        golds = golds[:args.limit]
    if not golds:
        print(f"Chưa có đáp án tham chiếu trong {GOLD_DIR}: chạy scripts\\make_gold.py trước")
        return

    # Truy xuất một lần cho mỗi CV. Chưa có kho vector: --yes thì embedding luôn; xem trước thì ước tính bằng BM25.
    cases = []
    for g in golds:
        if args.yes:
            ensure_index(g["cv_id"], args.embedding)
        try:
            evs, _ = retrieve_all(g["cv_id"], g["job_id"], use_dense=True, allow_api=args.yes,
                                  embedding_model=args.embedding)
        except Exception:  # chưa có kho vector hoặc vector câu hỏi (chỉ xảy ra khi xem trước)
            evs, _ = retrieve_all(g["cv_id"], g["job_id"], use_dense=False)
        cases.append((g, load_rubric(g["job_id"]), evs))
    calls = sum(1 for _, rubric, evs in cases for c, ev in zip(rubric.criteria, evs) if needs_llm(c, ev))
    prompt_tokens = estimate_tokens([SYSTEM_PROMPT + build_prompt(c, ev, rubric.title)
                                     for _, rubric, evs in cases for c, ev in zip(rubric.criteria, evs) if needs_llm(c, ev)])
    print(f"{len(cases)} cặp CV × vị trí, {calls} tiêu chí cần LLM, ~{prompt_tokens} token vào cho mỗi lượt chấm cả bộ")
    for cfg in configs:
        n = cfg["samples"] * args.repeats
        est = cost_usd(cfg["model"], prompt_tokens * n, 600 * calls * n)
        print(f"  {cfg['name']}: {cfg['model']} × {cfg['samples']} lần chấm × {args.repeats} lần lặp"
              f" -> ~{prompt_tokens * n} token vào, ước tính {'chưa có giá' if est is None else f'{est:.2f} USD'}")
    if not args.yes:
        print("Chưa gọi API. Thêm --yes để chạy (nên thử --limit 1 trước để đo chi phí thật).")
        return

    results = []
    for cfg in configs:
        for rep in range(args.repeats):
            for g, rubric, evs in cases:
                t0 = time.perf_counter()
                res = score_evidences(g["cv_id"], rubric, evs, model=cfg["model"], samples=cfg["samples"])
                results.append({"config": cfg["name"], "model": cfg["model"], "samples": cfg["samples"], "repeat": rep,
                                "cv_id": g["cv_id"], "job_id": g["job_id"], "seconds": round(time.perf_counter() - t0, 2),
                                "usage": res["usage"], "system_decision": res["system_decision"], "total": res["total"],
                                "scores": {r["criterion_id"]: r["score"] for r in res["criteria"]},
                                "invalid_quotes": sum(len(r["validation"]["invalid_quotes"]) for r in res["criteria"]),
                                "retries": sum(len(r["attempts"]) - 1 for r in res["criteria"]),
                                "votes": {r["criterion_id"]: r["assessment"].get("votes") for r in res["criteria"]}})
            print(f"  {cfg['name']} lần {rep + 1}: xong")

    summary = {}
    for cfg in configs:
        rs = [r for r in results if r["config"] == cfg["name"]]
        exact = within1 = total = dec = 0
        for r in rs:
            g = next(x for x in golds if x["cv_id"] == r["cv_id"] and x["job_id"] == r["job_id"])
            ref = {k: v["level"] for k, v in g["items"].items() if v["level"] is not None}
            for cid, lv in ref.items():
                total += 1
                exact += r["scores"][cid] == lv
                within1 += abs(r["scores"][cid] - lv) <= 1
            if len(ref) == len(r["scores"]):  # so theo 3 nhóm: "không đạt" và "thiếu tiêu chí bắt buộc" là một
                dec += OUTCOME[aggregate(load_rubric(r["job_id"]), ref)["decision"]] == OUTCOME[r["system_decision"]]
        stable = same = 0
        for g in golds:
            reps = [r for r in rs if r["cv_id"] == g["cv_id"] and r["job_id"] == g["job_id"]]
            for cid in reps[0]["scores"] if reps else []:
                same += len({r["scores"][cid] for r in reps}) == 1
                stable += 1
        tin = sum(r["usage"]["input_tokens"] for r in rs)
        tout = sum(r["usage"]["output_tokens"] for r in rs)
        cost = cost_usd(cfg["model"], tin, tout)
        summary[cfg["name"]] = {
            "model": cfg["model"], "samples": cfg["samples"], "exact": round(exact / total, 3) if total else None,
            "within_1": round(within1 / total, 3) if total else None, "decision": round(dec / len(rs), 3) if rs else None,
            "stability": round(same / stable, 3) if stable else None,
            "invalid_quotes_per_cv": round(sum(r["invalid_quotes"] for r in rs) / len(rs), 2),
            "retries_per_cv": round(sum(r["retries"] for r in rs) / len(rs), 2),
            "seconds_per_cv": round(sum(r["seconds"] for r in rs) / len(rs), 1),
            "tokens_per_cv": [tin // len(rs), tout // len(rs)],
            "cost_per_cv_usd": round(cost / len(rs), 4) if cost is not None else None}

    print("\n| Cấu hình | Model | Chấm lặp | Khớp tham chiếu | Lệch ≤1 | Khớp quyết định | Ổn định | Câu trích sai/CV"
          " | Giây/CV | USD/CV |\n|---|---|---|---|---|---|---|---|---|---|")
    for name, s in summary.items():
        print(f"| {name} | {s['model']} | {s['samples']} | {s['exact']} | {s['within_1']} | {s['decision']} | {s['stability']}"
              f" | {s['invalid_quotes_per_cv']} | {s['seconds_per_cv']} | {s['cost_per_cv_usd']} |")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"models_{datetime.now():%Y%m%d_%H%M}.json"
    out.write_text(json.dumps({"configs": configs, "repeats": args.repeats, "embedding": args.embedding,
                               "summary": summary, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n-> {out}")


if __name__ == "__main__":
    main()
