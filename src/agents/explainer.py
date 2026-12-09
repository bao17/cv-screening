"""Explainer Agent (F): giải thích vì sao hồ sơ được điểm và đề xuất như vậy (XAI).

Chạy bằng code, KHÔNG gọi API. Ba lớp giải thích cho mỗi hồ sơ:
1. Đóng góp từng tiêu chí (SHAP). Điểm tổng là hàm cộng tính: tổng (điểm_i / 3 × trọng số_i). Với mô hình
   cộng tính, giá trị SHAP so với một hồ sơ tham chiếu tính được CHÍNH XÁC, không cần lấy mẫu:
       φ_i = trọng số_i / 3 × (điểm_i − điểm tham chiếu_i),   giá trị gốc + Σ φ_i = điểm tổng.
   Hồ sơ tham chiếu = trung bình các hồ sơ đã chấm cho cùng vị trí (khi có đủ MIN_REFERENCE_RUNS lượt),
   nếu chưa đủ thì dùng mức giữa thang (1,5), tức 50 điểm. φ_i > 0: tiêu chí kéo điểm lên so với tham chiếu.
   Lưu ý: SHAP giải thích ĐIỂM TỔNG; luật "tiêu chí bắt buộc bằng 0 thì không đạt" là một cổng riêng,
   nên được nêu thẳng trong phần giải thích chứ không lẫn vào φ.
2. Phản thực (counterfactual): tăng ít mức nhất ở những tiêu chí nào thì đề xuất chuyển thành "đạt"; với hồ sơ
   đạt thì ngược lại: giảm ít mức nhất bao nhiêu thì rớt (độ vững của kết quả). Tìm vét cạn, dùng đúng aggregate().
3. Bằng chứng: câu trích nguyên văn của mức đạt được và điều kiện còn thiếu để lên mức kế tiếp.

Giải thích toàn cục (CLI): trung bình |φ_i| trên mọi hồ sơ đã chấm của một vị trí -> tiêu chí nào thực sự
quyết định kết quả, so với trọng số đặt trong rubric.
    .venv\\Scripts\\python -m src.agents.explainer DA
"""
import argparse
import json
from itertools import combinations_with_replacement
from pathlib import Path

from src import config
from src.rubric import MAX_LEVEL, aggregate, load_rubric, job_ids

RUNS_DIR = config.LOGS_DIR / "runs"
MIN_REFERENCE_RUNS = 5
MAX_STEPS = 4  # phản thực: xét tối đa 4 mức thay đổi
RANK = {"reject_flag": 0, "reject": 1, "review": 2, "pass": 3}
DECISION_VI = {"pass": "đạt", "review": "sát ngưỡng", "reject": "không đạt", "reject_flag": "không đạt (thiếu tiêu chí bắt buộc)"}


# ---------------------------------------------------------------------------
# Hồ sơ tham chiếu
# ---------------------------------------------------------------------------
def load_results(job_id: str, runs_dir: Path | None = None) -> list[dict]:
    """Kết quả chấm đã lưu (logs/runs/*__<job>.json) có điểm, dùng cho tham chiếu và giải thích toàn cục."""
    out = []
    for f in sorted(Path(runs_dir or RUNS_DIR).glob(f"*__{job_id}.json")):
        res = json.loads(f.read_text(encoding="utf-8")).get("result")
        if res and res.get("criteria"):
            out.append(res)
    return out


def reference_scores(rubric, results: list[dict] | None = None) -> tuple[dict[str, float], str]:
    """Điểm tham chiếu từng tiêu chí: trung bình các hồ sơ đã chấm, hoặc mức giữa thang khi chưa đủ dữ liệu."""
    results = load_results(rubric.job_id) if results is None else results
    if len(results) >= MIN_REFERENCE_RUNS:
        mean = {c.id: sum(_scores(r).get(c.id, 0) for r in results) / len(results) for c in rubric.criteria}
        return mean, f"trung bình {len(results)} hồ sơ đã chấm"
    return {c.id: MAX_LEVEL / 2 for c in rubric.criteria}, "mức giữa thang (chưa đủ hồ sơ đã chấm)"


def _scores(result: dict) -> dict[str, int]:
    return {r["criterion_id"]: r["score"] for r in result["criteria"]}


# ---------------------------------------------------------------------------
# 1. SHAP
# ---------------------------------------------------------------------------
def shap_values(rubric, scores: dict, reference: dict) -> tuple[float, dict[str, float]]:
    """(giá trị gốc, φ từng tiêu chí). Chính xác cho mô hình cộng tính."""
    base = sum(c.weight / MAX_LEVEL * reference[c.id] for c in rubric.criteria)
    phi = {c.id: c.weight / MAX_LEVEL * (scores[c.id] - reference[c.id]) for c in rubric.criteria}
    return base, phi


# ---------------------------------------------------------------------------
# 2. Phản thực
# ---------------------------------------------------------------------------
def counterfactuals(rubric, scores: dict, direction: int, target, max_steps: int = MAX_STEPS,
                    limit: int = 3) -> list[dict]:
    """Các cách thay đổi ÍT MỨC NHẤT (tăng nếu direction=+1, giảm nếu -1) để quyết định thỏa target(decision).
    Trả về [] nếu không có cách nào trong max_steps mức."""
    ids = [c.id for c in rubric.criteria]
    for k in range(1, max_steps + 1):
        found = []
        for combo in combinations_with_replacement(ids, k):
            change = {cid: combo.count(cid) * direction for cid in set(combo)}
            new = {cid: scores[cid] + change.get(cid, 0) for cid in ids}
            if any(not 0 <= v <= MAX_LEVEL for v in new.values()):
                continue
            agg = aggregate(rubric, new)
            if target(agg["decision"]):
                found.append({"changes": [{"criterion_id": cid, "name": rubric.get(cid).name,
                                           "from": scores[cid], "to": new[cid]} for cid in sorted(change, key=ids.index)],
                              "levels": k, "new_total": agg["total"], "new_decision": agg["decision"]})
        if found:
            # Ưu tiên ít tiêu chí phải đổi, rồi tiêu chí bắt buộc, rồi trọng số lớn
            found.sort(key=lambda f: (len(f["changes"]),
                                      -sum(rubric.get(x["criterion_id"]).type == "required" for x in f["changes"]),
                                      -sum(rubric.get(x["criterion_id"]).weight for x in f["changes"])))
            return found[:limit]
    return []


def _describe(cf: dict) -> str:
    return ", ".join(f"{x['criterion_id']} {x['name']} từ mức {x['from']} lên {x['to']}" if x["to"] > x["from"]
                     else f"{x['criterion_id']} {x['name']} từ mức {x['from']} xuống {x['to']}" for x in cf["changes"])


# ---------------------------------------------------------------------------
# Giải thích một hồ sơ
# ---------------------------------------------------------------------------
def explain(rubric, result: dict, reference: tuple[dict, str] | None = None) -> dict:
    scores = _scores(result)
    ref, ref_source = reference or reference_scores(rubric)
    base, phi = shap_values(rubric, scores, ref)
    decision = aggregate(rubric, scores)["decision"]  # quyết định của công thức (trước khi gắn cờ cho HR)
    rows = {r["criterion_id"]: r for r in result["criteria"]}

    contributions = []
    for c in rubric.criteria:
        r = rows[c.id]
        levels = r["assessment"].get("levels") or []
        reached = next((lv for lv in levels if lv["level"] == r["score"]), None)
        nxt = next((lv for lv in levels if lv["level"] == r["score"] + 1), None)
        contributions.append({
            "criterion_id": c.id, "name": c.name, "type": c.type, "weight": c.weight, "score": r["score"],
            "points": round(r["score"] / MAX_LEVEL * c.weight, 2), "shap": round(phi[c.id], 2),
            "evidence": reached["quotes"][0]["text"] if reached and reached["quotes"] else "",
            "missing_for_next": (nxt or {}).get("missing") or "",
            "method": r["method"], "reviewed": bool(r.get("review"))})
    contributions.sort(key=lambda x: -abs(x["shap"]))

    up = [] if decision == "pass" else counterfactuals(rubric, scores, +1, lambda d: d == "pass")
    down = counterfactuals(rubric, scores, -1, lambda d: RANK[d] < RANK["pass"]) if decision == "pass" else []
    exp = {"method": "SHAP chính xác cho điểm tổng cộng tính + phản thực + bằng chứng trích dẫn",
           "base_value": round(base, 2), "reference": ref_source, "total": result["total"],
           "formula_decision": decision, "contributions": contributions,
           "counterfactual_to_pass": up, "counterfactual_to_fail": down,
           "check": round(base + sum(phi.values()) - result["total"], 2)}  # phải bằng 0 (điểm tổng làm tròn 2 số)
    exp["text"] = explanation_text(exp, result)
    return exp


def explanation_text(exp: dict, result: dict) -> str:
    lines = [f"Giải thích: điểm {exp['total']} so với hồ sơ tham chiếu {exp['base_value']} ({exp['reference']})."]
    pos = [c for c in exp["contributions"] if c["shap"] > 0][:3]
    neg = [c for c in exp["contributions"] if c["shap"] < 0][:3]
    if pos:
        lines.append("Kéo điểm lên: " + "; ".join(
            f"{c['criterion_id']} {c['name']} {c['shap']:+.1f}" + (f" (\"{c['evidence'][:80]}\")" if c["evidence"] else "")
            for c in pos))
    if neg:
        lines.append("Kéo điểm xuống: " + "; ".join(
            f"{c['criterion_id']} {c['name']} {c['shap']:+.1f}" + (f" (còn thiếu: {c['missing_for_next'][:80]})"
                                                                    if c["missing_for_next"] else "")
            for c in neg))
    if result.get("required_zero"):
        lines.append("Không đạt vì tiêu chí bắt buộc bằng 0 (luật riêng, không phụ thuộc điểm tổng): "
                     + ", ".join(result["required_zero"]))
    if exp["counterfactual_to_pass"]:
        cf = exp["counterfactual_to_pass"][0]
        lines.append(f"Phản thực: nếu {_describe(cf)} thì đề xuất chuyển thành đạt ({cf['new_total']} điểm).")
    elif exp["formula_decision"] != "pass":
        lines.append(f"Phản thực: cần cải thiện hơn {MAX_STEPS} mức mới đạt.")
    if exp["counterfactual_to_fail"]:
        cf = exp["counterfactual_to_fail"][0]
        lines.append(f"Độ vững: kết quả đạt chỉ đổi khi {_describe(cf)} "
                     f"(còn {cf['new_total']} điểm, {DECISION_VI[cf['new_decision']]}); "
                     f"tức phải sai ít nhất {cf['levels']} mức.")
    elif exp["formula_decision"] == "pass":
        lines.append(f"Độ vững: phải sai hơn {MAX_STEPS} mức mới đổi kết quả đạt.")
    reviewed = [c for c in exp["contributions"] if c["reviewed"]]
    if reviewed:
        lines.append("Đã được Reviewer chấm lại độc lập: " + ", ".join(c["criterion_id"] for c in reviewed))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Giải thích toàn cục
# ---------------------------------------------------------------------------
def global_importance(rubric, results: list[dict]) -> list[dict]:
    """Trung bình |φ| từng tiêu chí trên nhiều hồ sơ, so với trọng số trong rubric."""
    ref, _ = reference_scores(rubric, results)
    rows = []
    for c in rubric.criteria:
        vals = [shap_values(rubric, _scores(r), ref)[1][c.id] for r in results]
        rows.append({"criterion_id": c.id, "name": c.name, "weight": c.weight,
                     "mean_abs_shap": round(sum(abs(v) for v in vals) / len(vals), 2) if vals else 0.0,
                     "mean_shap": round(sum(vals) / len(vals), 2) if vals else 0.0})
    return sorted(rows, key=lambda x: -x["mean_abs_shap"])


def main():
    ap = argparse.ArgumentParser(description="Giải thích toàn cục (SHAP) trên các hồ sơ đã chấm, không API")
    ap.add_argument("job_id", choices=job_ids())
    args = ap.parse_args()
    rubric = load_rubric(args.job_id)
    results = load_results(args.job_id)
    if not results:
        print(f"Chưa có hồ sơ nào đã chấm cho {args.job_id} trong {RUNS_DIR}")
        return
    rows = global_importance(rubric, results)
    print(f"{len(results)} hồ sơ {args.job_id}; tham chiếu: {reference_scores(rubric, results)[1]}")
    for r in rows:
        print(f"  {r['criterion_id']:4} trọng số {r['weight']:>4} | trung bình |SHAP| {r['mean_abs_shap']:>6} | {r['name']}")
    out = config.LOGS_DIR / f"explain_global_{args.job_id}.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"-> {out}")


if __name__ == "__main__":
    main()
