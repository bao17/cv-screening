# Hướng dẫn kết nối Lark

Sau khi kết nối, mỗi CV được chấm sẽ tự ghi vào **Lark Base**, HR nhận **thẻ thông báo trên Lark**, và **duyệt thư
ngay trên Lark** (tin nhắn có nút), Base tự cập nhật trạng thái. Việc chấm và gửi thư vẫn chạy bình thường nếu Lark lỗi.

```
API chấm xong ─► Lark: tạo hồ sơ ─► ghi 9 dòng điểm tiêu chí ─► ghi nhật ký ─► gửi thẻ báo HR
HR gửi thư mời / thư từ chối / chọn không gửi ─► tìm hồ sơ theo mã ─► cập nhật trạng thái ─► ghi nhật ký
Email cần người xem (thiếu CV, hỏi thông tin...) ─► nhắn HR trên Lark
```

## Bước 1. Chuẩn bị trên Lark (bạn làm, khoảng 20 phút)

1. **Tạo Base trống**, đặt tên ví dụ *Tuyển dụng – Sàng lọc CV*. Link có dạng
   `https://<tenant>.larksuite.com/base/XXXXXXXX?table=...`: đoạn `XXXXXXXX` sau `/base/` là **app_token**.
2. **Cấp quyền cho app** dùng trong credential Lark của n8n: Lark Developer Console → app → *Permissions & Scopes*,
   bật quyền đọc/ghi Base (bitable) và gửi tin nhắn bằng bot (im:message). Tạo phiên bản mới, phát hành; nếu tenant
   cần quản trị viên duyệt thì nhờ admin duyệt. **Làm việc này sớm nhất vì có thể phải chờ.**
3. **Thêm app vào Base**: mở Base → *Chia sẻ* → tìm tên app → quyền *Có thể chỉnh sửa*.
4. **Chọn người nhận thông báo**: dùng email tài khoản Lark của HR (đơn giản nhất), hoặc tạo nhóm chat
   *Tuyển dụng*, thêm bot của app vào nhóm và lấy `chat_id` của nhóm (bắt đầu bằng `oc_`).

Gửi cho người cài đặt: **app_token**, **email Lark hoặc chat_id người nhận**, **tên credential Lark trong n8n**.

## Bước 2. Tạo 3 bảng tự động

Chạy lệnh tạo workflow kèm app_token và credential Lark (id lấy trong n8n → Credentials):

```
.venv\Scripts\python scripts\build_n8n_workflow.py --lark-app XXXXXXXX --lark-cred <id>:<tên credential> ...(các tham số cũ)
```

Import `n8n/workflows/lark-setup.local.json` vào n8n, mở workflow *Lark: thiết lập Base tuyển dụng*, bấm
**Execute workflow**. Node cuối *Mã các bảng* in ra mã 3 bảng (bắt đầu bằng `tbl`). Chỉ chạy **một lần**.

Ba bảng được tạo đúng tên và kiểu trường theo `src/lark.py`:

| Bảng | Mỗi dòng là | Trường chính |
|---|---|---|
| Hồ sơ ứng tuyển | một lần nộp CV cho một vị trí | ứng viên, file CV (tự gắn), vị trí, tổng điểm, đề xuất AI, giải thích, phản thực, trạng thái, quyết định HR, giờ duyệt |
| Điểm tiêu chí | một tiêu chí của một hồ sơ (liên kết về Hồ sơ) | điểm AI, trọng số, SHAP, câu trích bằng chứng, điều còn thiếu, điểm Reviewer, điểm phỏng vấn (HR nhập) |
| Nhật ký | một sự kiện (liên kết về Hồ sơ) | ai, làm gì, lúc nào |

## Bước 3. Bật Lark trong workflow chính

Chạy lại lệnh tạo workflow, thêm mã 3 bảng và người nhận, rồi import đè như các lần trước:

```
.venv\Scripts\python scripts\build_n8n_workflow.py --lark-app XXXXXXXX --lark-tables tblHOSO,tblDIEM,tblNHATKY --lark-receiver email:hr@congty.vn --lark-cred <id>:<tên> ...(các tham số cũ)
docker cp n8n/workflows/cv-screening.local.json cv-screening-n8n:/tmp/cv-screening.json
docker exec cv-screening-n8n n8n import:workflow --input=/tmp/cv-screening.json
```

Người nhận là nhóm chat thì dùng `--lark-receiver chat_id:oc_...`. Thiếu mã bảng hoặc người nhận thì các node
Lark vẫn ở trạng thái tắt.

## Bước 4. Chạy thử

Gửi một email CV, rồi kiểm tra: Base có 1 dòng Hồ sơ, các dòng Điểm tiêu chí, 1 dòng Nhật ký; HR nhận thẻ trên
Lark. Bấm duyệt thư trong email: dòng Hồ sơ đổi trạng thái, Nhật ký có thêm dòng. Node Lark nào lỗi (sai quyền,
sai mã bảng) thì xem tab **Executions** trong n8n: workflow vẫn chạy tiếp, chỉ node đó báo lỗi.

## Bước 5. Dashboard (dựng trong Lark, không cần code)

- **Vận hành (HR):** thẻ số hồ sơ chờ duyệt / quá hạn 24 giờ; số hồ sơ theo ngày và vị trí; phân bố đề xuất AI.
- **Minh bạch AI (báo cáo):** tỉ lệ HR đồng ý với AI (so trường *Đề xuất AI* và *Quyết định HR*); trung bình SHAP
  theo tiêu chí so với trọng số; số tiêu chí được Reviewer chấm lại; điểm AI so với điểm phỏng vấn.

## Mở vị trí tuyển dụng mới chỉ bằng JD

Base có thêm 2 bảng: **Vị trí tuyển dụng** (`tblNCm95FjOoZMcN`) và **Tiêu chí vị trí** (`tblKJ1Teg3PiOD7w`).
Workflow riêng `n8n/workflows/positions.local.json` ("Vị trí mới…") quét Lark mỗi 2 phút.

| Bước | HR làm | Hệ thống làm |
|---|---|---|
| 1 | Thêm một dòng ở **Vị trí tuyển dụng**: điền *Vị trí* (ví dụ `Sale Intern`) và đính kèm file JD (PDF hoặc DOCX, tối đa 10 MB) vào cột *File JD*. Trạng thái tự là **Mới** | – |
| 2 | – | Trong vòng 2 phút: trạng thái **Đang soạn rubric** → n8n xin link tải tạm của file từ Lark → API tải file, trích chữ (Docling, không tốn API; PDF dạng ảnh thì OCR cục bộ). JD đọc được **dưới 300 ký tự** (file trống, ảnh quá mờ, nhầm file) thì dừng, trạng thái **Lỗi** kèm lý do, chưa gọi LLM; HR thay file rồi đổi trạng thái về **Mới**. Đủ dài thì Rubric Agent (gpt-4o, khoảng 1–2 cent) soạn 5–10 tiêu chí, ghi từng tiêu chí vào bảng **Tiêu chí vị trí**, trạng thái **Chờ HR duyệt**, bot nhắn HR |
| 3 | Bot gửi thẻ **Rubric nháp** (danh sách tiêu chí, nút *Xem/sửa trên Base*, nút *Duyệt hoặc soạn lại* mở form; bấm xong thẻ tự khóa). Muốn sửa thì mở **Tiêu chí vị trí** (lọc theo *Mã vị trí*), sửa thẳng trên bảng: tên, loại Bắt buộc/Ưu tiên, trọng số (tổng phải 100), căn cứ JD, mô tả Mức 1–3, từ khóa | – |
| 4a | Đồng ý: đổi trạng thái vị trí thành **HR duyệt** | Kiểm tra lại toàn bộ (tổng trọng số, căn cứ có trong JD, không có tiêu chí phân biệt đối xử, 5–10 tiêu chí). Đạt: trạng thái **Đang tuyển**, bot nhắn "Đã mở vị trí". Chưa đạt: về **Chờ HR duyệt**, cột *Kết quả kiểm tra* liệt kê mọi lỗi |
| 4b | Muốn soạn lại: ghi *Góp ý của HR*, đổi trạng thái thành **Làm lại** | Rubric Agent soạn lần mới theo góp ý (cột *Lần soạn* tăng 1; khi duyệt chỉ lấy dòng của lần mới nhất) |

Từ lúc **Đang tuyển**, không cần sửa code: Triage nhận email tiêu đề `Sale Intern – Họ tên` (hoặc các *Tên gọi khác*),
API chấm theo rubric mới, Lark ghi hồ sơ như hai vị trí cũ. Rubric đã duyệt nằm ở `data/rubric/<MÃ>.json`, bản nháp ở
`data/rubric/drafts/`, JD ở `data/jd/<MÃ>.md`.

Import workflow (sau khi bật Docker):
```
docker cp n8n/workflows/positions.local.json cv-screening-n8n:/tmp/positions.local.json
docker exec cv-screening-n8n n8n import:workflow --input=/tmp/positions.local.json
docker exec cv-screening-n8n n8n update:workflow --id=ViTriMoiLarkJD01 --active=true
docker restart cv-screening-n8n
```

## HR duyệt trên Lark

Khi Lark đã bật (có Base, mã bảng, người nhận), 3 bước duyệt chuyển từ email sang tin nhắn Lark của bot:

| Tin nhắn | Khi nào | HR bấm |
|---|---|---|
| **Cần quyết định: <tên>** | Điểm sát ngưỡng | **Mời phỏng vấn** hoặc **Từ chối**; hệ thống soạn thư theo lựa chọn rồi gửi tin duyệt thư |
| **Duyệt thư mời: <tên>** | Đề xuất mời (hoặc HR vừa chọn mời) | **Duyệt thư mời**: mở form, chọn *Gửi thư mời* và nhập giờ (ví dụ `9h00 thứ Hai 27/10/2026`), hoặc chọn *Không gửi (hủy thư)* |
| **Duyệt thư từ chối: <tên>** | Đề xuất từ chối | **Gửi email** hoặc **Không gửi** |

Tin nhắn duyệt có bản nháp thư gửi ứng viên; phân tích điểm nằm ở thẻ **Hồ sơ mới** gửi ngay trước. Mỗi bước duyệt
trong n8n gồm: *Lark: hỏi …* (gửi thẻ có nút) → *Chờ HR: …* (node Wait) → node tên cũ (đổi câu trả lời về dạng cũ).
Không dùng chế độ "gửi và chờ" của node Lark cộng đồng vì lỗi với n8n 2.43. Muốn quay lại duyệt qua email: thêm
`--approval email` khi chạy `build_n8n_workflow.py`.

## Lịch phỏng vấn tự động trên Lark Calendar

Khi HR duyệt thư mời và nhập giờ phỏng vấn (ví dụ `9h00 thứ Hai 01/12/2026`), sau khi gửi thư cho ứng viên, n8n
(khu ⑨ của workflow chính):

1. Tạo sự kiện "Phỏng vấn <tên ứng viên> – <vị trí>" trong lịch của bot Lark, dài `interview_minutes` phút
   (`data/company.json`), có địa điểm văn phòng, mã hồ sơ, đặt chế độ riêng tư.
2. Mời **HR** (người nhận thẻ duyệt) và **người phỏng vấn** của vị trí: cột **Người phỏng vấn** (kiểu Người,
   chọn nhiều) ở bảng **Vị trí tuyển dụng**. Lark tự gửi lời mời và nhắc trước **1 ngày** và **1 giờ**.
   Vị trí chưa có dòng ở bảng này (DA, BA dùng rubric có sẵn) thì chỉ mời HR; sự kiện cho phép người dự sửa
   nên HR thêm người phỏng vấn ngay trên lịch.
3. Ghi link sự kiện vào cột **Lịch phỏng vấn** của hồ sơ.

Không đọc được giờ HR nhập (ví dụ "sáng mai") thì thư vẫn gửi, bot nhắn HR tạo lịch tay. Ứng viên không được mời
vào sự kiện Lark (họ đã nhận file .ics trong thư). Quyền cần cho app Lark: Calendar (đọc, tạo sự kiện, thêm
khách mời); app hiện dùng đã có sẵn (kiểm tra 22/11/2026).

## Thông tin ứng viên, nhắc việc và dashboard (30/11/2026)

**Cột thông tin ứng viên** ở bảng Hồ sơ ứng tuyển (`src/candidate.py`, không gọi AI): họ tên đọc trong CV (dòng đầu
CV bắt đầu bằng họ người Việt; không đọc được, ví dụ CV Canva vẽ tên thành hình, thì dùng tên trong tiêu đề email
hoặc tên người gửi), số điện thoại, Link hồ sơ (LinkedIn, GitHub, trang cá nhân gộp một cột; tìm bằng quy tắc lúc đọc CV, văn bản gốc
không lưu), trường, chuyên ngành, năm tốt nghiệp, kinh nghiệm gần nhất, kỹ năng chính, chứng chỉ (từ hồ sơ đã trích),
ngôn ngữ CV, nguồn ứng tuyển, **Thư cảm ơn** (đã gửi thư tự động) và Ghi chú HR (HR nhập). Cố ý không
có ngày sinh, giới tính, địa chỉ, ảnh. Cột công thức **HR so với AI**: Đồng ý với AI / Khác AI / AI để HR quyết định
(sát ngưỡng, gắn cờ) / Chưa quyết định.

**Workflow "Nhắc HR"** (`NhacHRChoDuyet01`, `n8n/workflows/reminder.json`): 9h00 và 14h00 thứ Hai – thứ Sáu, tìm hồ
sơ có trạng thái Chờ duyệt / Cần HR quyết định / Cần xem tay và nhắn HR một thẻ Lark (cũ nhất lên đầu, hồ sơ chờ
quá 24 giờ có dấu ⏰, nút mở bảng Hồ sơ). Không có hồ sơ chờ thì không nhắn.

**Dashboard "Tổng quan tuyển dụng"** (trong Base): tổng hồ sơ, số AI đề xuất Đạt, đang chờ HR, đã mời phỏng vấn,
điểm trung bình; hồ sơ theo vị trí, đề xuất của AI, trạng thái xử lý, HR so với đề xuất AI, điểm trung bình theo vị
trí, hồ sơ theo ngày nộp, HR đồng ý với AI, Top 10 ứng viên điểm cao. Giao diện SimpleBlue; hàng **slicer** ngay dưới tiêu đề (Vị trí, Đề xuất AI, Trạng thái, HR so với AI, Ngôn ngữ CV) lọc toàn bộ dashboard, ai xem cũng bấm được. Dựng bằng `lark-cli base +dashboard-block-create` (slicer: `--type slicer --no-validate`, data_config `{table_name, group_by:[{field_name}], displayMode: tiled|dropdown, selectMode: multiple}`); số liệu tự cập nhật theo bảng.

**Thẻ nhắc có nút duyệt (30/11/2026):** khi gửi thẻ duyệt, workflow ghi "Bước chờ" và "Link duyệt" (link của nút
trên thẻ) vào hồ sơ; thẻ nhắc 9h/14h hiện đúng nút cho từng hồ sơ (Mời phỏng vấn / Từ chối, Duyệt thư mời, Gửi thư từ
chối / Không gửi) và nút mở view "Chờ HR xử lý". Hồ sơ gửi thẻ trước ngày này không có link nên chỉ hiện chữ.

## Giới hạn hiện tại

- Nút duyệt (trong tin nhắn Lark, cũng như trong email trước đây) mở trang n8n để tiếp tục luồng, nên chỉ bấm được
  trên máy đang chạy n8n (`localhost:5678`). Bấm trên điện thoại cần đưa n8n ra địa chỉ công khai (tunnel) hoặc đổi sang
  nút gọi lại qua kết nối dài của Lark (node Lark Trigger, sự kiện `card.action.trigger`; phải bật chế độ kết nối dài
  cho callback trong Lark Developer Console).
- Họ tên, email ứng viên được ghi vào Base để HR làm việc: hãy phân quyền Base chỉ cho người phụ trách tuyển dụng.
