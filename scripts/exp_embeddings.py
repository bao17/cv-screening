"""Thí nghiệm 1: so sánh model embedding cho bước truy xuất (R của RAG).

Với mỗi model embedding và mỗi cách xếp hạng (chỉ embedding | chỉ BM25 | kết hợp RRF), trên các cặp
CV × tiêu chí có bằng chứng trong đáp án tham chiếu (data/eval/gold, xem make_gold.py):
- Recall@k: có ít nhất một đoạn bằng chứng nằm trong k đoạn xếp đầu không;
- MRR: trung bình 1 / thứ hạng của đoạn bằng chứng đầu tiên.
Thêm hai số đo của CẢ hệ thống (kết hợp + cổng lọc, đúng như khi chạy thật):
- Độ phủ bằng chứng: tiêu chí có bằng chứng thì hệ thống có giữ được ít nhất một đoạn đúng không;
- Nhận đúng "không có": tiêu chí không có bằng chứng thì hệ thống có kết luận "không có bằng chứng" không.

Mỗi model dùng một kho riêng trong eval_chroma/ để không ảnh hưởng kho đang chạy thật.
Model "local:..." chạy trên máy (lần đầu tải vài GB, không tốn API); model OpenAI tốn rất ít (vài cent).

Chạy: .venv\\Scripts\\python scripts\\exp_embeddings.py --yes
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config  # noqa: E402
from src.indexer import build_chunks, embed_texts, get_collection, is_local, load_parsed, store_chunks  # noqa: E402
from src.prices import cost_usd  # noqa: E402
from src.retriever import CVRetriever, dense_queries, query_vectors  # noqa: E402
from src.rubric import load_rubric  # noqa: E402

GOLD_DIR = config.DATA_DIR / "eval" / "gold"
EVAL_CHROMA = config.ROOT / "eval_chroma"
OUT_DIR = config.LOGS_DIR / "exp"
MODELS = ["text-embedding-3-small", "text-embedding-3-large", "local:BAAI/bge-m3",
          "local:AITeamVN/Vietnamese_Embedding"]
MODES = ["dense", "bm25", "hybrid"]
KS = (1, 3, 5)


def ensure_index(cv_id: str, model: str) -> int:
    """Embedding các đoạn của CV vào kho thí nghiệm của model nếu chưa có hoặc đã cũ. Trả về token đã tính tiền."""
    _, profile = load_parsed(config.LOGS_DIR / "parsed" / f"{cv_id}.json")
    chunks = build_chunks(cv_id, profile)
    col = get_collection(model=model, path=EVAL_CHROMA)
    stored = col.get(where={"cv_id": cv_id}, include=["documents"])
    if dict(zip(stored["ids"], stored["documents"])) == {c.id: c.text for c in chunks}:
        return 0
    vecs, tokens = embed_texts([c.text for c in chunks], model)
    store_chunks(col, chunks, vecs)
    return tokens


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--models", default=",".join(MODELS))
    ap.add_argument("--yes", action="store_true", help="Cho phép gọi API embedding của OpenAI")
    args = ap.parse_args()
    models = args.models.split(",")
    golds = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(GOLD_DIR.glob("*.json"))]
    if not golds:
        print(f"Chưa có đáp án tham chiếu trong {GOLD_DIR}: chạy scripts\\make_gold.py trước")
        return
    paid = [m for m in models if not is_local(m)]
    if paid and not args.yes:
        print(f"{len(golds)} cặp CV × vị trí. Model OpenAI {paid} tốn vài cent: thêm --yes để chạy.")
        return

    rows, per_case, tokens_used = {}, [], {}
    for model in models:
        t0 = time.perf_counter()
        tokens_used[model] = 0
        for g in golds:
            cv, job = g["cv_id"], g["job_id"]
            tokens_used[model] += ensure_index(cv, model)
            rubric = load_rubric(job)
            crits = [c for c in rubric.criteria if c.source == "retrieval"]
            vecs, used = query_vectors([q for c in crits for q in dense_queries(c)], allow_api=args.yes, model=model)
            tokens_used[model] += used
            r = CVRetriever(cv, embedding_model=model, chroma_path=EVAL_CHROMA)
            for c in crits:
                gold = set(g["items"][c.id]["evidence"])
                qv = [vecs[q] for q in dense_queries(c)]
                ev = r.retrieve(c, qv)
                kept = {h.chunk_id for h in ev.hits}
                case = {"model": model, "cv_id": cv, "criterion_id": c.id, "has_evidence": bool(gold),
                        "system_kept_gold": bool(gold & kept) if gold else None,
                        "system_no_evidence": ev.no_evidence}
                for mode in MODES:
                    if mode == "bm25" and model != models[0]:
                        continue  # BM25 không phụ thuộc model embedding: chỉ tính một lần
                    rank = r.ranking(c, qv, mode)
                    first = next((i for i, cid in enumerate(rank, 1) if cid in gold), None)
                    case[mode] = first
                per_case.append(case)
        print(f"  {model}: xong trong {time.perf_counter() - t0:.0f} giây")

    def summarize(cases, mode):
        with_gold = [c for c in cases if c["has_evidence"] and mode in c]
        if not with_gold:
            return None
        out = {f"R@{k}": round(sum(1 for c in with_gold if c[mode] and c[mode] <= k) / len(with_gold), 3) for k in KS}
        out["MRR"] = round(sum(1 / c[mode] for c in with_gold if c[mode]) / len(with_gold), 3)
        out["n"] = len(with_gold)
        return out

    print("\n| Model | Cách xếp hạng | R@1 | R@3 | R@5 | MRR | n |\n|---|---|---|---|---|---|---|")
    for model in models:
        cases = [c for c in per_case if c["model"] == model]
        for mode in MODES:
            s = summarize(cases, mode)
            if s:
                rows[f"{model}|{mode}"] = s
                name = "(không dùng embedding)" if mode == "bm25" else model
                print(f"| {name} | {mode} | {s['R@1']} | {s['R@3']} | {s['R@5']} | {s['MRR']} | {s['n']} |")
    print("\n| Model | Độ phủ bằng chứng (hệ thống) | Nhận đúng \"không có\" | Token | Chi phí USD |\n|---|---|---|---|---|")
    system = {}
    for model in models:
        cases = [c for c in per_case if c["model"] == model]
        pos = [c for c in cases if c["has_evidence"]]
        neg = [c for c in cases if not c["has_evidence"]]
        cov = round(sum(c["system_kept_gold"] for c in pos) / len(pos), 3) if pos else None
        tn = round(sum(c["system_no_evidence"] for c in neg) / len(neg), 3) if neg else None
        cost = cost_usd(model, tokens_used[model])
        system[model] = {"evidence_coverage": cov, "true_negative": tn, "n_pos": len(pos), "n_neg": len(neg),
                         "tokens": tokens_used[model], "cost_usd": cost}
        print(f"| {model} | {cov} (n={len(pos)}) | {tn} (n={len(neg)}) | {tokens_used[model]} | {cost} |")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"embeddings_{datetime.now():%Y%m%d_%H%M}.json"
    out.write_text(json.dumps({"models": models, "golds": len(golds), "ranking": rows, "system": system,
                               "cases": per_case}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n-> {out}")


if __name__ == "__main__":
    main()
