"""FCM tự viết: tìm đúng cụm rõ ràng, điểm nằm giữa hai cụm có độ thuộc chia đều, chỉ số hợp lệ chọn đúng c."""
import numpy as np

from src.fcm import choose_c, fcm_best


def _blobs():
    rng = np.random.default_rng(1)
    centers = np.array([[0.1, 0.1, 0.9], [0.9, 0.2, 0.2], [0.5, 0.9, 0.5]])
    return np.vstack([c + rng.normal(0, 0.04, (30, 3)) for c in centers]), centers


def test_recovers_clear_clusters():
    x, true = _blobs()
    r = fcm_best(x, 3)
    for t in true:  # mỗi tâm thật có một tâm tìm được ở gần
        assert np.min(np.linalg.norm(r.centers - t, axis=1)) < 0.05
    assert np.allclose(r.u.sum(axis=0), 1) and r.fpc() > 0.85
    assert len(set(r.labels[:30])) == 1 and len(set(r.labels)) == 3


def test_point_between_two_clusters_is_shared():
    x, true = _blobs()
    mid = (true[0] + true[1]) / 2
    r = fcm_best(np.vstack([x, mid]), 3)
    top2 = np.sort(r.u[:, -1])[-2:]
    assert abs(top2[1] - top2[0]) < 0.15 and top2[1] < 0.6   # thuộc hai cụm gần như ngang nhau


def test_validity_indices_pick_three():
    x, _ = _blobs()
    idx = choose_c(x, range(2, 6), restarts=5)
    assert min(idx, key=lambda r: r["xb"])["c"] == 3
    assert max(idx, key=lambda r: r["fpc"])["c"] == 3
