"""Chấm một CV theo rubric: Retriever -> Assessor -> Validator (-> chấm lại) -> tổng điểm.

Các tiêu chí chấm song song (ThreadPoolExecutor), graph.py (LangGraph) đóng gói thành node assess.
Mỗi bước ghi token và thời gian để phục vụ mục 4.3 (độ trễ, token, chi phí).

Xem kế hoạch, ước tính token (KHÔNG API):
    .venv\\Scripts\\python -m src.scoring cv_001_da_strong DA
Chấm thật (TỐN API):
    .venv\\Scripts\\python -m src.scoring cv_001_da_strong DA --model gpt-4o-mini --yes
"""
import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor

from src import config
from src.agents.assessor import SYSTEM_PROMPT, assess, build_prompt, make_runner, sample_temperature
from src.agents.validator import llm_review, validate
from src.indexer import estimate_tokens
from src.retriever import retrieve_all
from src.rubric import aggregate, load_rubric, job_ids

OUT_DIR = config.LOGS_DIR / "scores"


def plan(cv_id: str, job_id: str) -> dict:
    """Cho biết sẽ gọi LLM bao nhiêu lần và ước tính token đầu vào, không gọi API."""
    rubric = load_rubric(job_id)
    evidences, _ = retrieve_all(cv_id, job_id, use_dense=True, allow_api=False)
    prompts = [SYSTEM_PROMPT + build_prompt(c, ev, rubric.title)
               for c, ev in zip(rubric.criteria, evidences) if needs_llm(c, ev)]
    return {"criteria": len(rubric.criteria), "llm_calls": len(prompts),
            "skipped_no_evidence": [ev.criterion_id for c, ev in zip(rubric.criteria, evidences)
                                    if ev.no_evidence and not c.rules],
            "rule_based": [c.id for c in rubric.criteria if c.rules],
            "est_input_tokens": estimate_tokens(prompts)}


def needs_llm(c, ev) -> bool:
    return not c.rules and not ev.no_evidence


def score_cv(cv_id: str, job_id: str, model: str | None = None, runner=None, max_retries: int = 1,
             use_llm_review: bool = False, review_runner=None) -> dict:
    """Truy xuất rồi chấm toàn bộ tiêu chí. TỐN API (trừ khi truyền runner giả)."""
    t_start = time.perf_counter()
    rubric = load_rubric(job_id)
    evidences, emb_tokens = retrieve_all(cv_id, job_id, use_dense=True, allow_api=False)
    res = score_evidences(cv_id, rubric, evidences, model, runner, max_retries, use_llm_review, review_runner)
    res.update({"query_embedding_tokens": emb_tokens, "seconds": round(time.perf_counter() - t_start, 2)})
    return res


def score_one(c, ev, job_title: str, runner, max_retries: int = 1, use_llm_review: bool = False,
              review_runner=None, model: str | None = None, samples: int | None = None) -> tuple[dict, dict]:
    """Chấm một tiêu chí: Assessor -> Validator -> chấm lại. Trả về (dòng kết quả, token đã dùng).
    Các tiêu chí độc lập với nhau nên score_evidences chạy hàm này song song."""
    t0 = time.perf_counter()
    usage = {"assessor_calls": 0, "review_calls": 0, "input_tokens": 0, "output_tokens": 0}

    def count(a):
        usage["assessor_calls"] += a.usage.get("calls", 0)
        usage["input_tokens"] += a.usage.get("input_tokens", 0)
        usage["output_tokens"] += a.usage.get("output_tokens", 0)

    a = assess(c, ev, job_title, runner=runner, samples=samples)
    count(a)
    v = validate(a, ev)
    attempts = [{"claimed": a.score, "supported": v.supported_score, "issues": v.issues, "warnings": v.warnings}]
    while not v.ok and len(attempts) <= max_retries:
        a = assess(c, ev, job_title, runner=runner, feedback=v.issues, samples=samples)
        count(a)
        v = validate(a, ev)
        attempts.append({"claimed": a.score, "supported": v.supported_score, "issues": v.issues,
                         "warnings": v.warnings})
    # Điểm cuối không vượt quá mức có câu trích hợp lệ chống lưng
    final = min(a.score, v.supported_score)
    review = None
    if use_llm_review and not a.skipped_llm:
        review = llm_review(c, a, runner=review_runner, model=model)
        v.llm_review = review
        usage["review_calls"] += 1
        usage["input_tokens"] += review["usage"]["input_tokens"]
        usage["output_tokens"] += review["usage"]["output_tokens"]
    flags = []
    if not v.ok:
        flags.append("validator_failed")
    if review and not review["agree"]:
        flags.append("reviewer_disagrees")
    row = {"criterion_id": c.id, "name": c.name, "type": c.type, "weight": c.weight,
           "score": final, "claimed_score": a.score, "method": a.method, "flags": flags, "assessment": a.to_dict(),
           "validation": v.to_dict(), "attempts": attempts, "seconds": round(time.perf_counter() - t0, 2),
           "evidence": {"no_evidence": ev.no_evidence, "contexts": ev.contexts}}
    return row, usage


def finalize(rubric, rows: list[dict]) -> dict:
    """Tổng điểm và quyết định từ các dòng đã chấm. Có tiêu chí bị gắn cờ thì chuyển HR (needs_review).
    Tách riêng để Reviewer Agent tính lại sau khi gắn thêm cờ."""
    agg = aggregate(rubric, {r["criterion_id"]: r["score"] for r in rows})
    flagged = [r["criterion_id"] for r in rows if r["flags"]]
    return {"total": agg["total"], "system_decision": agg["decision"],
            "decision": "needs_review" if flagged else agg["decision"],
            "required_zero": agg["required_zero"], "flagged_criteria": flagged}


def score_evidences(cv_id: str, rubric, evidences, model: str | None = None, runner=None, max_retries: int = 1,
                    use_llm_review: bool = False, review_runner=None,
                    parallel: int = config.PARALLEL_CRITERIA, samples: int | None = None) -> dict:
    """Chấm từ bằng chứng đã truy xuất: Assessor -> Validator -> chấm lại -> tổng điểm (dùng chung với graph.py).

    Các tiêu chí được chấm song song (tối đa `parallel` lượt gọi cùng lúc): thời gian chờ còn xấp xỉ
    tiêu chí chậm nhất thay vì tổng của mọi tiêu chí. Chi phí không đổi. parallel=1 là chạy tuần tự.
    samples: số lần chấm lặp mỗi tiêu chí (mặc định ASSESSOR_SAMPLES)."""
    t_start = time.perf_counter()
    samples = samples or config.ASSESSOR_SAMPLES
    if runner is None and any(needs_llm(c, ev) for c, ev in zip(rubric.criteria, evidences)):
        runner = make_runner(model, sample_temperature(samples))
    work = lambda pair: score_one(pair[0], pair[1], rubric.title, runner, max_retries, use_llm_review,
                                  review_runner, model, samples)
    pairs = list(zip(rubric.criteria, evidences))
    with ThreadPoolExecutor(max_workers=max(1, min(parallel, len(pairs)))) as pool:
        done = list(pool.map(work, pairs))  # map giữ đúng thứ tự tiêu chí
    rows = [row for row, _ in done]
    usage = {k: sum(u[k] for _, u in done) for k in ("assessor_calls", "review_calls", "input_tokens", "output_tokens")}
    return {"cv_id": cv_id, "job_id": rubric.job_id, "rubric_version": rubric.version,
            "model": model or config.MODEL_STRONG, "samples": samples, **finalize(rubric, rows), "criteria": rows,
            "usage": usage, "parallel": parallel,
            "sequential_seconds": round(sum(r["seconds"] for r in rows), 2),  # nếu chạy lần lượt (để so sánh)
            "seconds": round(time.perf_counter() - t_start, 2)}


def main():
    ap = argparse.ArgumentParser(description="Chấm một CV theo rubric")
    ap.add_argument("cv_id")
    ap.add_argument("job_id", choices=job_ids())
    ap.add_argument("--model", default=None, help=f"Mặc định {config.MODEL_STRONG}")
    ap.add_argument("--llm-review", action="store_true", help="Thêm lớp kiểm tra chéo bằng LLM (TỐN thêm API)")
    ap.add_argument("--yes", action="store_true", help="Cho phép gọi API")
    args = ap.parse_args()

    p = plan(args.cv_id, args.job_id)
    print(f"{args.cv_id} x {args.job_id}: {p['criteria']} tiêu chí, {p['llm_calls']} lần gọi Assessor"
          f" (bỏ qua vì không có bằng chứng: {p['skipped_no_evidence'] or 'không'};"
          f" chấm bằng quy tắc: {p['rule_based'] or 'không'}),"
          f" ước tính ~{p['est_input_tokens']} token vào")
    if not args.yes:
        print("Chưa gọi API. Thêm --yes để chấm thật.")
        return
    res = score_cv(args.cv_id, args.job_id, model=args.model, use_llm_review=args.llm_review)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"{args.cv_id}__{args.job_id}.json"
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    for r in res["criteria"]:
        lv = next((x for x in r["assessment"]["levels"] if x["level"] == r["score"]), None)
        q = lv["quotes"][0]["text"][:70] if lv and lv["quotes"] else ""
        tag = " (quy tắc)" if r["method"] == "rule" else ""
        claimed = f" (LLM đánh dấu {r['claimed_score']})" if r["claimed_score"] != r["score"] else ""
        print(f"  {r['criterion_id']:4} {r['score']}{tag}{claimed}  "
              f"{'[' + ','.join(r['flags']) + '] ' if r['flags'] else ''}{q}")
    print(f"Tổng {res['total']} | hệ thống đề xuất: {res['system_decision']} | quyết định: {res['decision']}"
          f" | {res['usage']} | {res['seconds']} giây -> {out}")


if __name__ == "__main__":
    main()
