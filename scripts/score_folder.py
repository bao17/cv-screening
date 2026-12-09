"""Chấm hàng loạt mọi CV trong một hoặc nhiều thư mục qua API /screen (đúng cấu hình đang chạy). TỐN API.

- Vị trí lấy theo tên thư mục (CV/DA -> DA) hoặc --job.
- CV đã có kết quả chấm cho vị trí đó (logs/runs/<cv_id>__<job>.json) thì bỏ qua, không tốn tiền lần hai.
- Dừng khi tổng chi phí vượt --max-usd.
- Kết quả gom vào logs/batch/<tên>.csv: tổng điểm, quyết định, mức AI chấm từng tiêu chí, chi phí, thời gian.

Chạy (API phải đang chạy):
  .venv\\Scripts\\python scripts\\score_folder.py CV\\DA CV\\BA --yes --workers 2 --max-usd 3
Không có --yes: chỉ in danh sách sẽ chấm và ước tính chi phí.
"""
import argparse
import csv
import hashlib
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")
from src import config  # noqa: E402
from src.prices import cost_usd  # noqa: E402
from src.rubric import job_ids, load_rubric  # noqa: E402

RUNS = config.LOGS_DIR / "runs"
OUT_DIR = config.LOGS_DIR / "batch"
EST_USD_PER_CV = 0.02          # đo trên 5 CV chạy thử 12/11/2026: trung bình 0,019 USD
MODEL_OF = {"parse": config.PARSER_MODEL, "assess": config.ASSESSOR_MODEL, "review": config.REVIEWER_MODEL,
            "feedback": config.MODEL_SMALL}


def cv_id_of(path: Path) -> str:
    return "cv_" + hashlib.sha1(path.read_bytes()).hexdigest()[:12]   # giống API /screen


def run_cost(run: dict) -> float:
    total = 0.0
    for s in run.get("steps", []):
        if s.get("input_tokens") or s.get("output_tokens"):
            total += cost_usd(MODEL_OF.get(s["node"], config.MODEL_SMALL), s.get("input_tokens", 0),
                              s.get("output_tokens", 0)) or 0
        if s.get("embedding_tokens"):
            total += cost_usd(config.EMBEDDING_MODEL, s["embedding_tokens"]) or 0
    return total


def row_of(path: Path, job: str, run: dict, cost: float | None, wall: float | None) -> dict:
    res = run.get("result") or {}
    ai = {c["criterion_id"]: c["score"] for c in res.get("criteria", [])}
    return {"file": path.stem, "job": job, "cv_id": run.get("cv_id"), "status": run.get("status"),
            "decision": res.get("decision"), "total": res.get("total"),
            **{c.id: ai.get(c.id) for c in load_rubric(job).criteria},
            "reviewed": (res.get("review") or {}).get("reviewed", 0),
            "cost_usd": None if cost is None else round(cost, 5), "seconds": wall}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folders", nargs="+")
    ap.add_argument("--job", choices=job_ids(), help="mặc định lấy theo tên thư mục")
    ap.add_argument("--yes", action="store_true", help="cho phép gọi API (TỐN TIỀN)")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--max-usd", type=float, default=3.0)
    ap.add_argument("--name", default="batch")
    args = ap.parse_args()

    todo, done = [], []
    for folder in args.folders:
        folder = Path(folder) if Path(folder).is_absolute() else ROOT / folder
        job = args.job or folder.name.upper()
        if job not in job_ids():
            sys.exit(f"Không biết vị trí của thư mục {folder} (dùng --job)")
        for f in sorted(folder.glob("*")):
            if f.suffix.lower() not in (".pdf", ".docx"):
                continue
            run_file = RUNS / f"{cv_id_of(f)}__{job}.json"
            (done if run_file.exists() else todo).append((f, job, run_file))
    print(f"Đã chấm: {len(done)} | cần chấm: {len(todo)} | ước tính ~{len(todo) * EST_USD_PER_CV:.2f} USD")
    if not args.yes:
        print("Chưa gọi API. Thêm --yes để chấm.")
        return

    token = os.environ["SCREENING_API_TOKEN"]
    lock, spent, rows = threading.Lock(), [0.0], {}
    stop = threading.Event()

    def score(item):
        f, job, run_file = item
        if stop.is_set():
            return f, None
        t0 = time.time()
        try:
            with open(f, "rb") as fh:
                r = httpx.post("http://localhost:8000/screen", headers={"X-API-Key": token},
                               files={"file": (f.name, fh)}, data={"position": load_rubric(job).title}, timeout=900)
            r.raise_for_status()
        except Exception as e:  # noqa: BLE001 - ghi lại rồi chấm tiếp CV khác
            return f, {"file": f.stem, "job": job, "status": f"lỗi: {type(e).__name__} {str(e)[:120]}"}
        run = json.loads(run_file.read_text(encoding="utf-8"))
        cost = run_cost(run)
        with lock:
            spent[0] += cost
            if spent[0] > args.max_usd:
                stop.set()
        return f, row_of(f, job, run, cost, round(time.time() - t0, 1))

    with ThreadPoolExecutor(args.workers) as ex:
        futures = [ex.submit(score, it) for it in todo]
        for i, fut in enumerate(as_completed(futures), 1):
            f, row = fut.result()
            if row:
                rows[f] = row
                print(f"[{i}/{len(todo)}] {f.name}: {row.get('decision')} {row.get('total')} | "
                      f"{row.get('cost_usd')} USD | tổng {spent[0]:.3f} USD", flush=True)
    for f, job, run_file in done:   # gộp cả CV chấm từ trước để file kết quả đủ
        rows.setdefault(f, row_of(f, job, json.loads(run_file.read_text(encoding="utf-8")), None, None))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for job in sorted({r["job"] for r in rows.values()}):
        jr = [r for r in rows.values() if r["job"] == job]
        keys = list(dict.fromkeys(k for r in jr for k in r))
        out = OUT_DIR / f"{args.name}_{job}.csv"
        with open(out, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=keys)
            w.writeheader()
            w.writerows(sorted(jr, key=lambda r: r["file"]))
        print(f"{out}: {len(jr)} dòng")
    print(f"XONG. Chi phí lần này: {spent[0]:.3f} USD" + (" (dừng sớm vì chạm --max-usd)" if stop.is_set() else ""))


if __name__ == "__main__":
    main()
