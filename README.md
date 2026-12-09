# Hệ thống sàng lọc CV đa tác tử (LLM + RAG + n8n + Lark)

Hệ thống nhận CV qua email, chấm theo rubric có bằng chứng trích từ CV, giải thích điểm và soạn thư phản hồi. Chuyên viên
nhân sự (HR) duyệt mọi quyết định trên Lark trước khi thư được gửi. Hai vị trí thử nghiệm: **Data Analyst (DA)** và
**Business Analyst Intern (BA)**. Vị trí mới được mở bằng cách đưa JD cho Rubric Agent soạn rubric, HR duyệt rồi dùng ngay.

## Kiến trúc

| Lớp | Thành phần |
|---|---|
| Kênh và người dùng | Hộp thư Gmail tuyển dụng; ứng viên; HR làm việc trên Lark (Base lưu hồ sơ, Bot gửi thẻ duyệt, Calendar xếp lịch phỏng vấn) |
| Tự động hóa (n8n) | Đọc email, gọi API lõi AI, gửi thư cảm ơn, chờ HR duyệt trên thẻ Lark, gửi thư mời / từ chối, ghi Lark Base, tạo lịch Lark Calendar, nhắc HR hồ sơ đang chờ |
| Lõi AI (Python, LangGraph) | Các tác tử dưới đây, kho vector ChromaDB, API FastAPI |

| Tác tử | Việc | Mô hình |
|---|---|---|
| Triage | Phân loại email: sàng lọc / báo HR / bỏ qua; che họ tên trước khi gửi LLM | Quy tắc, LLM nhỏ chỉ cho ca mập mờ |
| Parser | Đọc CV (Docling; PDF toàn ảnh thì Gemini chép lại chữ), trích hồ sơ có cấu trúc | LLM nhỏ (+ Gemini cho PDF ảnh) |
| Assessor | Chấm từng tiêu chí 0–3 theo bằng chứng truy xuất (BM25 + vector), các tiêu chí chạy song song | LLM nhỏ |
| Validator | Kiểm câu trích có thật trong CV, hạ điểm vượt bằng chứng, yêu cầu chấm lại | Không dùng LLM |
| Reviewer | Chấm lại độc lập tiêu chí kém chắc chắn hoặc đủ sức đổi kết quả | LLM mạnh, chỉ khi cần |
| Explainer | SHAP từng tiêu chí, giải thích phản thực, bằng chứng | Không dùng LLM |
| Feedback | Soạn thư nháp đậu / rớt để HR duyệt | LLM nhỏ hoặc mẫu |
| Rubric Agent | Soạn rubric nháp từ JD mới, HR duyệt rồi mới dùng | LLM mạnh |

Tên mô hình đặt trong `.env` (mặc định gpt-4o-mini và gpt-4o, embedding text-embedding-3-small). Điểm tổng = tổng
(mức / 3 × trọng số); đạt từ 70, xem lại 50–70, loại dưới 50 hoặc khi một tiêu chí bắt buộc bằng 0.

### API (FastAPI, `src/api.py`)

| Điểm cuối | Việc |
|---|---|
| `GET /health` | Kiểm tra dịch vụ |
| `POST /triage` | Phân loại một email |
| `POST /screen` | Chấm một CV cho một vị trí (chạy toàn bộ đồ thị LangGraph) |
| `POST /feedback` | Soạn lại thư phản hồi |
| `POST /ack-email` | Dựng thư cảm ơn đã nhận hồ sơ (mẫu cố định) |
| `POST /render-email` | Dựng thư HTML gửi ứng viên (kèm lịch .ics, Google Calendar, Google Maps) |
| `GET /positions` | Danh sách vị trí đang tuyển |
| `POST /positions/draft` | Rubric Agent soạn rubric nháp từ JD |
| `POST /positions/approve` | HR duyệt rubric, mở vị trí |

Mọi điểm cuối (trừ `/health`) cần khóa `X-API-Key` = `SCREENING_API_TOKEN` trong `.env`.

### Workflow n8n (`n8n/workflows/`)

| Tệp | Việc |
|---|---|
| `cv-screening.json` | Sàng lọc CV (51 nút): nhận email → phân loại → thư cảm ơn → chấm → ghi Lark Base → HR duyệt → gửi thư → lịch phỏng vấn |
| `positions.json` | Mở vị trí mới: HR nhập JD trên Lark → Rubric Agent soạn rubric → HR duyệt |
| `reminder.json` | Nhắc HR các hồ sơ chờ duyệt quá 24 giờ (9h, 14h ngày làm việc), thẻ nhắc có nút duyệt |
| `lark-setup.json` | Tạo các bảng Lark Base lần đầu |

Các tệp này là bản công khai (không có email, id credential). Bản dùng trên máy sinh bằng `scripts/build_n8n_workflow.py`
với các tham số credential và Lark của bạn, xem `docs/huong-dan-n8n.md`.

## Cấu trúc thư mục

| Thư mục | Nội dung |
|---|---|
| `src/` | Lõi AI: `graph.py` (đồ thị LangGraph), `agents/` (các tác tử), `parser.py`, `indexer.py`, `retriever.py`, `scoring.py`, `rubric.py`, `api.py`, `emails.py` (thư HTML), `lark.py` (dữ liệu và thẻ Lark), `candidate.py` (thông tin liên hệ trong CV), `fcm.py` (phân cụm mờ) |
| `scripts/` | Sinh workflow n8n, sinh CV giả lập, chấm hàng loạt, lập đáp án bạc, các thí nghiệm, phân tích FCM, sao lưu và canh chừng n8n, kiểm tra môi trường |
| `tests/` | 194 ca kiểm thử tự động, không gọi API |
| `data/` | JD, rubric, thông tin doanh nghiệp, 3 CV mẫu; CV thật không đưa lên git |
| `n8n/workflows/` | Workflow n8n dạng JSON |
| `notebooks/` | Phân cụm FCM và biểu đồ thí nghiệm (kèm bản HTML đã chạy) |
| `docs/` | Hướng dẫn cài n8n, Lark; bản xem trước các thư HTML |
| `figures/graph.mmd` | Sơ đồ đồ thị LangGraph |

## Cài đặt

1. Python 3.12. Tạo môi trường ảo và cài thư viện (phiên bản cụ thể đã dùng ở `requirements-lock.txt`):
   ```
   python -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   ```
2. Sao chép `.env.example` thành `.env`, điền `OPENAI_API_KEY` (và `GOOGLE_API_KEY` nếu cần đọc CV dạng ảnh),
   đặt `SCREENING_API_TOKEN` tùy ý.
3. Bật Docker Desktop, chạy n8n: `docker compose up -d`, mở http://localhost:5678. Cài Gmail, Lark và nạp workflow
   theo `docs/huong-dan-n8n.md` và `docs/huong-dan-lark.md`.
4. Kiểm tra: `.venv\Scripts\python scripts\check_env.py` (có gọi OpenAI hai lần rất nhỏ để thử khóa).

## Chạy hệ thống

| Việc | Lệnh | Tốn API? |
|---|---|---|
| Chạy kiểm thử | `.venv\Scripts\python -m pytest` | Không |
| Xem kế hoạch chấm một CV | `.venv\Scripts\python -m src.graph data\samples\cv_002_ba.pdf BA` | Không |
| Chấm một CV qua cả đồ thị | thêm `--model gpt-4o-mini --yes` vào lệnh trên | Có |
| Chạy API cho n8n | `.venv\Scripts\python -m uvicorn src.api:app --host 0.0.0.0 --port 8000` | Khi n8n gọi |
| Chấm cả thư mục CV qua API (API phải đang chạy) | `.venv\Scripts\python scripts\score_folder.py <thư mục DA> <thư mục BA> --yes --max-usd 3` | Có |
| Giải thích toàn cục (SHAP trên các hồ sơ đã chấm) | `.venv\Scripts\python -m src.agents.explainer DA` | Không |
| Phân cụm FCM trên kết quả chấm hàng loạt | `.venv\Scripts\python scripts\fcm_analysis.py --job DA` | Không |
| Rubric Agent soạn rubric nháp từ JD | `.venv\Scripts\python -m src.agents.rubric_agent draft data\jd\DA.md --job-id DA_AUTO --yes` | Có |
| HR duyệt rubric nháp | `.venv\Scripts\python -m src.agents.rubric_agent approve data\rubric\drafts\DA_AUTO.json data\jd\DA.md` | Không |
| Sao lưu n8n | `powershell -ExecutionPolicy Bypass -File scripts\backup_n8n.ps1` | Không |
| Canh n8n (tự khởi động lại khi mất kết nối Gmail) | `powershell -ExecutionPolicy Bypass -File scripts\n8n_watchdog.ps1` | Không |

Dữ liệu n8n (workflow, tài khoản, credential) nằm trong Docker volume `n8n_data`; `docker compose down` không xóa volume này.
