"""Đọc cấu hình từ file .env ở thư mục gốc dự án."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
MODEL_SMALL = os.getenv("MODEL_SMALL", "gpt-4o-mini")
MODEL_STRONG = os.getenv("MODEL_STRONG", "gpt-4o")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "text-embedding-3-small")

CHROMA_DIR = ROOT / os.getenv("CHROMA_DIR", "chroma_db")
DATA_DIR = ROOT / "data"
JD_DIR = DATA_DIR / "jd"
RUBRIC_DIR = DATA_DIR / "rubric"
CV_DIR = DATA_DIR / "cv"
LOGS_DIR = ROOT / "logs"

COMPANY_NAME = os.getenv("COMPANY_NAME", "Yspace")

# API cho n8n: khóa bí mật (header X-API-Key) để không ai khác gọi được API tốn tiền
API_TOKEN = os.getenv("SCREENING_API_TOKEN", "")
ASSESSOR_MODEL = os.getenv("ASSESSOR_MODEL", MODEL_SMALL)
PARSER_MODEL = os.getenv("PARSER_MODEL", MODEL_SMALL)
FEEDBACK_MODE = os.getenv("FEEDBACK_MODE", "template")  # template (không API) | llm

# Model suy luận (gpt-5.x, o-series) không nhận temperature mà nhận mức suy luận: low | medium | high
REASONING_EFFORT = os.getenv("REASONING_EFFORT", "medium")
MAX_OUTPUT_TOKENS = int(os.getenv("MAX_OUTPUT_TOKENS", "4000"))  # trần token ra mỗi lần gọi LLM (xem src/llm.py)
# Chấm lặp lấy đa số: Assessor chấm mỗi tiêu chí N lần, mỗi mức lấy theo đa số; các lần lệch nhau
# thì độ tin cậy hạ xuống, và điều phối gọi Reviewer. 1 = chấm một lần.
ASSESSOR_SAMPLES = int(os.getenv("ASSESSOR_SAMPLES", "1"))
# RAG: số dòng bằng chứng giữ lại và số mục cha (cả công việc/dự án) đưa cho Assessor
RAG_TOP_K = int(os.getenv("RAG_TOP_K", "5"))
RAG_MAX_CONTEXTS = int(os.getenv("RAG_MAX_CONTEXTS", "4"))

# Điều phối đa tác tử
PARALLEL_CRITERIA = int(os.getenv("PARALLEL_CRITERIA", "8"))  # số tiêu chí Assessor chấm cùng lúc
REVIEW_MODE = os.getenv("REVIEW_MODE", "auto")  # auto: Reviewer chấm lại tiêu chí kém chắc chắn | off
REVIEWER_MODEL = os.getenv("REVIEWER_MODEL", MODEL_STRONG)  # khác model của Assessor để có ý kiến độc lập
RUBRIC_AGENT_MODEL = os.getenv("RUBRIC_AGENT_MODEL", MODEL_STRONG)
# CV dạng PDF toàn ảnh: auto = LLM thị giác chép lại chữ | off = chỉ OCR cục bộ
VISION_OCR = os.getenv("VISION_OCR", "auto")
# gemini: gói miễn phí của Google AI Studio (có giới hạn lượt; gói miễn phí có thể dùng dữ liệu để huấn luyện,
# nên chỉ hợp với CV mẫu/CV thử nghiệm) | openai: dùng OPENAI_API_KEY
VISION_PROVIDER = os.getenv("VISION_PROVIDER", "gemini")
# Thử 04/11/2026: gemini-2.5-flash đã ngừng cấp cho tài khoản mới, bí danh gemini-flash-latest báo quá tải (503),
# gemini-3.5-flash chạy được. Ghi cố định tên model để kết quả tái lập được .
VISION_MODEL = os.getenv("VISION_MODEL", "gemini-3.5-flash" if VISION_PROVIDER == "gemini" else MODEL_SMALL)
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY", "")
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"  # cổng tương thích thư viện OpenAI

API_HOST = os.getenv("API_HOST", "0.0.0.0")
API_PORT = int(os.getenv("API_PORT", "8000"))
