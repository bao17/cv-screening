"""Reviewer Agent (B) và điều phối theo độ chắc chắn (C).

C. Điều phối: sau khi Assessor + Validator chấm xong, review_targets() chọn những tiêu chí KÉM CHẮC CHẮN,
   chỉ các tiêu chí chấm bằng LLM (quy tắc tra bảng và "không có bằng chứng" không có gì để chấm lại):
   - Assessor tự đánh giá độ tin cậy thấp;
   - Validator đã phải yêu cầu chấm lại, hoặc đã hạ điểm vì thiếu bằng chứng;
   - tiêu chí "nhạy": chỉ cần lệch 1 mức là đổi kết quả của cả hồ sơ (tính đúng bằng aggregate(),
     nên bắt cả ca sát ngưỡng 70/50 lẫn ca tiêu chí bắt buộc có thể rơi về 0).
   Ca chắc chắn thì không gọi Reviewer: không tốn thêm API. graph.py dùng hàm này để rẽ nhánh.

B. Reviewer: một model KHÁC (mặc định gpt-4o, Assessor dùng gpt-4o-mini) chấm lại tiêu chí đó một cách
   độc lập: cùng bằng chứng, cùng cách xét từng mức, nhưng không thấy điểm của Assessor. Kết quả của Reviewer
   cũng đi qua Validator. So sánh hai điểm:
   - giống nhau: giữ nguyên, ghi nhận đã được kiểm tra chéo;
   - lệch 1 mức: giữ điểm của Assessor, nhưng nếu dùng điểm Reviewer làm ĐỔI kết quả thì chuyển HR;
   - lệch từ 2 mức: chuyển HR.
   Điểm của Reviewer không tự thay điểm của Assessor: bất đồng có ảnh hưởng thì người quyết là HR.
"""
import time
from concurrent.futures import ThreadPoolExecutor

from src import config
from src.agents.assessor import assess, make_runner
from src.agents.validator import validate
from src.rubric import aggregate

MAX_REVIEWS = 4  # tối đa số tiêu chí chấm lại mỗi hồ sơ (giới hạn chi phí)
REASONS = {
    "low_confidence": "Assessor tự đánh giá độ tin cậy thấp",
    "validator_retry": "Validator đã phải yêu cầu chấm lại",
    "score_capped": "Điểm bị hạ vì câu trích không chứng minh được mức Assessor đánh dấu",
    "decision_sensitive": "Lệch 1 mức ở tiêu chí này là đổi kết quả của hồ sơ",
}


def _decision(rubric, scores: dict) -> str:
    return aggregate(rubric, scores)["decision"]


def review_targets(rubric, result: dict, max_reviews: int = MAX_REVIEWS) -> list[dict]:
    """Tiêu chí cần Reviewer chấm lại, kèm lý do; ưu tiên tiêu chí bắt buộc và trọng số lớn."""
    scores = {r["criterion_id"]: r["score"] for r in result["criteria"]}
    base = _decision(rubric, scores)
    targets = []
    for r in result["criteria"]:
        if r["method"] != "llm":
            continue
        reasons = []
        if r["assessment"].get("confidence") == "low":
            reasons.append("low_confidence")
        if len(r.get("attempts", [])) > 1:
            reasons.append("validator_retry")
        if r["claimed_score"] > r["score"]:
            reasons.append("score_capped")
        if any(0 <= r["score"] + d <= 3 and _decision(rubric, scores | {r["criterion_id"]: r["score"] + d}) != base
               for d in (-1, 1)):
            reasons.append("decision_sensitive")
        if reasons:
            targets.append({"criterion_id": r["criterion_id"], "reasons": reasons,
                            "_key": (r["type"] != "required", -r["weight"])})
    targets.sort(key=lambda t: t.pop("_key"))
    return targets[:max_reviews]


def review_case(rubric, result: dict, evidences, targets: list[dict] | None = None, runner=None,
                model: str | None = None) -> dict:
    """Reviewer chấm lại độc lập các tiêu chí kém chắc chắn rồi tính lại quyết định. TỐN API (trừ runner giả)."""
    from src.scoring import finalize

    targets = review_targets(rubric, result) if targets is None else targets
    model = model or config.REVIEWER_MODEL
    if not targets:
        return {**result, "review": {"model": model, "targets": [], "reviewed": 0}}
    runner = runner or make_runner(model)
    rows = {r["criterion_id"]: r for r in result["criteria"]}
    ev_by_id = {ev.criterion_id: ev for ev in evidences}
    t0 = time.perf_counter()

    def second_opinion(t):
        c = rubric.get(t["criterion_id"])
        try:
            a = assess(c, ev_by_id[c.id], rubric.title, runner=runner, samples=1)  # không thấy điểm của Assessor
        except Exception as e:  # Reviewer lỗi (vượt trần token, sai schema, mạng): không làm hỏng cả lượt chấm
            return t, None, type(e).__name__, None
        v = validate(a, ev_by_id[c.id])
        return t, a, min(a.score, v.supported_score), v

    with ThreadPoolExecutor(max_workers=len(targets)) as pool:
        opinions = list(pool.map(second_opinion, targets))
    failed = [(t, err) for t, a, err, _ in opinions if a is None]
    opinions = [o for o in opinions if o[1] is not None]
    for t, err in failed:  # giữ điểm Assessor, gắn cờ để HR xem tiêu chí này
        row = rows[t["criterion_id"]]
        row["review"] = {"model": model, "reasons": [REASONS[x] for x in t["reasons"]], "error": err,
                         "reviewer_score": None, "assessor_score": row["score"], "agree": False}
        row["flags"] = row["flags"] + ["reviewer_failed"]

    usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0}
    reviewer_scores = {}
    for t, a, r_score, v in opinions:
        row = rows[t["criterion_id"]]
        for k in usage:
            usage[k] += a.usage.get(k, 0)
        reviewer_scores[row["criterion_id"]] = r_score
        diff = r_score - row["score"]
        row["review"] = {"model": model, "reasons": [REASONS[x] for x in t["reasons"]],
                         "reviewer_score": r_score, "assessor_score": row["score"], "agree": diff == 0,
                         "quotes": [q for lv in a.levels if lv["met"] for q in lv["quotes"]],
                         "reasoning": a.reasoning, "confidence": a.confidence, "validator_issues": v.issues}
        if abs(diff) >= 2:
            row["flags"] = row["flags"] + ["reviewer_disagrees"]

    # Lệch 1 mức chỉ chuyển HR khi dùng điểm của Reviewer làm đổi kết quả của hồ sơ
    scores = {r["criterion_id"]: r["score"] for r in result["criteria"]}
    if _decision(rubric, scores | reviewer_scores) != _decision(rubric, scores):
        for cid, s in reviewer_scores.items():
            if s != scores[cid] and "reviewer_disagrees" not in rows[cid]["flags"]:
                rows[cid]["flags"] = rows[cid]["flags"] + ["reviewer_changes_decision"]

    criteria = list(rows.values())
    out_usage = dict(result["usage"])
    out_usage["review_calls"] = out_usage.get("review_calls", 0) + usage["calls"]
    out_usage["input_tokens"] += usage["input_tokens"]
    out_usage["output_tokens"] += usage["output_tokens"]
    agreed = sum(1 for _, a, s, _ in opinions if rows[a.criterion_id]["review"]["agree"])
    return {**result, **finalize(rubric, criteria), "criteria": criteria, "usage": out_usage,
            "review": {"model": model, "targets": targets, "reviewed": len(opinions), "agreed": agreed,
                       "usage": usage, "seconds": round(time.perf_counter() - t0, 2)}}
