"""Fuzzy C-Means (FCM) cho hồ sơ ứng viên theo nhóm năng lực (KHÔNG gọi API).

Mỗi ứng viên là một điểm x_k trong không gian nhóm năng lực (mỗi chiều = mức trung bình các tiêu chí của nhóm,
chuẩn hóa về [0, 1]). FCM tìm c tâm cụm v_i và ma trận độ thuộc U (u_ik ∈ [0, 1], Σ_i u_ik = 1) cực tiểu
    J_m = Σ_i Σ_k u_ik^m ‖x_k − v_i‖²            (m > 1: hệ số mờ, mặc định 2)
bằng cách lặp hai bước đến khi U ổn định:
    v_i  = Σ_k u_ik^m x_k / Σ_k u_ik^m
    u_ik = 1 / Σ_j (‖x_k − v_i‖ / ‖x_k − v_j‖)^(2/(m−1))
Khác K-means: một ứng viên có thể thuộc nhiều cụm với các mức khác nhau (ví dụ 0,55 "thiên kỹ thuật",
0,40 "toàn diện"), phù hợp với hồ sơ lai giữa các kiểu năng lực.

Chọn số cụm c bằng chỉ số hợp lệ:
- FPC (hệ số phân hoạch) = Σ u_ik² / n, càng gần 1 càng rõ ràng;
- PE (entropy phân hoạch) = −Σ u_ik log u_ik / n, càng nhỏ càng rõ ràng;
- XB (Xie–Beni) = J_2 / (n · min_{i≠j} ‖v_i − v_j‖²), càng nhỏ càng tốt (cụm chặt và cách xa nhau).
"""
from dataclasses import dataclass

import numpy as np


@dataclass
class FCMResult:
    centers: np.ndarray      # (c, d)
    u: np.ndarray            # (c, n) độ thuộc
    objective: float
    iterations: int
    m: float

    @property
    def labels(self) -> np.ndarray:
        return self.u.argmax(axis=0)

    def fpc(self) -> float:
        return float((self.u ** 2).sum() / self.u.shape[1])

    def pe(self) -> float:
        u = np.clip(self.u, 1e-12, 1)
        return float(-(u * np.log(u)).sum() / self.u.shape[1])

    def xie_beni(self, x: np.ndarray) -> float:
        d2 = ((x[None, :, :] - self.centers[:, None, :]) ** 2).sum(axis=2)
        sep = min(((self.centers[i] - self.centers[j]) ** 2).sum()
                  for i in range(len(self.centers)) for j in range(len(self.centers)) if i != j)
        return float(((self.u ** 2) * d2).sum() / (x.shape[0] * max(sep, 1e-12)))


def fcm(x: np.ndarray, c: int, m: float = 2.0, max_iter: int = 300, tol: float = 1e-6, seed: int = 0) -> FCMResult:
    """Một lần chạy FCM từ độ thuộc khởi tạo ngẫu nhiên (seed cố định để tái lập được)."""
    rng = np.random.default_rng(seed)
    n = x.shape[0]
    u = rng.random((c, n))
    u /= u.sum(axis=0, keepdims=True)
    for it in range(1, max_iter + 1):
        um = u ** m
        centers = um @ x / um.sum(axis=1, keepdims=True)
        d = np.sqrt(((x[None, :, :] - centers[:, None, :]) ** 2).sum(axis=2))
        d = np.fmax(d, 1e-10)  # điểm trùng tâm: tránh chia cho 0
        new_u = 1.0 / ((d[:, None, :] / d[None, :, :]) ** (2 / (m - 1))).sum(axis=1)
        if np.abs(new_u - u).max() < tol:
            u = new_u
            break
        u = new_u
    um = u ** m
    centers = um @ x / um.sum(axis=1, keepdims=True)
    d2 = ((x[None, :, :] - centers[:, None, :]) ** 2).sum(axis=2)
    return FCMResult(centers, u, float((um * d2).sum()), it, m)


def fcm_best(x: np.ndarray, c: int, m: float = 2.0, restarts: int = 20, seed: int = 0) -> FCMResult:
    """Chạy nhiều lần với khởi tạo khác nhau, giữ lời giải có J_m nhỏ nhất (FCM chỉ hội tụ cục bộ)."""
    runs = [fcm(x, c, m, seed=seed + r) for r in range(restarts)]
    best = min(runs, key=lambda r: r.objective)
    order = np.lexsort(best.centers.T[::-1])   # sắp tâm cụm cố định thứ tự để kết quả ổn định giữa các lần chạy
    return FCMResult(best.centers[order], best.u[order], best.objective, best.iterations, m)


def choose_c(x: np.ndarray, c_range=range(2, 7), m: float = 2.0, restarts: int = 20) -> list[dict]:
    """Chỉ số hợp lệ cho từng số cụm c."""
    out = []
    for c in c_range:
        r = fcm_best(x, c, m, restarts)
        out.append({"c": c, "fpc": round(r.fpc(), 4), "pe": round(r.pe(), 4), "xb": round(r.xie_beni(x), 4),
                    "objective": round(r.objective, 4)})
    return out
