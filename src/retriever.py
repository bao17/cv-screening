"""Retriever: tìm bằng chứng trong một CV cho từng tiêu chí của rubric.

Cách làm (mục 2.4 / 3.3 của báo cáo):
1. Truy vấn = câu hỏi của tiêu chí + từ khóa chính (keywords) + từ đồng nghĩa (synonyms) trong rubric.
2. Hai nhánh tìm kiếm trên các đoạn cắt THEO DÒNG của đúng CV đó:
   - dense: cosine giữa embedding câu hỏi và embedding đoạn (bắt từ đồng nghĩa, diễn đạt khác).
   - BM25: khớp từ khóa chính xác (bắt tên công cụ như "Power BI"). IDF tính trên toàn bộ kho để ổn định.
3. Gộp hai bảng xếp hạng bằng Reciprocal Rank Fusion (RRF), không phụ thuộc thang điểm của từng nhánh.
4. Cổng lọc: đoạn chỉ được giữ nếu cosine >= MIN_SIM hoặc chứa nguyên văn một từ đồng nghĩa.
   Không đoạn nào qua cổng -> "không có bằng chứng", bước sau KHÔNG gọi LLM.
5. Small-to-big: tìm theo dòng nhưng trả về toàn văn mục cha (cả công việc/dự án) cho Assessor,
   kèm dòng nào được tìm thấy, để Assessor có ngữ cảnh mà vẫn biết câu bằng chứng chính.

Tiêu chí có source="education" (BA7) không truy xuất: trả về các mục học vấn đã trích.

Chi phí API: chỉ embedding câu hỏi của tiêu chí, và được cache vào cache/query_vectors.json,
nên mỗi câu hỏi chỉ trả tiền một lần cho mọi CV.

BM25 thuần (không API):   .venv\\Scripts\\python -m src.retriever cv_001_da_strong DA --no-dense
Đầy đủ (API nếu chưa cache): .venv\\Scripts\\python -m src.retriever cv_001_da_strong DA --yes
"""
import argparse
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from rank_bm25 import BM25Okapi

from src import config
from src.indexer import GRANULARITY, build_chunks, build_parents, embed_texts, get_collection, is_local, load_parsed
from src.rubric import Criterion, load_rubric, job_ids

# MIN_SIM chỉ để giới hạn số đoạn đưa cho Assessor, KHÔNG dùng để kết luận "có bằng chứng".
# Thử trên 3 CV mẫu (18/10/2026): đoạn đúng và đoạn không liên quan có cosine chồng lên nhau
# (đúng 0,517 vs sai 0,530), nên không ngưỡng nào tách được. Hiệu chỉnh lại trên tập có nhãn ở Giai đoạn 5.
MIN_SIM = 0.45
# Số dòng bằng chứng giữ lại và số mục cha đưa cho Assessor (RAG_TOP_K, RAG_MAX_CONTEXTS trong .env).
# Tăng từ 3/3 lên 5/4 ngày 07/11/2026: ưu tiên không bỏ sót bằng chứng, vì Retriever bỏ sót thì không tác tử
# nào phát hiện; thêm vài trăm token cho Assessor là chấp nhận được.
TOP_K = config.RAG_TOP_K
MAX_CONTEXTS = config.RAG_MAX_CONTEXTS
RRF_K = 60          # hằng số chuẩn của RRF
CACHE_PATH = config.ROOT / "cache" / "query_vectors.json"

STOPWORDS = set("""ứng viên đã đang có không chưa hoặc và với cho của các những được trong để như thế nào gì
việc là thì mà khi tại về từ một này đó nào ra vào""".split())


# ---------------------------------------------------------------------------
# Truy vấn
# ---------------------------------------------------------------------------
def dense_query(c: Criterion) -> str:
    return f"{c.query} Liên quan: {', '.join(c.terms)}" if c.terms else c.query


def dense_queries(c: Criterion) -> list[str]:
    """Các câu hỏi được nhúng cho một tiêu chí: tiếng Việt, và tiếng Anh nếu rubric có query_en.
    Mỗi đoạn CV lấy cosine CAO NHẤT với các câu hỏi, nên CV tiếng Anh không bị thiệt khi rubric viết tiếng Việt
    (CV toàn tiếng Anh chiếm khoảng một nửa thư mục CV thật, 09/11/2026)."""
    qs = [dense_query(c)]
    if c.query_en:
        qs.append(f"{c.query_en} Related: {', '.join(c.terms)}" if c.terms else c.query_en)
    return qs


def tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"\w+", text.lower()) if t not in STOPWORDS]


def synonym_hits(c: Criterion, text: str) -> list[str]:
    """Từ khóa chính hoặc từ đồng nghĩa xuất hiện nguyên cụm trong đoạn (không phân biệt hoa thường)."""
    low = text.lower()
    return [s for s in c.terms if re.search(rf"(?<!\w){re.escape(s.lower())}(?!\w)", low)]


def split_header(chunk_text: str, kind: str) -> tuple[str, str]:
    """Tách tiêu đề (dòng đầu của đoạn kinh nghiệm/dự án) khỏi nội dung dòng."""
    if kind in ("experience", "project") and "\n" in chunk_text:
        header, body = chunk_text.split("\n", 1)
        return header, body
    return "", chunk_text


# ---------------------------------------------------------------------------
# Cache vector câu hỏi
# ---------------------------------------------------------------------------
class MissingQueryVectors(Exception):
    def __init__(self, texts):
        super().__init__(f"{len(texts)} câu hỏi chưa có vector trong cache (cần gọi API)")
        self.texts = texts


def query_vectors(texts: list[str], allow_api: bool, model: str | None = None) -> tuple[dict[str, list[float]], int]:
    """Lấy vector câu hỏi từ cache; thiếu thì embedding (TỐN API nếu là model OpenAI) khi allow_api,
    ngược lại báo lỗi. Cache tách theo tên model."""
    model = model or config.EMBEDDING_MODEL
    cache = json.loads(CACHE_PATH.read_text(encoding="utf-8")) if CACHE_PATH.exists() else {}
    key = lambda t: f"{model}::{t}"
    missing = [t for t in dict.fromkeys(texts) if key(t) not in cache]
    used = 0
    if missing:
        if not allow_api and not is_local(model):  # model chạy trên máy thì không tốn gì, cứ tính
            raise MissingQueryVectors(missing)
        vecs, used = embed_texts(missing, model)
        cache.update({key(t): v for t, v in zip(missing, vecs)})
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(cache), encoding="utf-8")
    return {t: cache[key(t)] for t in texts}, used


# ---------------------------------------------------------------------------
# Truy xuất
# ---------------------------------------------------------------------------
def fuse(dense: dict[str, float], bm25: dict[str, float]) -> dict[str, float]:
    """Reciprocal Rank Fusion: xếp hạng từng nhánh rồi cộng 1/(RRF_K + hạng); BM25 = 0 thì không tính."""
    rrf: dict[str, float] = {}
    for scores in (dense, {k: v for k, v in bm25.items() if v > 0}):
        for rank, cid in enumerate(sorted(scores, key=scores.get, reverse=True), start=1):
            rrf[cid] = rrf.get(cid, 0) + 1 / (RRF_K + rank)
    return rrf


@dataclass
class Hit:
    chunk_id: str
    parent: str
    text: str
    dense_sim: float | None
    bm25: float
    rrf: float
    synonyms: list[str]          # từ khớp trong NỘI DUNG dòng (dùng cho cổng lọc)
    title_synonyms: list[str]    # từ chỉ khớp ở tiêu đề công việc/dự án (ghi lại, không đủ để qua cổng)
    passed: bool


@dataclass
class Evidence:
    cv_id: str
    criterion_id: str
    query: str
    hits: list[Hit] = field(default_factory=list)       # các dòng đã qua cổng, theo thứ hạng
    contexts: list[dict] = field(default_factory=list)  # [{"parent", "text", "matched_lines"}] cho Assessor
    no_evidence: bool = False
    rejected: list[Hit] = field(default_factory=list)   # không được chọn: không qua cổng hoặc ngoài top-k


class CVRetriever:
    """Truy xuất cho một CV. Dựng lại các đoạn từ kết quả parser và đối chiếu với kho ChromaDB.

    parsed_dir / chroma_path: None = thư mục mặc định (logs/parsed, chroma_db). Graph truyền đúng chỗ
    mà Parser và Indexer vừa ghi, để khi chạy với thư mục riêng (bộ CV thử nghiệm, test) không đọc nhầm dữ liệu."""

    def __init__(self, cv_id: str, use_dense: bool = True, granularity: str = GRANULARITY,
                 parsed_dir: Path | None = None, chroma_path: Path | None = None,
                 embedding_model: str | None = None):
        self.cv_id = cv_id
        _, profile = load_parsed(Path(parsed_dir or config.LOGS_DIR / "parsed") / f"{cv_id}.json")
        self.profile = profile
        self.chunks = build_chunks(cv_id, profile, granularity)
        self.parents = build_parents(cv_id, profile)
        self.use_dense = use_dense
        self.collection = get_collection(model=embedding_model, granularity=granularity, path=chroma_path)

        # Kiểm tra kho không lỗi thời so với kết quả parser hiện tại
        stored = self.collection.get(where={"cv_id": cv_id}, include=["documents"])
        stored = dict(zip(stored["ids"], stored["documents"]))
        built = {c.id: c.text for c in self.chunks}
        self.index_stale = stored != built
        if self.index_stale:
            msg = f"Kho vector của {cv_id} không khớp kết quả parser hiện tại: cần index lại"
            if use_dense:
                raise RuntimeError(msg)
            print(f"[cảnh báo] {msg} (BM25 vẫn chạy nhưng IDF có thể lệch)")

        # BM25 trên toàn kho (IDF ổn định hơn), chỉ chấm các đoạn của CV này
        everything = self.collection.get(include=["documents"])
        self._bm25_ids = everything["ids"]
        self._bm25 = BM25Okapi([tokenize(d) for d in everything["documents"]] or [[""]])

    def _bm25_scores(self, c: Criterion) -> dict[str, float]:
        q = tokenize(" ".join([c.query or "", c.query_en or ""] + c.terms))
        scores = self._bm25.get_scores(q)
        mine = {c_.id for c_ in self.chunks}
        return {i: float(s) for i, s in zip(self._bm25_ids, scores) if i in mine}

    def _dense_scores(self, vec) -> dict[str, float]:
        """vec: một vector, hoặc danh sách vector (câu hỏi tiếng Việt + tiếng Anh) -> mỗi đoạn lấy cosine cao nhất."""
        vecs = vec if vec and isinstance(vec[0], (list, tuple)) else [vec]
        res = self.collection.query(query_embeddings=list(vecs), n_results=len(self.chunks), where={"cv_id": self.cv_id})
        best: dict[str, float] = {}
        for ids, dists in zip(res["ids"], res["distances"]):
            for i, d in zip(ids, dists):
                best[i] = max(best.get(i, -1.0), 1 - d)
        return best

    def ranking(self, c: Criterion, query_vec: list[float] | None, mode: str = "hybrid") -> list[str]:
        """Thứ tự các đoạn của CV theo một nhánh (dense | bm25 | hybrid), CHƯA qua cổng lọc.
        Dùng cho thí nghiệm so sánh embedding (Recall@k, MRR)."""
        dense = self._dense_scores(query_vec) if mode in ("dense", "hybrid") and query_vec is not None else {}
        bm25 = self._bm25_scores(c) if mode in ("bm25", "hybrid") else {}
        scores = {"dense": dense, "bm25": {k: v for k, v in bm25.items() if v > 0}}.get(mode) or fuse(dense, bm25)
        return sorted(scores, key=scores.get, reverse=True)

    def retrieve(self, c: Criterion, query_vec: list[float] | None = None,
                 top_k: int = TOP_K, min_sim: float = MIN_SIM) -> Evidence:
        ev = Evidence(self.cv_id, c.id, dense_query(c))

        if c.source == "education":
            # Học vấn + chứng chỉ (quy tắc BA7 dùng chứng chỉ cho mức 1)
            ev.contexts = [{"parent": p, "text": t, "matched_lines": []}
                           for p, t in self.parents.items() if ":education#" in p or ":certification#" in p]
            ev.no_evidence = not ev.contexts
            return ev

        bm25 = self._bm25_scores(c)
        dense = self._dense_scores(query_vec) if (self.use_dense and query_vec is not None) else {}
        rrf = fuse(dense, bm25)

        by_id = {ch.id: ch for ch in self.chunks}
        for cid in sorted(rrf, key=rrf.get, reverse=True):
            ch = by_id[cid]
            header, body = split_header(ch.text, ch.kind)
            syn = synonym_hits(c, body)
            title_syn = [s for s in synonym_hits(c, header) if s not in syn]
            sim = dense.get(cid)
            passed = bool(syn) or (sim is not None and sim >= min_sim)
            hit = Hit(cid, ch.parent, ch.text, None if sim is None else round(sim, 4),
                      round(bm25.get(cid, 0.0), 3), round(rrf[cid], 5), syn, title_syn, passed)
            (ev.hits if passed and len(ev.hits) < top_k else ev.rejected).append(hit)

        ev.no_evidence = not ev.hits
        # Small-to-big: gom các dòng tìm được theo mục cha, giữ thứ tự xuất hiện của dòng tốt nhất
        for h in ev.hits:
            ctx = next((x for x in ev.contexts if x["parent"] == h.parent), None)
            line = h.text.split("\n", 1)[-1]
            if ctx:
                ctx["matched_lines"].append(line)
            elif len(ev.contexts) < MAX_CONTEXTS:
                ev.contexts.append({"parent": h.parent, "text": self.parents[h.parent], "matched_lines": [line]})
        return ev


def retrieve_all(cv_id: str, job_id: str, use_dense: bool = True, allow_api: bool = False,
                 parsed_dir: Path | None = None, chroma_path: Path | None = None,
                 embedding_model: str | None = None) -> tuple[list[Evidence], int]:
    """Truy xuất mọi tiêu chí của một vị trí cho một CV. Trả về (danh sách bằng chứng, token đã dùng)."""
    rubric = load_rubric(job_id)
    r = CVRetriever(cv_id, use_dense=use_dense, parsed_dir=parsed_dir, chroma_path=chroma_path,
                    embedding_model=embedding_model)
    used, vecs = 0, {}
    if use_dense:
        texts = [q for c in rubric.criteria if c.source == "retrieval" for q in dense_queries(c)]
        vecs, used = query_vectors(texts, allow_api, embedding_model)
    return [r.retrieve(c, [vecs[q] for q in dense_queries(c)] if vecs and c.source == "retrieval" else None)
            for c in rubric.criteria], used


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Tìm bằng chứng trong CV theo rubric")
    ap.add_argument("cv_id")
    ap.add_argument("job_id", choices=job_ids())
    ap.add_argument("--criterion", help="Chỉ chạy một tiêu chí, ví dụ DA3")
    ap.add_argument("--no-dense", action="store_true", help="Chỉ dùng BM25 (không API)")
    ap.add_argument("--yes", action="store_true", help="Cho phép gọi API để embedding câu hỏi chưa có trong cache")
    ap.add_argument("--json", action="store_true", help="In kết quả dạng JSON")
    args = ap.parse_args()

    try:
        evs, used = retrieve_all(args.cv_id, args.job_id, use_dense=not args.no_dense, allow_api=args.yes)
    except MissingQueryVectors as e:
        print(f"Chưa gọi API: {e}. Thêm --yes để embedding (hoặc --no-dense để chỉ dùng BM25).")
        return
    if args.criterion:
        evs = [e for e in evs if e.criterion_id == args.criterion]
    if args.json:
        print(json.dumps([asdict(e) for e in evs], ensure_ascii=False, indent=2))
        return
    for ev in evs:
        print(f"\n### {ev.criterion_id} {'— KHÔNG CÓ BẰNG CHỨNG' if ev.no_evidence else ''}")
        for h in ev.hits:
            sim = "  -  " if h.dense_sim is None else f"{h.dense_sim:.3f}"
            print(f"  cos {sim} | bm25 {h.bm25:5.2f} | {h.chunk_id.split(':', 1)[1]:14} | "
                  f"{h.text.split(chr(10), 1)[-1][:80]}{'  [từ: ' + ', '.join(h.synonyms) + ']' if h.synonyms else ''}")
        for ctx in ev.contexts if not ev.hits else []:
            print("  ", ctx["text"])
    if used:
        print(f"\n({used} token embedding câu hỏi, đã lưu cache)")


if __name__ == "__main__":
    main()
