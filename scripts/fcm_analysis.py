"""Phân cụm mờ (FCM) hồ sơ đã chấm theo 3 nhóm năng lực (KHÔNG gọi API).

Đầu vào: logs/batch/<tên>_<VỊ_TRÍ>.csv (do score_folder.py tạo: mức AI chấm từng tiêu chí).
Đầu ra (logs/fcm/):
- <VỊ_TRÍ>_chi_so.csv     : FPC, PE, Xie–Beni cho c = 2..6 (chọn số cụm)
- <VỊ_TRÍ>_tam_cum.csv    : tâm cụm theo từng nhóm năng lực + nhãn mô tả + số hồ sơ
- <VỊ_TRÍ>_do_thuoc.csv   : độ thuộc của từng hồ sơ vào từng cụm, cụm chính, cờ "lai" (độ thuộc cao nhất < 0,6)
- <VỊ_TRÍ>_doi_chieu.csv  : (khi có --compare) bảng chéo cụm × cột đối chiếu, kèm ARI
- <VỊ_TRÍ>_tom_tat.json   : tóm tắt

Chạy: .venv\\Scripts\\python scripts\\fcm_analysis.py --name mo_phong --job DA [--c 4]
      [--compare CV\\DA\\_dap_an.csv:nguyen_mau]
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import adjusted_rand_score

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from src import config  # noqa: E402
from src.fcm import choose_c, fcm_best  # noqa: E402

GROUPS = json.loads((ROOT / "data" / "fcm_groups.json").read_text(encoding="utf-8"))
OUT = config.LOGS_DIR / "fcm"
AMBIGUOUS = 0.6   # độ thuộc cao nhất dưới mức này: hồ sơ "lai" giữa các cụm


def features(df: pd.DataFrame, job: str) -> pd.DataFrame:
    groups = GROUPS[job]
    feat = pd.DataFrame({g: df[crits].astype(float).mean(axis=1) / 3 for g, crits in groups.items()})
    feat.index = df["file"]
    return feat


def describe(center: np.ndarray, names: list[str]) -> str:
    """Nhãn dễ đọc cho tâm cụm: nhóm nào cao/thấp (mức tuyệt đối trên thang 0–1)."""
    level = lambda v: "cao" if v >= 0.67 else "trung bình" if v >= 0.4 else "thấp"  # noqa: E731
    return "; ".join(f"{n} {level(v)} ({v:.2f})" for n, v in zip(names, center))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="mo_phong")
    ap.add_argument("--job", required=True)
    ap.add_argument("--c", type=int, help="số cụm; mặc định chọn theo Xie–Beni nhỏ nhất")
    ap.add_argument("--m", type=float, default=2.0)
    ap.add_argument("--compare", help="file.csv:cột — đối chiếu cụm với một cột phân loại (theo cột 'file')")
    args = ap.parse_args()

    df = pd.read_csv(config.LOGS_DIR / "batch" / f"{args.name}_{args.job}.csv", encoding="utf-8-sig")
    crits = [c for cs in GROUPS[args.job].values() for c in cs]
    df = df.dropna(subset=crits)
    feat = features(df, args.job)
    x = feat.to_numpy()
    names = list(feat.columns)
    OUT.mkdir(parents=True, exist_ok=True)

    idx = pd.DataFrame(choose_c(x, range(2, 7), args.m))
    idx.to_csv(OUT / f"{args.job}_chi_so.csv", index=False, encoding="utf-8-sig")
    c = args.c or int(idx.loc[idx["xb"].idxmin(), "c"])
    r = fcm_best(x, c, args.m)

    centers = pd.DataFrame(r.centers.round(3), columns=names)
    centers.insert(0, "cum", [f"C{i + 1}" for i in range(c)])
    centers["mo_ta"] = [describe(v, names) for v in r.centers]
    centers["so_ho_so"] = [int((r.labels == i).sum()) for i in range(c)]
    centers["so_ho_so_lai"] = [int(((r.labels == i) & (r.u.max(axis=0) < AMBIGUOUS)).sum()) for i in range(c)]
    centers.to_csv(OUT / f"{args.job}_tam_cum.csv", index=False, encoding="utf-8-sig")

    mem = feat.round(3).copy()
    for i in range(c):
        mem[f"u_C{i + 1}"] = r.u[i].round(3)
    mem["cum_chinh"] = [f"C{i + 1}" for i in r.labels]
    mem["do_thuoc_cao_nhat"] = r.u.max(axis=0).round(3)
    mem["lai"] = mem["do_thuoc_cao_nhat"] < AMBIGUOUS
    mem["tong_diem"] = df.set_index("file")["total"]
    mem.to_csv(OUT / f"{args.job}_do_thuoc.csv", encoding="utf-8-sig")

    summary = {"job": args.job, "n": len(feat), "m": args.m, "c": c, "chon_c": "theo tham số" if args.c else "Xie–Beni nhỏ nhất",
               "chi_so": idx.to_dict("records"), "fpc": round(r.fpc(), 4), "pe": round(r.pe(), 4),
               "xb": round(r.xie_beni(x), 4), "so_ho_so_lai": int(mem["lai"].sum()),
               "tam_cum": centers.to_dict("records")}
    if args.compare:
        path, col = args.compare.rsplit(":", 1)
        ref = pd.read_csv(ROOT / path if not Path(path).is_absolute() else path, encoding="utf-8-sig")
        ref = ref.set_index("file")[col].reindex(mem.index)
        ref = ref.astype(str).str.replace(r"^lai_.*", "lai", regex=True)
        tab = pd.crosstab(mem["cum_chinh"], ref)
        tab.to_csv(OUT / f"{args.job}_doi_chieu.csv", encoding="utf-8-sig")
        ok = ref.notna() & (ref != "nan")
        summary["ari"] = round(float(adjusted_rand_score(ref[ok], mem.loc[ok, "cum_chinh"])), 4)
        summary["doi_chieu"] = tab.to_dict()
    (OUT / f"{args.job}_tom_tat.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(idx.to_string(index=False))
    print(f"\nChọn c = {c} | FPC {summary['fpc']} | PE {summary['pe']} | XB {summary['xb']} | "
          f"hồ sơ lai: {summary['so_ho_so_lai']}/{summary['n']}")
    print(centers.to_string(index=False))
    if "ari" in summary:
        print(f"\nĐối chiếu với cột '{col}': ARI = {summary['ari']}")
        print(tab.to_string())


if __name__ == "__main__":
    main()
