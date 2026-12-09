"""Kiểm tra môi trường: thư viện, ChromaDB, file JD, API key và n8n.

Chạy: .venv\\Scripts\\python scripts\\check_env.py
"""
import importlib
import sys
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import config  # noqa: E402

OK, FAIL, SKIP = "[OK]  ", "[LỖI]", "[BỎ QUA]"
problems = 0


def report(status, msg):
    global problems
    if status == FAIL:
        problems += 1
    print(f"{status} {msg}")


# 1. Thư viện
print("== Thư viện ==")
for mod in ["langgraph", "langchain_openai", "chromadb", "rank_bm25", "pymupdf", "docx",
            "fastapi", "uvicorn", "sklearn", "scipy", "dotenv", "pandas", "openpyxl", "tiktoken"]:
    try:
        m = importlib.import_module(mod)
        report(OK, f"{mod} {getattr(m, '__version__', '')}")
    except Exception as e:
        report(FAIL, f"{mod}: {e}")

# 2. ChromaDB chạy được với phép đo cosine (dùng vector giả, không cần API)
print("\n== ChromaDB ==")
try:
    import chromadb
    # Windows còn khóa file của Chroma khi thoát, nên bỏ qua lỗi dọn thư mục tạm
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        client = chromadb.PersistentClient(path=tmp)
        col = client.create_collection("test", metadata={"hnsw:space": "cosine"})
        col.add(ids=["a", "b"], embeddings=[[1.0, 0.0], [0.0, 1.0]], documents=["SQL", "nấu ăn"])
        res = col.query(query_embeddings=[[0.9, 0.1]], n_results=1)
        assert res["documents"][0][0] == "SQL"
        report(OK, f"ChromaDB truy vấn cosine hoạt động (space={col.metadata.get('hnsw:space')})")
        del client
except Exception as e:
    report(FAIL, f"ChromaDB: {e}")

# 3. File JD
print("\n== Dữ liệu ==")
for jd in ["DA.md", "BA.md"]:
    p = config.JD_DIR / jd
    report(OK if p.exists() else FAIL, f"JD {jd}" + ("" if p.exists() else " không tìm thấy"))

# 4. OpenAI API (chỉ gọi khi đã điền key)
print("\n== OpenAI API ==")
if not config.OPENAI_API_KEY:
    report(SKIP, "Chưa điền OPENAI_API_KEY trong file .env")
else:
    try:
        from langchain_openai import ChatOpenAI, OpenAIEmbeddings
        llm = ChatOpenAI(model=config.MODEL_SMALL, temperature=0, max_tokens=5)
        reply = llm.invoke("Trả lời đúng một từ: OK").content
        report(OK, f"Chat model {config.MODEL_SMALL} trả lời: {reply!r}")
        vec = OpenAIEmbeddings(model=config.EMBEDDING_MODEL).embed_query("Data Analyst")
        report(OK, f"Embedding {config.EMBEDDING_MODEL}: vector {len(vec)} chiều")
    except Exception as e:
        report(FAIL, f"Gọi OpenAI lỗi: {e}")

# 5. n8n
print("\n== n8n ==")
try:
    with urllib.request.urlopen("http://localhost:5678/healthz", timeout=3) as r:
        report(OK, f"n8n đang chạy tại http://localhost:5678 (HTTP {r.status})")
except Exception:
    report(SKIP, "n8n chưa chạy (bật bằng: docker compose up -d)")

print("\n" + ("Môi trường sẵn sàng." if problems == 0 else f"Có {problems} lỗi cần xử lý."))
sys.exit(1 if problems else 0)
