"""Tạo 2 notebook phân tích cho Chương 4 (nội dung ô code ở dưới). Sau đó chạy bằng run_notebook.py để lưu kết quả.

  python notebooks\\tao_notebook.py
  python notebooks\\run_notebook.py notebooks\\01_fcm_nhom_nang_luc.ipynb notebooks\\02_bieu_do_chuong4.ipynb
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent

SETUP = r'''%matplotlib inline
import json, sys
from pathlib import Path
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter

ROOT = Path.cwd().parent                     # notebook nằm trong thư mục notebooks/ của dự án
sys.path.insert(0, str(ROOT))
FIGS = ROOT / "report" / "figs"               # ảnh lưu thẳng vào thư mục hình của báo cáo
plt.rcParams.update({"font.family": "Times New Roman", "font.size": 13, "axes.spines.top": False,
                     "axes.spines.right": False, "savefig.dpi": 220, "figure.dpi": 90})
BLUE, PINK, GREEN, GREY, PURPLE = "#003DA4", "#E7256D", "#2E7D4F", "#9AA3AF", "#5B3BA8"
COMMA = FuncFormatter(lambda v, _: f"{v:g}".replace(".", ","))   # số thập phân kiểu Việt Nam
pd.set_option("display.width", 160)
print("Python", sys.version.split()[0], "| numpy", np.__version__, "| pandas", pd.__version__)
'''

FCM = [
    ("md", """# Phân cụm mờ (FCM) hồ sơ ứng viên theo nhóm năng lực

Notebook chạy lại toàn bộ phần FCM của Chương 4 từ **kết quả chấm điểm đã lưu** (không gọi API):

1. Đọc mức điểm (0–3) AI chấm cho từng tiêu chí của 50 hồ sơ Data Analyst và 50 hồ sơ Business Analyst.
2. Gom 8–9 tiêu chí thành **3 nhóm năng lực** (đặc trưng đầu vào của FCM).
3. Chọn số cụm c bằng chỉ số FPC, PE, Xie–Beni.
4. Chạy FCM, đặt tên cụm theo nhóm năng lực nổi trội, xem độ thuộc và hồ sơ "lai".
5. Đối chiếu cụm với nhóm năng lực đã thiết kế cho bộ CV thử nghiệm (ARI).

Thuật toán FCM viết bằng numpy ở `src/fcm.py`."""),
    ("code", SETUP + "from sklearn.metrics import adjusted_rand_score\nfrom src.fcm import fcm_best, choose_c\n"),
    ("md", "## 1. Dữ liệu: mức điểm AI chấm từng tiêu chí\n`logs/batch/mo_phong_<VỊ TRÍ>.csv` do `scripts/score_folder.py` tạo khi chấm cả thư mục CV qua API."),
    ("code", r'''GROUPS = json.loads((ROOT / "data" / "fcm_groups.json").read_text(encoding="utf-8"))
JOBS = {"DA": "Data Analyst", "BA": "Business Analyst"}
data = {}
for job in JOBS:
    df = pd.read_csv(ROOT / "logs" / "batch" / f"mo_phong_{job}.csv", encoding="utf-8-sig")
    crits = [c for cs in GROUPS[job].values() for c in cs]
    data[job] = df.dropna(subset=crits)
    print(f"{JOBS[job]}: {len(data[job])} hồ sơ, {len(crits)} tiêu chí {crits}")
data["DA"][["cv_id", "total", "decision"] + [c for cs in GROUPS["DA"].values() for c in cs]].head(8)
'''),
    ("md", "## 2. Đặc trưng: 3 nhóm năng lực\nMỗi nhóm = trung bình mức các tiêu chí trong nhóm, chia 3 để về thang [0, 1]."),
    ("code", r'''for job in JOBS:
    print(job, {g: cs for g, cs in GROUPS[job].items()})

def features(df, job):
    f = pd.DataFrame({g: df[cs].astype(float).mean(axis=1) / 3 for g, cs in GROUPS[job].items()})
    f.index = df["cv_id"]
    return f

X = {job: features(data[job], job) for job in JOBS}
X["DA"].describe().round(3)
'''),
    ("md", "## 3. Chọn số cụm c\nChạy FCM với c = 2…6 (mỗi c 20 lần khởi tạo, giữ lời giải có hàm mục tiêu nhỏ nhất). FPC và PE luôn nghiêng về c nhỏ, nên chọn c theo **Xie–Beni nhỏ nhất** (cụm chặt và cách xa nhau)."),
    ("code", r'''idx = {job: pd.DataFrame(choose_c(X[job].to_numpy(), range(2, 7))) for job in JOBS}
best_c = {job: int(idx[job].loc[idx[job]["xb"].idxmin(), "c"]) for job in JOBS}
for job in JOBS:
    print(f"\n{JOBS[job]}: chọn c = {best_c[job]}")
    print(idx[job].to_string(index=False))

fig, axes = plt.subplots(1, 2, figsize=(10, 3.8))
for ax, job in zip(axes, JOBS):
    t = idx[job]
    ax.plot(t["c"], t["xb"], "-o", color=BLUE, label="Xie–Beni (nhỏ hơn tốt hơn)")
    ax.plot(t["c"], t["fpc"], "-s", color=GREY, label="FPC (lớn hơn tốt hơn)")
    ax.axvline(best_c[job], color=PINK, ls="--", lw=1)
    ax.annotate(f"chọn c = {best_c[job]}", (best_c[job], t["xb"].min()), xytext=(8, 18),
                textcoords="offset points", color=PINK, fontsize=12)
    ax.set_title(JOBS[job], fontsize=13); ax.set_xlabel("Số cụm c"); ax.set_xticks(t["c"])
    ax.yaxis.set_major_formatter(COMMA)
axes[0].set_ylabel("Giá trị chỉ số"); axes[0].legend(frameon=False, fontsize=11, loc="upper right")
fig.tight_layout(); fig.savefig(FIGS / "h4_fcm_chi_so.png"); plt.show()
'''),
    ("md", "## 4. Tâm cụm và tên cụm\nTên đặt theo quy tắc: thấp cả ba nhóm (< 0,45) → *Mới bắt đầu*; cao cả ba (≥ 0,55) → *Toàn diện*; còn lại → *Thiên* + nhóm cao nhất."),
    ("code", r'''SHORT = {"Kỹ thuật dữ liệu": "kỹ thuật", "Tích hợp và hệ thống": "tích hợp", "Nghiệp vụ và trình bày": "nghiệp vụ",
         "Phân tích và mô hình hóa": "phân tích", "Dữ liệu và cải tiến": "dữ liệu", "Khách hàng và nền tảng": "khách hàng"}

def name(center, groups):
    v = pd.Series(center, index=groups)
    if (v < 0.45).all(): return "Mới bắt đầu"
    if (v >= 0.55).all(): return "Toàn diện"
    return "Thiên " + SHORT[v.idxmax()]

res, centers = {}, {}
for job in JOBS:
    r = fcm_best(X[job].to_numpy(), best_c[job])
    res[job] = r
    groups = list(X[job].columns)
    c = pd.DataFrame(r.centers.round(3), columns=groups)
    c.insert(0, "cụm", [f"C{i + 1}" for i in range(len(c))])
    c["tên"] = [name(v, groups) for v in r.centers]
    c["số hồ sơ"] = [int((r.labels == i).sum()) for i in range(len(c))]
    centers[job] = c
    print(f"\n{JOBS[job]}  (FPC {r.fpc():.3f}, PE {r.pe():.3f}, XB {r.xie_beni(X[job].to_numpy()):.3f})")
    print(c.to_string(index=False))

fig, axes = plt.subplots(1, 2, figsize=(11, 4.4))
for ax, job in zip(axes, JOBS):
    c = centers[job]; groups = list(X[job].columns); m = c[groups].to_numpy(dtype=float)
    ax.imshow(m, cmap="Blues", vmin=0, vmax=1, aspect="auto")
    for i in range(m.shape[0]):
        for j in range(m.shape[1]):
            ax.text(j, i, f"{m[i, j]:.2f}".replace(".", ","), ha="center", va="center", fontsize=12,
                    color="white" if m[i, j] > 0.6 else "#1F2A3D")
    ax.set_xticks(range(len(groups)), [SHORT[g].capitalize() for g in groups])
    ax.set_yticks(range(len(c)), [f"{a} {b} ({n})" for a, b, n in zip(c["cụm"], c["tên"], c["số hồ sơ"])])
    ax.set_title(JOBS[job], fontsize=13)
    for s in ax.spines.values(): s.set_visible(False)
fig.tight_layout(); fig.savefig(FIGS / "h4_fcm_tam_cum.png"); plt.show()
'''),
    ("md", "## 5. Độ thuộc và hồ sơ \"lai\"\nFCM cho mỗi hồ sơ một độ thuộc vào từng cụm (tổng bằng 1). Độ thuộc cao nhất dưới 0,6 → hồ sơ nằm giữa các cụm (\"lai\")."),
    ("code", r'''mem = {}
for job in JOBS:
    r = res[job]
    u = pd.DataFrame(r.u.T.round(3), index=X[job].index, columns=[f"u_C{i + 1}" for i in range(r.u.shape[0])])
    u["cụm chính"] = [f"C{i + 1}" for i in r.labels]
    u["độ thuộc cao nhất"] = r.u.max(axis=0).round(3)
    u["lai"] = u["độ thuộc cao nhất"] < 0.6
    mem[job] = u
    print(f"{JOBS[job]}: {int(u['lai'].sum())}/{len(u)} hồ sơ lai")

fig, axes = plt.subplots(1, 2, figsize=(10, 3.6), sharey=True)
bins = np.arange(0.2, 1.05, 0.05)
for ax, job in zip(axes, JOBS):
    v = mem[job]["độ thuộc cao nhất"]
    ax.hist(v[v >= 0.6], bins=bins, color=BLUE, label=f"rõ cụm ({(v >= 0.6).sum()})")
    ax.hist(v[v < 0.6], bins=bins, color=PINK, label=f"hồ sơ lai ({(v < 0.6).sum()})")
    ax.axvline(0.6, color="#1F2A3D", ls="--", lw=1)
    ax.set_title(JOBS[job], fontsize=13); ax.set_xlabel("Độ thuộc cao nhất của hồ sơ")
    ax.xaxis.set_major_formatter(COMMA); ax.legend(frameon=False, fontsize=11, loc="upper left")
axes[0].set_ylabel("Số hồ sơ")
fig.tight_layout(); fig.savefig(FIGS / "h4_fcm_do_thuoc.png"); plt.show()

print("Ví dụ 5 hồ sơ lai của Data Analyst:")
mem["DA"][mem["DA"]["lai"]].head()
'''),
    ("md", "## 6. Đối chiếu với nhóm năng lực đã thiết kế\nMỗi CV thử nghiệm được xây dựng theo một nhóm năng lực định sẵn (cột `nguyen_mau` trong `_dap_an.csv`). Bảng chéo và chỉ số ARI (Adjusted Rand Index, 0 = ngẫu nhiên, 1 = trùng khớp) cho biết các cụm FCM tìm được nhất quán với cách thiết kế tới đâu."),
    ("code", r'''for job in JOBS:
    ref = pd.read_csv(ROOT / "CV" / job / "_dap_an.csv", encoding="utf-8-sig").set_index("file")["nguyen_mau"]
    ref = ref.str.replace(r"^lai_.*", "lai", regex=True)
    files = data[job].set_index("cv_id")["file"]
    truth = files.reindex(mem[job].index).map(ref).rename("nhóm năng lực thiết kế")
    ari = adjusted_rand_score(truth, mem[job]["cụm chính"])
    print(f"\n{JOBS[job]}: ARI = {ari:.3f}")
    print(pd.crosstab(mem[job]["cụm chính"], truth).to_string())
'''),
]

CH4 = [
    ("md", """# Biểu đồ Chương 4 vẽ lại từ dữ liệu gốc

Mọi số liệu đọc từ file đã lưu, không gõ tay:
- **SHAP** của một hồ sơ: `logs/runs/<mã hồ sơ>__DA.json` (kết quả chấm thật).
- **So sánh model chấm**: `logs/exp/models_20261107_1746.json` (thí nghiệm 07/11/2026, chấm lặp 2 lần).
- **So sánh embedding**: `logs/exp/embeddings_20261107_1748.json`.
- **Thời gian chấm tuần tự và song song**: bước Assessor của toàn bộ lượt chấm trong `logs/runs/`."""),
    ("code", SETUP),
    ("md", "## 1. SHAP: tiêu chí nào kéo điểm một hồ sơ lên hay xuống\nĐóng góp của tiêu chí i: φ_i = trọng số_i / 3 × (mức_i − mức tham chiếu_i). Tổng các φ_i đúng bằng điểm hồ sơ − điểm tham chiếu."),
    ("code", r'''run = json.loads((ROOT / "logs" / "runs" / "cv_03e946669550__DA.json").read_text(encoding="utf-8"))
exp = run["result"]["explanation"]
cs = sorted(exp["contributions"], key=lambda c: c["criterion_id"])
base, total = exp["base_value"], exp["total"]
print(f"Tham chiếu {base:.2f} ({exp['reference']}) | điểm {total:.2f} | tổng SHAP {sum(c['shap'] for c in cs):+.2f}")
print(pd.DataFrame([{"tiêu chí": c["criterion_id"], "mức": c["score"], "trọng số": c["weight"], "SHAP": c["shap"]}
                    for c in cs]).to_string(index=False))

fig, ax = plt.subplots(figsize=(9, 4.6))
cur, labels = base, ["Tham chiếu"]
ax.bar(0, base, color=GREY); ax.text(0, base + 1, f"{base:.0f}", ha="center")
for i, c in enumerate(cs, start=1):
    v = c["shap"]
    ax.bar(i, v, bottom=cur, color=GREEN if v >= 0 else PINK)
    ax.text(i, max(cur, cur + v) + 1, f"{v:+.1f}".replace(".", ","), ha="center", fontsize=12)
    cur += v
    labels.append(f'{c["criterion_id"]}\n({c["score"]}/3)')
n = len(cs) + 1
ax.bar(n, total, color=BLUE); ax.text(n, total + 1, f"{total:.2f}".replace(".", ","), ha="center")
labels.append("Điểm\ntổng")
ax.axhline(70, ls="--", color="#555", lw=1)
ax.text(n + 0.45, 70.8, "ngưỡng đạt 70", ha="right", fontsize=11, style="italic")
ax.set_xticks(range(n + 1), labels, fontsize=11); ax.set_ylabel("Điểm (thang 100)"); ax.set_ylim(0, 80)
fig.tight_layout(); fig.savefig(FIGS / "h4_1_shap.png"); plt.show()
'''),
    ("md", "## 2. So sánh cấu hình model chấm\nTỉ lệ (%) trên các cặp CV × tiêu chí của thí nghiệm, đọc từ phần `summary` của file kết quả."),
    ("code", r'''m = json.loads((ROOT / "logs" / "exp" / "models_20261107_1746.json").read_text(encoding="utf-8"))
s = pd.DataFrame(m["summary"]).T
cols = {"exact": "Khớp đúng mức", "within_1": "Khớp ±1 mức", "decision": "Khớp kết quả", "stability": "Ổn định 2 lần chạy"}
tab = (s[list(cols)].astype(float) * 100).round(1).rename(columns=cols)
tab.index = [f"{k}: {s.loc[k, 'model']}" + (f" ×{s.loc[k, 'samples']}" if int(s.loc[k, "samples"]) > 1 else "")
             for k in tab.index]
print(tab.to_string()); print("\nChi phí mỗi CV (USD):", s["cost_per_cv_usd"].to_dict())

fig, ax = plt.subplots(figsize=(9, 4.2))
w = 0.2
for j, (col, color) in enumerate(zip(tab.columns, [GREY, BLUE, GREEN, PURPLE])):
    xs = [i + (j - 1.5) * w for i in range(len(tab))]
    ax.bar(xs, tab[col], w, label=col, color=color)
    for x, v in zip(xs, tab[col]):
        ax.text(x, v + 1, f"{v:g}".replace(".", ","), ha="center", fontsize=10)
ax.set_xticks(range(len(tab)), tab.index); ax.set_ylabel("%"); ax.set_ylim(0, 112)
ax.legend(ncol=4, loc="upper center", bbox_to_anchor=(0.5, 1.13), frameon=False, fontsize=11)
fig.tight_layout(); fig.savefig(FIGS / "h4_2_models.png"); plt.show()
'''),
    ("md", "## 3. So sánh mô hình embedding cho truy xuất bằng chứng\nRecall@1 và MRR của truy xuất chỉ dùng vector (dense) và truy xuất lai BM25 + vector (RRF); đường đứt là BM25 đơn thuần."),
    ("code", r'''e = json.loads((ROOT / "logs" / "exp" / "embeddings_20261107_1748.json").read_text(encoding="utf-8"))
rk = e["ranking"]
models = e["models"]
short = {"text-embedding-3-small": "3-small", "text-embedding-3-large": "3-large", "local:BAAI/bge-m3": "BGE-M3",
         "local:AITeamVN/Vietnamese_Embedding": "Vietnamese\nEmbedding"}
bm25 = rk[f"{models[0]}|bm25"]
rows = [{"model": short[mo].replace("\n", " "), **{f"{k} {mode}": rk[f"{mo}|{mode}"][k] for mode in ("dense", "hybrid")
         for k in ("R@1", "MRR")}} for mo in models]
print(pd.DataFrame(rows).to_string(index=False)); print("BM25:", {k: bm25[k] for k in ("R@1", "MRR")})

fig, axs = plt.subplots(1, 2, figsize=(10, 4), sharey=True)
for ax, key, title in zip(axs, ("R@1", "MRR"), ("Recall@1", "MRR")):
    xs = range(len(models))
    dv = [rk[f"{mo}|dense"][key] for mo in models]; hv = [rk[f"{mo}|hybrid"][key] for mo in models]
    ax.bar([x - .2 for x in xs], dv, .4, color=GREY, label="Chỉ vector (dense)")
    ax.bar([x + .2 for x in xs], hv, .4, color=BLUE, label="Lai BM25 + vector (RRF)")
    for x, a, b in zip(xs, dv, hv):
        ax.text(x - .2, a + .01, f"{a:.2f}".replace(".", ","), ha="center", fontsize=10)
        ax.text(x + .2, b + .01, f"{b:.2f}".replace(".", ","), ha="center", fontsize=10)
    ax.axhline(bm25[key], color=PINK, ls="--", lw=1)
    ax.text(len(models) - .4, bm25[key] - .045, "chỉ BM25", color=PINK, ha="right", fontsize=11, style="italic")
    ax.set_xticks(list(xs), [short[mo] for mo in models], fontsize=11); ax.set_title(title); ax.set_ylim(0.5, 1.08)
    ax.yaxis.set_major_formatter(COMMA)
h, l = axs[0].get_legend_handles_labels()
fig.legend(h, l, loc="lower center", ncol=2, frameon=False, fontsize=11)
fig.tight_layout(rect=(0, 0.07, 1, 1)); fig.savefig(FIGS / "h4_3_embeddings.png"); plt.show()
'''),
    ("md", "## 4. Thời gian bước Assessor: chấm tuần tự và song song\nMỗi lượt chấm ghi lại thời gian thực (song song) và tổng thời gian nếu chấm lần lượt từng tiêu chí (`sequential_seconds`)."),
    ("code", r'''rows = []
for f in sorted((ROOT / "logs" / "runs").glob("*.json")):
    d = json.loads(f.read_text(encoding="utf-8"))
    for s in d.get("steps", []):
        if s.get("node") == "assess" and s.get("sequential_seconds"):
            rows.append({"job": d["job_id"], "song song": s["seconds"], "tuần tự": s["sequential_seconds"],
                         "số lượt gọi": s.get("llm_calls")})
lat = pd.DataFrame(rows)
summ = lat.groupby("job")[["tuần tự", "song song"]].agg(["mean", "median"]).round(2)
summ["số lượt chấm"] = lat.groupby("job").size()
print(summ.to_string())

order = [j for j in ("DA", "BA") if j in set(lat["job"])]
label = {"DA": "Data Analyst\n(9 tiêu chí)", "BA": "Business Analyst\n(8 tiêu chí)"}
seq = [lat[lat.job == j]["tuần tự"].mean() for j in order]; par = [lat[lat.job == j]["song song"].mean() for j in order]
fig, ax = plt.subplots(figsize=(8, 4.2))
ys = range(len(order))
ax.barh([y + .18 for y in ys], seq, .34, color=GREY, label="Chấm tuần tự")
ax.barh([y - .18 for y in ys], par, .34, color=BLUE, label="Chấm song song (8 luồng)")
for y, s_, p_, j in zip(ys, seq, par, order):
    ax.text(s_ + .5, y + .18, f"{s_:.1f} s".replace(".", ","), va="center")
    ax.text(p_ + .5, y - .18, f"{p_:.1f} s  (nhanh {s_ / p_:.1f} lần)".replace(".", ","), va="center")
ax.set_yticks(list(ys), [f"{label[j]}\nn = {(lat.job == j).sum()}" for j in order]); ax.invert_yaxis()
ax.set_xlabel("Thời gian trung bình bước Assessor (giây)"); ax.set_xlim(0, max(seq) * 1.35)
ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.22), ncol=2)
fig.tight_layout(); fig.savefig(FIGS / "h4_4_latency.png"); plt.show()
'''),
]


def notebook(cells):
    def src(t):
        lines = t.strip("\n").split("\n")
        return [ln + "\n" for ln in lines[:-1]] + [lines[-1]]
    return {"cells": [({"cell_type": "markdown", "metadata": {}, "source": src(t)} if k == "md" else
                       {"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": src(t)})
                      for k, t in cells],
            "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                         "language_info": {"name": "python"}},
            "nbformat": 4, "nbformat_minor": 5}


if __name__ == "__main__":
    for name, cells in (("01_fcm_nhom_nang_luc", FCM), ("02_bieu_do_chuong4", CH4)):
        (HERE / f"{name}.ipynb").write_text(json.dumps(notebook(cells), ensure_ascii=False, indent=1),
                                            encoding="utf-8")
        print("tạo", name)
