"""Indexer: cắt hồ sơ CV (kết quả của Parser) thành đoạn theo cấu trúc, tạo embedding và lưu vào ChromaDB.

Thiết kế:
- Cắt theo cấu trúc hồ sơ, không theo số ký tự. Hệ thống dùng cách cắt THEO DÒNG (GRANULARITY = "line"):
  mỗi dòng mô tả của một công việc/dự án là một đoạn, kèm tiêu đề ngữ cảnh (chức danh, tổ chức, thời gian)
  để embedding hiểu đúng. Thử trên 3 CV mẫu, cắt theo dòng tìm trúng bằng chứng hơn cắt theo mục.
- Mỗi đoạn ghi lại mục cha (cả công việc/dự án). Retriever tìm theo dòng rồi trả toàn văn mục cha
  cho Assessor (small-to-big).
- Cách cắt theo mục ("entry": mỗi công việc/dự án một đoạn, mô tả quá dài mới chia nhỏ) vẫn giữ
  để chạy lại thí nghiệm so sánh hai cách cắt.
- Đoạn học vấn chỉ có bậc học và ngành, KHÔNG có tên trường (mục 6 của rubric).
- Một collection cho tất cả CV, lọc theo metadata cv_id khi truy vấn (mỗi CV là một kho riêng).
  Tên collection gắn với tên embedding model và cách cắt, để không bao giờ trộn vector của hai model hay hai cách cắt.

Mọi lệnh nhận thêm --granularity line|entry (mặc định line, giống hệ thống đang chạy).

Cắt đoạn (không API):      .venv\\Scripts\\python -m src.indexer chunks logs\\parsed\\*.json
Embedding + lưu (TỐN API): .venv\\Scripts\\python -m src.indexer index logs\\parsed\\*.json --yes
Thử truy vấn (TỐN API):     .venv\\Scripts\\python -m src.indexer query cv_001_da_strong "câu hỏi" --yes
"""
import argparse
import glob
import json
import re
import time
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

from src import config
from src.parser import CVProfile, is_blank

MAX_CHUNK_CHARS = 700
EMBED_BATCH = 100


# ---------------------------------------------------------------------------
# Cắt đoạn (không API)
# ---------------------------------------------------------------------------
@dataclass
class Chunk:
    id: str
    cv_id: str
    kind: str  # summary | experience | project | education | skills | certification | activity
    order: int
    text: str
    parent: str = ""  # mục chứa đoạn này, ví dụ "cv_001:experience#0" (dùng cho small-to-big)


def _period(start, end):
    if start or end:
        return f" ({start or '?'} – {end or '?'})"
    return ""


def _split_long(header: str, body: str) -> list[str]:
    """Giữ nguyên một đoạn nếu đủ ngắn; nếu dài thì gom các dòng thành nhiều phần, mỗi phần lặp lại tiêu đề."""
    if len(header) + len(body) <= MAX_CHUNK_CHARS:
        return [f"{header}\n{body}".strip()]
    parts, current = [], []
    for line in filter(None, (l.strip() for l in body.split("\n"))):
        if current and len(header) + sum(len(x) + 1 for x in current) + len(line) > MAX_CHUNK_CHARS:
            parts.append(current)
            current = []
        current.append(line)
    if current:
        parts.append(current)
    return [f"{header}\n" + "\n".join(p) for p in parts]


GRANULARITIES = ("entry", "line")
GRANULARITY = "line"  # cách cắt hệ thống đang dùng; graph và retriever dùng chung hằng số này


def _split_lines(header: str, body: str) -> list[str]:
    """Mỗi dòng mô tả thành một đoạn riêng, giữ tiêu đề để không mất ngữ cảnh."""
    lines = [l.strip() for l in body.split("\n") if l.strip()]
    return [f"{header}\n{l}" for l in lines] or [header]


def _entries(profile: CVProfile, granularity: str) -> list[tuple[str, list[str], str]]:
    """Các mục của hồ sơ theo thứ tự: (loại, các đoạn đã cắt, toàn văn của mục)."""
    split = _split_long if granularity == "entry" else _split_lines
    out = []

    if profile.summary:
        t = f"Mục tiêu: {profile.summary}"
        out.append(("summary", [t], t))

    for e in profile.experiences:
        title = " tại ".join(x for x in (e.title, e.organization) if x)
        header = f"Kinh nghiệm: {title}{_period(e.start, e.end)}"
        # Mô tả rỗng ("null") thì chỉ giữ tiêu đề, không đưa chữ "null" vào kho
        body = "" if is_blank(e.description) else e.description
        out.append(("experience", split(header, body), f"{header}\n{body}".strip()))

    for p in profile.projects:
        header = f"Dự án: {p.name or 'không tên'}" + (f" (vai trò: {p.role})" if p.role else "")
        tech = f"Công nghệ: {', '.join(p.technologies)}" if p.technologies else ""
        body = "\n".join(x for x in ("" if is_blank(p.description) else p.description, tech) if x)
        out.append(("project", split(header, body), f"{header}\n{body}".strip()))

    for ed in profile.education:
        what = " ".join(x for x in (ed.degree, ed.major) if x) or "không rõ ngành"
        status = f", {ed.status}" if ed.status else ""
        t = f"Học vấn: {what}{_period(ed.start, ed.end)}{status}"
        out.append(("education", [t], t))

    if profile.skills:
        joined = ", ".join(profile.skills)
        parts = [t.replace(":\n", ": ", 1) for t in _split_long("Kỹ năng:", joined)]
        out.append(("skills", parts, f"Kỹ năng: {joined}"))
    if profile.certifications:
        t = "Chứng chỉ: " + "; ".join(profile.certifications)
        out.append(("certification", [t], t))
    for a in profile.activities:
        t = f"Hoạt động: {a}"
        out.append(("activity", [t], t))
    return out


def build_chunks(cv_id: str, profile: CVProfile, granularity: str = GRANULARITY) -> list[Chunk]:
    """granularity="line": mỗi dòng mô tả một đoạn (mặc định, cách hệ thống đang dùng).
    granularity="entry": mỗi công việc/dự án một đoạn (giữ để chạy lại thí nghiệm so sánh cách cắt).
    Mỗi đoạn ghi lại mục cha (parent) để retriever trả toàn bộ mục cho Assessor."""
    if granularity not in GRANULARITIES:
        raise ValueError(f"granularity phải là một trong {GRANULARITIES}")
    chunk_counter: dict[str, int] = {}
    entry_counter: dict[str, int] = {}
    chunks, order = [], 0
    for kind, texts, _ in _entries(profile, granularity):
        e_idx = entry_counter.get(kind, 0)
        entry_counter[kind] = e_idx + 1
        for text in texts:
            n = chunk_counter.get(kind, 0)
            chunk_counter[kind] = n + 1
            chunks.append(Chunk(f"{cv_id}:{kind}:{n}", cv_id, kind, order, text, f"{cv_id}:{kind}#{e_idx}"))
            order += 1
    return chunks


def build_parents(cv_id: str, profile: CVProfile) -> dict[str, str]:
    """Toàn văn của từng mục, khóa là id mục cha (khớp Chunk.parent)."""
    parents, counter = {}, {}
    for kind, _, full in _entries(profile, "entry"):
        e_idx = counter.get(kind, 0)
        counter[kind] = e_idx + 1
        parents[f"{cv_id}:{kind}#{e_idx}"] = full
    return parents


def load_parsed(path: str | Path) -> tuple[str, CVProfile]:
    """Đọc file kết quả của parser (logs/parsed/<cv_id>.json)."""
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    return path.stem, CVProfile.model_validate(data["profile"])


def estimate_tokens(texts: list[str]) -> int:
    """Ước tính số token (text-embedding-3 dùng bộ mã cl100k_base). Không tải được thì ước lượng theo ký tự."""
    try:
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        return sum(len(enc.encode(t)) for t in texts)
    except Exception:
        return sum(len(t) for t in texts) // 2  # ước lượng dè dặt cho tiếng Việt


# ---------------------------------------------------------------------------
# Embedding và ChromaDB (TỐN API ở phần embedding)
# ---------------------------------------------------------------------------
def collection_name(model: str, granularity: str = GRANULARITY) -> str:
    return f"cv_{granularity}_" + re.sub(r"[^a-zA-Z0-9_-]", "_", model)


def get_collection(model: str | None = None, granularity: str = GRANULARITY, path: Path | None = None):
    import chromadb

    model = model or config.EMBEDDING_MODEL
    client = chromadb.PersistentClient(path=str(path or config.CHROMA_DIR))
    return client.get_or_create_collection(
        collection_name(model, granularity),
        metadata={"hnsw:space": "cosine", "embedding_model": model, "granularity": granularity},
        embedding_function=None,  # vector luôn do mình tạo bằng OpenAI, không để Chroma tự tạo
    )


LOCAL_PREFIX = "local:"  # model chạy trên máy, ví dụ "local:BAAI/bge-m3" (không API, dữ liệu CV không rời máy)


def is_local(model: str) -> bool:
    return model.startswith(LOCAL_PREFIX)


@lru_cache(maxsize=2)
def _local_model(name: str):
    """Nạp model embedding mã nguồn mở một lần (lần đầu tải từ Hugging Face, vài GB)."""
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(name, device="cpu")


def embed_texts(texts: list[str], model: str | None = None) -> tuple[list[list[float]], int]:
    """Tạo vector. Model OpenAI: TỐN API, trả về (vector, token đã tính tiền).
    Model "local:...": chạy trên máy bằng sentence-transformers, token tính tiền = 0."""
    model = model or config.EMBEDDING_MODEL
    if is_local(model):
        vecs = _local_model(model[len(LOCAL_PREFIX):]).encode(texts, batch_size=16, normalize_embeddings=True,
                                                               show_progress_bar=False)
        return [v.tolist() for v in vecs], 0

    from openai import OpenAI

    client = OpenAI(api_key=config.OPENAI_API_KEY)
    vectors, tokens = [], 0
    for i in range(0, len(texts), EMBED_BATCH):
        resp = client.embeddings.create(model=model, input=texts[i : i + EMBED_BATCH])
        vectors += [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]
        tokens += resp.usage.total_tokens
    return vectors, tokens


def store_chunks(collection, chunks: list[Chunk], vectors: list[list[float]]):
    """Ghi đè toàn bộ đoạn của các CV này (chạy lại không bị trùng)."""
    for cv_id in {c.cv_id for c in chunks}:
        collection.delete(where={"cv_id": cv_id})
    collection.add(
        ids=[c.id for c in chunks],
        embeddings=vectors,
        documents=[c.text for c in chunks],
        metadatas=[{"cv_id": c.cv_id, "kind": c.kind, "order": c.order, "parent": c.parent} for c in chunks],
    )


def search(collection, cv_id: str, query_vector: list[float], k: int = 3) -> list[dict]:
    """Tìm k đoạn gần nhất trong đúng một CV. similarity = 1 - khoảng cách cosine."""
    res = collection.query(query_embeddings=[query_vector], n_results=k, where={"cv_id": cv_id})
    return [
        {"id": i, "text": d, "kind": m["kind"], "similarity": round(1 - dist, 4)}
        for i, d, m, dist in zip(res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0])
    ]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _expand(patterns):
    files = []
    for p in patterns:
        files += sorted(glob.glob(p)) or [p]
    return files


def main():
    ap = argparse.ArgumentParser(description="Cắt đoạn, embedding và lưu CV vào ChromaDB")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("chunks", help="Chỉ cắt đoạn và in ra (không API)")
    c.add_argument("files", nargs="+")
    i = sub.add_parser("index", help="Embedding + lưu ChromaDB (TỐN API)")
    i.add_argument("files", nargs="+")
    i.add_argument("--yes", action="store_true", help="Xác nhận cho phép gọi API")
    q = sub.add_parser("query", help="Thử truy vấn một CV (TỐN API cho câu hỏi)")
    q.add_argument("cv_id")
    q.add_argument("text")
    q.add_argument("-k", type=int, default=3)
    q.add_argument("--yes", action="store_true")
    for p in (c, i, q):
        p.add_argument("--granularity", choices=GRANULARITIES, default=GRANULARITY,
                       help="line: mỗi dòng mô tả một đoạn (hệ thống dùng); entry: mỗi công việc/dự án một đoạn")
    args = ap.parse_args()

    if args.cmd in ("chunks", "index"):
        chunks = []
        for f in _expand(args.files):
            cv_id, profile = load_parsed(f)
            chunks += build_chunks(cv_id, profile, args.granularity)
        n_tokens = estimate_tokens([c.text for c in chunks])
        if args.cmd == "chunks":
            for ch in chunks:
                print(f"\n[{ch.id}] ({len(ch.text)} ký tự)\n{ch.text}")
        print(f"\nTổng: {len(chunks)} đoạn từ {len({c.cv_id for c in chunks})} CV, ước tính {n_tokens} token embedding")
        if args.cmd == "chunks":
            return
        if not args.yes:
            print("Chưa gọi API. Thêm --yes để embedding và lưu ChromaDB.")
            return
        t0 = time.perf_counter()
        vectors, used = embed_texts([c.text for c in chunks])
        col = get_collection(granularity=args.granularity)
        store_chunks(col, chunks, vectors)
        usage = {"model": config.EMBEDDING_MODEL, "granularity": args.granularity, "chunks": len(chunks), "tokens": used,
                 "seconds": round(time.perf_counter() - t0, 2)}
        log = config.LOGS_DIR / "index_runs.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({**usage, "cv_ids": sorted({c.cv_id for c in chunks})}, ensure_ascii=False) + "\n")
        print(f"Đã lưu {len(chunks)} đoạn vào collection '{col.name}' | {used} token | {usage['seconds']} giây"
              f" | tổng trong kho: {col.count()} đoạn")
        return

    if args.cmd == "query":
        if not args.yes:
            print("Chưa gọi API. Thêm --yes để embedding câu hỏi và truy vấn.")
            return
        col = get_collection(granularity=args.granularity)
        [vec], used = embed_texts([args.text])
        for r in search(col, args.cv_id, vec, args.k):
            print(f"\n{r['similarity']:.3f}  [{r['id']}]\n{r['text']}")
        print(f"\n({used} token cho câu hỏi)")


if __name__ == "__main__":
    main()
