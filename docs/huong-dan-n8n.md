# Hướng dẫn cài Gmail và n8n cho luồng sàng lọc CV

Luồng: ứng viên gửi email kèm CV, n8n đọc email, **Triage Agent** phân loại email (sàng lọc / báo HR / bỏ qua), email ứng tuyển được gửi sang API Python để chấm, rồi n8n gửi email nháp cho HR duyệt; HR duyệt xong n8n mới gửi kết quả cho ứng viên. Hệ thống không bao giờ tự gửi email cho ứng viên khi chưa có HR duyệt.

### Triage Agent phân loại email thế nào

| Bước | Cách làm | Tốn API? |
|---|---|---|
| 1. Người gửi tự động (no-reply, thông báo Google...) | Bỏ qua ngay trong n8n | Không |
| 2. Có file PDF/DOCX + tiêu đề đúng mẫu + vị trí đang tuyển (DA, BA) | Sàng lọc luôn | Không |
| 3. Không có file, tiêu đề không theo mẫu, không có từ ứng tuyển | Bỏ qua | Không |
| 4. Còn lại (sai mẫu tiêu đề, quên CV, tiêu đề lạ có dấu gạch, hỏi thông tin...) | LLM đọc tiêu đề, tên file, nội dung và xếp loại | Có, khoảng 0,01 cent |

Ở bước 4, LLM chỉ trả nhãn (ứng tuyển / hỏi về tuyển dụng / không liên quan, kèm vị trí); hành động do code quyết định:
ứng tuyển có CV và vị trí DA/BA thì sàng lọc (kể cả khi viết sai tiêu đề), ứng tuyển thiếu CV hoặc vị trí chưa có rubric thì báo HR, hỏi về tuyển dụng thì báo HR, không liên quan thì bỏ qua, không chắc chắn hoặc LLM lỗi thì báo HR. Trước khi gửi LLM, tên người gửi được thay bằng [TÊN], email và số điện thoại bị che. Mỗi quyết định ghi vào `logs/triage.jsonl` (không có tiêu đề, tên, email).

Sau đó, ở bước đọc CV, file đính kèm không có các mục thường gặp của CV (Học vấn, Kinh nghiệm, Kỹ năng...) như hóa đơn, báo giá sẽ được chuyển HR xem, không tốn lượt gọi LLM.

Workflow đã import sẵn vào n8n với tên **"Sàng lọc CV: nhận email, chấm điểm, HR duyệt, gửi phản hồi"**, đang ở trạng thái tắt. File gốc: `n8n/workflows/cv-screening.json`, tạo bằng `scripts/build_n8n_workflow.py`.

## Bước 1. Chuẩn bị Gmail cho dự án

Dùng một Gmail riêng cho dự án, không dùng Gmail cá nhân.

1. Bật **Xác minh 2 bước**: Tài khoản Google → Bảo mật → Xác minh 2 bước.
2. Tạo **Mật khẩu ứng dụng** (App Password): Tài khoản Google → Bảo mật → Mật khẩu ứng dụng (hoặc tìm "App passwords"), đặt tên `n8n`, sao chép chuỗi 16 ký tự. Mật khẩu này chỉ hiện một lần.
3. Kiểm tra IMAP đang bật: Gmail → Cài đặt → Xem tất cả chế độ cài đặt → Chuyển tiếp và POP/IMAP (nếu mục này có trong tài khoản của bạn).

Không dùng mật khẩu đăng nhập Gmail cho n8n, chỉ dùng mật khẩu ứng dụng.

## Bước 2. Tạo 3 credential trong n8n

Mở http://localhost:5678 → menu **Credentials** → **Add credential**.

| Tên credential (gợi ý) | Loại | Thông tin |
|---|---|---|
| Gmail IMAP tuyển dụng | IMAP | User: Gmail dự án · Password: mật khẩu ứng dụng · Host: `imap.gmail.com` · Port: `993` · SSL/TLS: bật |
| Gmail SMTP tuyển dụng | SMTP | User: Gmail dự án · Password: mật khẩu ứng dụng · Host: `smtp.gmail.com` · Port: `465` · SSL/TLS: bật |
| CV Screening API | Header Auth | Name: `X-API-Key` · Value: giá trị `SCREENING_API_TOKEN` trong file `.env` của dự án |

Giá trị `SCREENING_API_TOKEN` đã được tạo sẵn ngẫu nhiên trong `.env`. Mở `.env` trong VS Code để sao chép, không gửi giá trị này cho ai.

## Bước 3. Gắn credential và sửa cấu hình trong workflow

Mở workflow, rồi lần lượt:

1. Node **Nhận email ứng tuyển**: chọn credential *Gmail IMAP tuyển dụng*.
2. Các node gửi email (**HR chọn kết quả**, **HR duyệt thư mời**, **HR duyệt thư từ chối**, **Gửi thư mời**, **Gửi thư từ chối**, ba node **Báo HR: ...**): chọn credential *Gmail SMTP tuyển dụng*.
3. Ba node HTTP (**Phân loại email (Triage Agent)**, **Gọi API sàng lọc**, **Soạn email theo quyết định**): chọn credential *CV Screening API*.
4. Node **Đọc email và file đính kèm**: sửa 2 dòng đầu:
   - `HR_EMAIL`: email nhận các email duyệt (có thể là email cá nhân của bạn khi chạy thử).
   - `FROM_EMAIL`: đúng Gmail dự án (phải trùng tài khoản SMTP, nếu không Gmail sẽ từ chối gửi).
5. Bấm **Save**. Node nào còn biểu tượng cảnh báo màu đỏ là còn thiếu credential hoặc tham số.

**Cách nhanh trên máy này:** bản `n8n/workflows/cv-screening.local.json` đã gắn sẵn credential và email (tạo bằng `scripts/build_n8n_workflow.py` với các tham số `--workflow-id`, `--*-cred`, `--hr-email`, `--from-email`). Bật Docker Desktop rồi nhập đè workflow cũ:

```
docker cp n8n/workflows/cv-screening.local.json cv-screening-n8n:/tmp/cv-screening.json
docker exec cv-screening-n8n n8n import:workflow --input=/tmp/cv-screening.json
```

Tải lại trang n8n để thấy bản mới.

## Bước 4. Chạy API Python

Mở terminal trong VS Code ở thư mục dự án và chạy (để cửa sổ này mở suốt lúc thử):

```
.venv\Scripts\python -m uvicorn src.api:app --host 0.0.0.0 --port 8000
```

Kiểm tra: mở http://localhost:8000/health, thấy `"status": "ok"` và `"token_configured": true` là được. Nếu Windows Firewall hỏi, cho phép mạng riêng (Private).

## Bước 5. Chạy thử một email (tốn API, khoảng 0,3 cent mỗi CV với gpt-4o-mini)

1. Trong workflow, bấm **Execute workflow** (chạy thủ công, chưa bật tự động).
2. Từ một email khác, gửi tới Gmail dự án:
   - Tiêu đề: `Data Analyst – Nguyễn Văn Thử`
   - Đính kèm: `data/samples/cv_001_da_strong.docx`
3. n8n lấy email chưa đọc, gọi API (khoảng 20 giây), rồi gửi email duyệt tới `HR_EMAIL`.
4. Mở email duyệt **trên chính máy đang chạy n8n**, bấm nút trả lời, nhập thời gian phỏng vấn (hoặc bấm Gửi/Không gửi với thư từ chối).
5. Email kết quả được gửi tới địa chỉ người nộp.

Khi chạy thử ổn mới bật công tắc **Active** để n8n tự kiểm tra hộp thư định kỳ.

## Lưu ý

- **Nút duyệt chỉ mở được trên máy này.** Link trong email duyệt trỏ về `http://localhost:5678`. Muốn HR duyệt từ máy khác cần đặt n8n ở địa chỉ công khai (biến `WEBHOOK_URL` trong `docker-compose.yml`), nằm ngoài phạm vi nguyên mẫu.
- **Thư cảm ơn tự động.** Ngay khi Triage Agent xác định email là hồ sơ ứng tuyển (có CV, đúng vị trí đang tuyển), n8n gửi thư "đã nhận hồ sơ" cho ứng viên (`/ack-email`, mẫu cố định, không gọi LLM, HR không cần duyệt), sau đó mới chấm CV. Số ngày hẹn phản hồi sửa ở `reply_days` trong `data/company.json`. Email không phải hồ sơ hoặc thiếu CV thì không gửi thư này (HR xem và trả lời).
- **Gửi CV mà n8n không chạy:** tắt rồi bật lại công tắc Active của workflow "Sàng lọc CV". Node đọc email tự kết nối lại Gmail mỗi 30 phút (đã gặp 29/11/2026: sau khi Docker khởi động lại, node vẫn bật nhưng không nhận email).
- **Mỗi email ứng tuyển tốn API** (khoảng 0,3 cent mỗi CV). Email mập mờ tốn thêm một lượt phân loại rất nhỏ; email rõ ràng không liên quan thì không tốn gì. Vẫn nên dùng hộp thư riêng cho dự án.
- **Gửi lại đúng file đã chấm không tốn tiền parse lần hai.** Mã hồ sơ được tạo từ nội dung file, nên kết quả parse và kho vector được dùng lại.
- **Email ứng viên không đi vào LLM; tên được che.** `/screen` chỉ nhận file CV và vị trí. `/triage` nhận tên người gửi chỉ để thay bằng [TÊN] trước khi gửi LLM, không lưu lại.
- **Tiêu đề nên theo mẫu của JD**: `[Vị trí] – [Họ tên]`. Viết sai mẫu vẫn được Triage Agent nhận ra nếu nội dung cho thấy là ứng tuyển. Hiện chỉ chấm được Data Analyst và Business Analyst; vị trí khác được báo HR.

## Sao lưu và khôi phục n8n

Ngày 22/11/2026 ổ dữ liệu của Docker Desktop (`docker_data.vhdx`) bị mất sau lỗi WSL (Docker báo `wsl-bootstrap: exit status 0x40010004` từ 17/11), kéo theo toàn bộ volume `n8n_data`: tài khoản, credential và lịch sử chạy. Workflow vẫn còn vì đã lưu trong `n8n/workflows/`. Từ đó n8n được ghim bản `2.43.7` trong `docker-compose.yml` (node Lark cộng đồng và các cách xử lý trong workflow được thử trên bản này).

**Sao lưu** (nên chạy sau mỗi lần đổi credential hoặc workflow):

```
powershell -ExecutionPolicy Bypass -File scripts\backup_n8n.ps1
```

Kết quả nằm ở `backups\n8n\<ngày giờ>\` (không đưa lên git vì có credential kèm khóa mã hóa). Cách khôi phục từ bản sao lưu ghi ở đầu file script.

**Dựng lại từ đầu khi không có bản sao lưu** (đã làm ngày 22/11/2026, khoảng 30 phút):

1. `docker compose up -d` trong thư mục dự án, mở http://localhost:5678 tạo tài khoản owner.
2. Cài node Lark cộng đồng bằng dòng lệnh (gói thiếu khai báo thư viện `glob` nên phải cài kèm; `--ignore-scripts` bỏ qua bước biên dịch `isolated-vm` không cần dùng):
   ```
   docker exec -u node cv-screening-n8n sh -c "mkdir -p ~/.n8n/nodes && cd ~/.n8n/nodes && npm install n8n-nodes-lark-global@2.0.1 glob@10.4.5 --omit=dev --ignore-scripts"
   docker restart cv-screening-n8n
   ```
3. Tạo 4 credential: IMAP, SMTP (mật khẩu ứng dụng Gmail), Header Auth `X-API-Key` (giá trị `SCREENING_API_TOKEN` trong `.env`), Lark Tenant Token (App ID, App Secret của app Lark).
4. Chạy lại `scripts/build_n8n_workflow.py` với ID credential mới (`--api-cred`, `--imap-cred`, `--smtp-cred`, `--lark-cred`), import 3 file `*.local.json`, bật 2 workflow bằng `n8n update:workflow --id=... --active=true` rồi `docker restart cv-screening-n8n`.
5. Chạy `scripts\backup_n8n.ps1` để lần sau chỉ cần khôi phục.
