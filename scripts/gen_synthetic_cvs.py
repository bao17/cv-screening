"""Sinh CV GIẢ LẬP (người không có thật) cho DA và BA để có đủ dữ liệu thử FCM. KHÔNG gọi API.

Cách làm: mỗi ứng viên có một "hồ sơ ẩn" = mức 0–3 cho từng tiêu chí rubric, sinh từ một nguyên mẫu năng lực
(toàn diện, thiên kỹ thuật, thiên hệ thống, thiên nghiệp vụ, trung bình, mới bắt đầu, lai) cộng nhiễu. Nội dung CV
được ghép từ các câu viết sẵn đúng mức mô tả trong rubric (mức 1 chỉ nêu tên kỹ năng, mức 2 làm một việc cụ thể,
mức 3 làm thật, có quy mô hoặc kết quả đo được), xen câu "độn" không liên quan cho giống CV thật.
Khoảng 20% CV viết bằng tiếng Anh (cùng kho câu, cùng mức) để so điểm AI giữa hai ngôn ngữ ở cùng năng lực.
Đáp án (ngôn ngữ, mức dự kiến từng tiêu chí, điểm nhóm năng lực, nguyên mẫu) ghi ở _dap_an.csv trong từng thư mục:
dùng để kiểm tra AI chấm có đúng không và FCM có tách đúng các nhóm không.

Giới hạn cần nêu trong báo cáo: dữ liệu giả lập phản ánh giả định của người tạo về phân bố ứng viên, chỉ dùng để
minh họa và kiểm thử phương pháp, không thay cho dữ liệu tuyển dụng thật.

Chạy: .venv\\Scripts\\python scripts\\gen_synthetic_cvs.py --n 50 --out CV
      (tạo .docx; sau đó scripts\\docx_to_pdf.ps1 đổi khoảng 70% sang PDF bằng Word)
"""
import argparse
import csv
import random
import re
import unicodedata
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.shared import Pt, RGBColor

ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Nhóm năng lực (đặc trưng đầu vào cho FCM) và nguyên mẫu ứng viên
# ---------------------------------------------------------------------------
GROUPS = {
    "DA": {"G1_ky_thuat_du_lieu": ["DA1", "DA4", "DA7"],
           "G2_tich_hop_he_thong": ["DA2", "DA3", "DA6"],
           "G3_nghiep_vu_trinh_bay": ["DA5", "DA8", "DA9"]},
    "BA": {"G1_phan_tich_mo_hinh_hoa": ["BA1", "BA2", "BA3"],
           "G2_du_lieu_cai_tien": ["BA4", "BA5"],
           "G3_khach_hang_nen_tang": ["BA6", "BA7", "BA8"]},
}
# (tên, mức trung bình của 3 nhóm, số ứng viên trên 50)
ARCHETYPES = [("toan_dien", (2.7, 2.7, 2.5), 7), ("thien_G1", (2.6, 1.4, 0.8), 9),
              ("thien_G2", (1.4, 2.6, 1.0), 8), ("thien_G3", (0.9, 1.0, 2.6), 9),
              ("trung_binh", (1.7, 1.7, 1.7), 8), ("moi_bat_dau", (0.6, 0.4, 0.9), 6), ("lai", None, 3)]
NOISE = 0.55

# ---------------------------------------------------------------------------
# Từ điển điền chỗ trống
# ---------------------------------------------------------------------------
SLOTS = {
    "DOMAIN": ["bán lẻ", "chuỗi cà phê", "thương mại điện tử", "logistics", "giáo dục", "khách sạn", "phòng khám",
               "nhà sách", "mỹ phẩm", "nội thất"],
    "ROWS": ["120 nghìn", "350 nghìn", "1,2 triệu", "2,5 triệu", "4 triệu", "8 triệu"],
    "GB": ["2 GB", "6 GB", "12 GB", "20 GB"],
    "BI": ["Power BI", "Looker Studio", "Tableau", "Metabase"],
    "AUTO": ["n8n", "Make", "Zapier", "Power Automate"],
    "APP": ["Google Sheets", "Lark Base", "Haravan", "KiotViet", "HubSpot", "Shopee Seller Center", "Sapo"],
    "API": ["API Shopee", "API TikTok Shop", "Google Sheets API", "API Lark", "API Haravan", "API Facebook Graph",
            "API OpenWeather"],
    "COMPANY": ["Công ty TNHH Bán lẻ Sông Hàn", "Công ty CP Giải pháp Số Miền Trung", "Công ty TNHH Logistics Tiên Sa",
                "Công ty CP Du lịch Biển Xanh", "Công ty TNHH Giáo dục Ánh Dương", "Chuỗi cà phê Hạt Mộc",
                "Công ty TNHH Phần mềm Lam Sơn", "Công ty CP Thương mại Phú Lộc", "Nhà sách Trí Tuệ Việt",
                "Công ty TNHH Nội thất Gỗ Thông"],
    "K": ["5", "6", "8", "10", "12"],
    "M": ["15", "20", "24", "30", "36"],
    "T1": ["3", "5", "8", "12"], "T2": ["10", "20", "30", "45"],
    "PCT": ["20", "25", "30", "40", "35"],
    "DAYS1": ["5", "7", "4"], "DAYS2": ["2", "1", "3"],
    "NUSER": ["15", "20", "30", "45"],
    "GH": ["minhanh-data", "hoangnam-dev", "thuylinh-da", "quocbao-py", "ngocha-analytics"],
}

# Câu theo tiêu chí và mức. Mức 1: cụm kỹ năng (đưa vào mục Kỹ năng). Mức 2, 3: câu trong Kinh nghiệm/Dự án.
DA = {
    "DA1": {1: ["SQL cơ bản", "MySQL"],
            2: ["Viết truy vấn SQL (JOIN, GROUP BY) tổng hợp doanh thu theo tháng cho đồ án môn Cơ sở dữ liệu về {DOMAIN}.",
                "Dùng MySQL ghép bảng khách hàng, đơn hàng và sản phẩm bằng JOIN để làm báo cáo bán hàng hằng tuần.",
                "Viết các câu lệnh SELECT, JOIN, GROUP BY trên PostgreSQL để trích dữ liệu đơn hàng cho nhóm kinh doanh."],
            3: ["Thiết kế 12 bảng dữ liệu và viết truy vấn dùng window function (ROW_NUMBER, LAG) tính tỷ lệ khách quay lại trên {ROWS} dòng đơn hàng.",
                "Tối ưu truy vấn báo cáo trên PostgreSQL bằng chỉ mục và CTE, giảm thời gian chạy từ {T1} phút xuống {T2} giây.",
                "Viết subquery và window function phân tích cohort khách hàng trên bảng giao dịch {ROWS} dòng."]},
    "DA2": {1: ["Tự động hóa: {AUTO}"],
            2: ["Dựng luồng {AUTO} tự động chép đơn hàng mới từ {APP} sang Google Sheets.",
                "Tạo workflow {AUTO} gửi dữ liệu form đăng ký sang {APP} và báo qua email cho nhóm."],
            3: ["Xây 6 luồng {AUTO} chạy mỗi giờ đồng bộ đơn hàng, tồn kho từ {APP} về Lark Base, có nhánh xử lý lỗi và gửi cảnh báo.",
                "Thiết kế pipeline ETL chạy hằng đêm: lấy dữ liệu từ {APP}, làm sạch bằng Python rồi nạp vào BigQuery, ghi log và tự chạy lại khi lỗi."]},
    "DA3": {1: ["REST API"],
            2: ["Gọi {API} bằng Python (thư viện requests) để lấy dữ liệu đơn hàng phục vụ phân tích.",
                "Dùng Postman thử và gọi {API} lấy danh sách sản phẩm về Google Sheets."],
            3: ["Tích hợp {API} và Google Sheets API vào hệ thống báo cáo: xác thực OAuth 2.0, làm mới token, xử lý phân trang và giới hạn tần suất gọi.",
                "Viết module gọi 4 API bán hàng có xử lý token hết hạn, phân trang và ghi lại lỗi để chạy lại."]},
    "DA4": {1: ["BigQuery", "Pandas"],
            2: ["Làm sạch bộ dữ liệu giao dịch {DOMAIN} (xử lý giá trị thiếu, dòng trùng, chuẩn hóa ngày tháng) bằng Pandas.",
                "Xử lý và chuẩn hóa bộ dữ liệu khảo sát khách hàng trước khi phân tích cho đồ án."],
            3: ["Xử lý {GB} dữ liệu log truy cập ({ROWS} dòng) trên BigQuery, chia bảng theo ngày để giảm chi phí truy vấn.",
                "Dùng PySpark xử lý {ROWS} dòng giao dịch, lưu kết quả vào kho dữ liệu đám mây Google BigQuery."]},
    "DA5": {1: ["{BI}"],
            2: ["Dựng dashboard {BI} theo dõi doanh thu và đơn hàng theo kênh bán cho đồ án tốt nghiệp.",
                "Làm báo cáo trực quan trên {BI} về hành vi mua hàng của khách {DOMAIN}."],
            3: ["Xây 5 dashboard {BI} cho phòng kinh doanh và ban giám đốc, cập nhật tự động hằng ngày, dùng trong họp giao ban tuần.",
                "Duy trì hệ thống báo cáo {BI} cho 4 phòng ban, được trưởng phòng dùng để quyết định nhập hàng hằng tháng."]},
    "DA6": {1: ["Phân tích yêu cầu, thiết kế database"],
            2: ["Vẽ ERD 8 thực thể cho hệ thống quản lý {DOMAIN} trong đồ án Phân tích thiết kế hệ thống.",
                "Phỏng vấn {K} người dùng để thu thập yêu cầu cho hệ thống quản lý kho của nhóm."],
            3: ["Tự thiết kế hệ thống dữ liệu bán hàng cho {COMPANY}: thu thập yêu cầu với chủ doanh nghiệp, thiết kế ERD, dựng cơ sở dữ liệu và bàn giao.",
                "Thiết kế và triển khai cơ sở dữ liệu quản lý học viên cho khách hàng, từ khảo sát yêu cầu đến vận hành."]},
    "DA7": {1: ["Python", "JavaScript"],
            2: ["Viết script Python (Pandas) tự động gộp 30 file Excel báo cáo bán hàng thành một bảng.",
                "Viết script Google Apps Script (JavaScript) chuẩn hóa tên và số điện thoại khách hàng."],
            3: ["Phát triển công cụ Python thu thập và làm sạch dữ liệu giá sản phẩm, mã nguồn công khai tại github.com/{GH}/price-tracker.",
                "Viết thư viện Python nhỏ đọc báo cáo Excel và xuất biểu đồ, công khai trên GitHub (github.com/{GH}) và có người dùng khác đóng góp."]},
    "DA8": {1: ["Quan tâm tới quản trị và vận hành doanh nghiệp."],
            2: ["Đồ án môn Hệ thống ERP: mô phỏng quy trình mua hàng – bán hàng trên Odoo.",
                "Bài tập lớn học phần Quản trị quan hệ khách hàng (CRM) về quy trình chăm sóc khách hàng {DOMAIN}."],
            3: ["Cấu hình và vận hành Odoo (bán hàng, kho) cho {COMPANY}, hỗ trợ nhân viên dùng hằng ngày.",
                "Quản trị dữ liệu khách hàng trên hệ thống CRM HubSpot của công ty, phân quyền và làm sạch dữ liệu định kỳ."]},
    "DA9": {1: ["Giao tiếp tốt, làm việc nhóm"],
            2: ["Trình bày kết quả phân tích cho nhóm kinh doanh và thống nhất chỉ số báo cáo với phòng marketing.",
                "Phối hợp với bộ phận kho để xác nhận số liệu trước khi gửi báo cáo."],
            3: ["Trình bày báo cáo hằng tuần cho trưởng phòng và ban giám đốc; tổ chức 3 buổi hướng dẫn dùng dashboard cho {NUSER} nhân viên.",
                "Thường xuyên làm việc với khách hàng, dẫn họp chốt yêu cầu báo cáo và đào tạo người dùng cuối."]},
}
BA = {
    "BA1": {1: ["Phân tích yêu cầu (BA)"],
            2: ["Phỏng vấn {K} người dùng và viết {M} user story cho ứng dụng đặt lịch {DOMAIN} trong đồ án Phân tích thiết kế hệ thống.",
                "Thu thập yêu cầu từ nhóm người dùng, lập danh sách chức năng và tiêu chí chấp nhận cho website {DOMAIN}."],
            3: ["Làm việc với {COMPANY} thu thập yêu cầu, viết BRD và SRS cho hệ thống quản lý {DOMAIN}; quản lý product backlog trên Jira.",
                "Tham gia 3 dự án phần mềm cho khách hàng thật: phân tích yêu cầu, viết SRS, duy trì backlog hơn 100 user story."]},
    "BA2": {1: ["Draw.io, BPMN"],
            2: ["Vẽ quy trình đặt hàng – giao hàng bằng BPMN trên Draw.io cho đồ án môn học.",
                "Mô hình hóa quy trình nhập kho hiện tại (AS-IS) bằng sơ đồ swimlane cho nhóm."],
            3: ["Thiết kế quy trình duyệt mua hàng liên phòng (kinh doanh, kế toán, kho) và dựng workflow chạy thật trên Lark Approval.",
                "Dựng workflow phê duyệt đề xuất trên {AUTO} và Lark Base cho {COMPANY}, đang được {NUSER} nhân viên sử dụng."]},
    "BA3": {1: ["Viết tài liệu"],
            2: ["Viết hướng dẫn sử dụng 15 trang cho phần mềm quản lý thư viện của nhóm.",
                "Viết đặc tả chức năng (use case specification) cho module thanh toán của đồ án."],
            3: ["Soạn bộ 12 SOP theo mẫu chuẩn của công ty cho phòng chăm sóc khách hàng, dùng để đào tạo nhân viên mới.",
                "Viết bộ tài liệu bàn giao (SRS, hướng dẫn sử dụng, tài liệu đào tạo) khi chuyển giao hệ thống cho khách hàng."]},
    "BA4": {1: ["Excel, Google Sheets"],
            2: ["Dùng Excel (PivotTable, XLOOKUP) tổng hợp số liệu bán hàng hằng tuần cho phòng kinh doanh.",
                "Viết truy vấn SQL cơ bản lấy danh sách khách hàng theo khu vực cho chiến dịch marketing."],
            3: ["Phân tích {ROWS} dòng đơn hàng bằng SQL và Power BI, chỉ ra 3 nhóm sản phẩm lỗ và khuyến nghị điều chỉnh giá, được trưởng phòng áp dụng.",
                "Dựng dashboard theo dõi tỷ lệ hủy đơn, phân tích nguyên nhân và đề xuất thay đổi chính sách giao hàng."]},
    "BA5": {1: ["Giải quyết vấn đề tốt"],
            2: ["Đề xuất bỏ bước nhập liệu trùng giữa kho và kế toán trong quy trình xuất hàng.",
                "Tìm nguyên nhân đơn hàng giao trễ và đề xuất thay đổi cách phân ca giao hàng."],
            3: ["Cải tiến quy trình xử lý đơn hoàn trả, giảm thời gian xử lý từ {DAYS1} ngày xuống {DAYS2} ngày.",
                "Chuẩn hóa biểu mẫu nhập liệu, giảm {PCT}% lỗi sai dữ liệu đơn hàng sau 2 tháng áp dụng."]},
    "BA6": {1: ["Giao tiếp tốt"],
            2: ["Làm việc với người dùng thử nghiệm, ghi nhận và tổng hợp phản hồi cho nhóm phát triển.",
                "Liên hệ khách hàng của dự án để xác nhận lại yêu cầu và lịch bàn giao."],
            3: ["Làm việc trực tiếp với khách hàng hằng tuần: tiếp nhận yêu cầu thay đổi, đánh giá ảnh hưởng, hỗ trợ triển khai và đào tạo người dùng.",
                "Phụ trách đầu mối với 4 khách hàng doanh nghiệp, xử lý yêu cầu thay đổi và hỗ trợ triển khai tại chỗ."]},
    "BA8": {1: ["Ham học hỏi"],
            2: [],  # chứng chỉ, xem CERTS
            3: ["Tự học Jira và Power BI trong 3 tuần rồi áp dụng dựng bảng theo dõi tiến độ cho nhóm thực tập.",
                "Tự học BPMN và Lark Base, sau đó áp dụng số hóa quy trình xin nghỉ phép cho câu lạc bộ."]},
}
BANK = {"DA": DA, "BA": BA}
CERTS = ["Google Data Analytics Professional Certificate (Coursera)", "Business Analysis Fundamentals (Udemy)",
         "Scrum Fundamentals Certified (SFC)", "SQL for Data Analysis (Coursera)", "Microsoft Excel Expert (MOS)",
         "Agile with Atlassian Jira (Coursera)", "Power BI Data Analyst Associate (PL-300)"]
OTHER_CERTS = ["TOEIC 650", "TOEIC 750", "IELTS 6.5", "Chứng chỉ tin học văn phòng MOS Word"]

# Câu "độn": việc thật nhưng không chứng minh tiêu chí nào
FILLER = ["Hỗ trợ nhập liệu và kiểm tra chứng từ hằng ngày.", "Quản lý fanpage, trả lời tin nhắn khách hàng.",
          "Tham gia họp nhóm hằng tuần và cập nhật tiến độ công việc.", "Sắp xếp hồ sơ, lưu trữ tài liệu của phòng.",
          "Chuẩn bị hậu cần cho sự kiện ra mắt sản phẩm.", "Hỗ trợ đồng nghiệp chuẩn bị tài liệu họp.",
          "Kiểm kê hàng hóa cuối tháng cùng bộ phận kho."]
FILLER_PROJECT = ["Phân công công việc và theo dõi tiến độ cho nhóm 4 thành viên.",
                  "Viết báo cáo tổng kết và thuyết trình cuối kỳ trước giảng viên.",
                  "Khảo sát tài liệu và các sản phẩm tương tự trước khi làm.",
                  "Kiểm thử chức năng và sửa lỗi trước buổi bảo vệ."]
PART_TIME = [("Nhân viên phục vụ", "Nhà hàng Biển Đông"), ("Gia sư Toán", "Trung tâm Gia sư Hòa Khánh"),
             ("Nhân viên bán hàng", "Cửa hàng thời trang Mây"), ("Cộng tác viên nội dung", "Trang tin sinh viên Đà Nẵng")]
CLUBS = ["Câu lạc bộ Tin học", "Câu lạc bộ Kỹ năng", "Đội Tình nguyện Mùa hè xanh", "Câu lạc bộ Khởi nghiệp",
         "Câu lạc bộ Tiếng Anh"]

# Trường theo nhóm ngành cho hợp lý (Bách khoa không đào tạo Marketing...)
UNIS_IT = ["Trường Đại học Bách khoa – Đại học Đà Nẵng", "Trường Đại học CNTT và Truyền thông Việt – Hàn",
           "Trường Đại học Duy Tân", "Trường Đại học FPT Đà Nẵng"]
UNIS_ECON = ["Trường Đại học Kinh tế – Đại học Đà Nẵng", "Trường Đại học Duy Tân", "Trường Đại học FPT Đà Nẵng"]
MAJORS = {3: ["Công nghệ thông tin", "Khoa học máy tính", "Hệ thống thông tin"],
          2: ["Hệ thống thông tin quản lý", "Thương mại điện tử", "Khoa học dữ liệu", "Thống kê"],
          0: ["Quản trị kinh doanh", "Kế toán", "Marketing", "Tài chính – Ngân hàng", "Ngôn ngữ Anh"]}
REL_CERT = re.compile(r"data|dữ liệu|phân tích|analy|sql|python|excel|scrum|agile|ecba|iiba|tin học", re.I)

SURNAMES = ["Nguyễn", "Trần", "Lê", "Phạm", "Hoàng", "Huỳnh", "Phan", "Võ", "Đặng", "Bùi", "Đỗ", "Ngô", "Dương", "Lý"]
MIDDLES = ["Văn", "Thị", "Minh", "Ngọc", "Thanh", "Quốc", "Hoài", "Gia", "Bảo", "Thu", "Đức", "Khánh", "Phương"]
GIVENS = ["An", "Bình", "Châu", "Dung", "Giang", "Hà", "Hải", "Hiếu", "Hoa", "Huy", "Khoa", "Lan", "Linh", "Long",
          "Mai", "Nam", "Nhi", "Phúc", "Quân", "Quỳnh", "Sơn", "Tâm", "Thảo", "Trang", "Trí", "Tú", "Vy", "Yến"]
TITLES = {"DA": ["Data Analyst Intern", "Thực tập sinh Phân tích dữ liệu", "Data Analyst"],
          "BA": ["Business Analyst Intern", "Thực tập sinh Phân tích nghiệp vụ", "Business Analyst (Intern)"]}
OBJECTIVES = {"DA": ["Mong muốn áp dụng kiến thức phân tích dữ liệu để hỗ trợ doanh nghiệp ra quyết định.",
                     "Trở thành chuyên viên phân tích dữ liệu trong 2 năm tới, học hỏi từ dự án thực tế.",
                     "Tìm môi trường thực tập để rèn kỹ năng xử lý và trực quan hóa dữ liệu."],
              "BA": ["Mong muốn trở thành Business Analyst, cầu nối giữa người dùng và đội phát triển.",
                     "Tìm cơ hội thực tập phân tích nghiệp vụ để học cách làm việc với khách hàng thật.",
                     "Phát triển kỹ năng phân tích quy trình và viết tài liệu trong môi trường chuyên nghiệp."]}


# ---------------------------------------------------------------------------
# Bản tiếng Anh: cùng tiêu chí, cùng mức như bản tiếng Việt (để so điểm AI giữa hai ngôn ngữ ở cùng năng lực)
# ---------------------------------------------------------------------------
SLOTS_EN = {
    "DOMAIN": ["retail", "coffee chain", "e-commerce", "logistics", "education", "hotel", "clinic", "bookstore",
               "cosmetics", "furniture"],
    "ROWS": ["120K", "350K", "1.2M", "2.5M", "4M", "8M"],
    "COMPANY": ["Song Han Retail Co., Ltd.", "Central Digital Solutions JSC", "Tien Sa Logistics Co., Ltd.",
                "Blue Sea Travel JSC", "Anh Duong Education Co., Ltd.", "Hat Moc Coffee", "Lam Son Software Co., Ltd.",
                "Phu Loc Trading JSC", "Tri Tue Viet Bookstore", "Go Thong Furniture Co., Ltd."],
}
DA_EN = {
    "DA1": {1: ["SQL (basic)", "MySQL"],
            2: ["Wrote SQL queries (JOIN, GROUP BY) to summarize monthly revenue for a database course project on {DOMAIN}.",
                "Joined customer, order and product tables in MySQL to build a weekly sales report.",
                "Wrote SELECT, JOIN and GROUP BY statements on PostgreSQL to extract order data for the sales team."],
            3: ["Designed a 12-table schema and wrote window-function queries (ROW_NUMBER, LAG) to compute customer return rate on {ROWS} order rows.",
                "Optimized PostgreSQL reporting queries with indexes and CTEs, cutting run time from {T1} minutes to {T2} seconds.",
                "Wrote subqueries and window functions for customer cohort analysis on a {ROWS}-row transaction table."]},
    "DA2": {1: ["Automation: {AUTO}"],
            2: ["Built a {AUTO} flow that copies new orders from {APP} to Google Sheets automatically.",
                "Created a {AUTO} workflow that sends sign-up form data to {APP} and notifies the team by email."],
            3: ["Built 6 hourly {AUTO} flows syncing orders and inventory from {APP} to Lark Base, with error-handling branches and alerts.",
                "Designed a nightly ETL pipeline: extract data from {APP}, clean it with Python and load it into BigQuery, with logging and automatic retries."]},
    "DA3": {1: ["REST API"],
            2: ["Called the {API} with Python (requests) to collect order data for analysis.",
                "Tested and called the {API} in Postman to pull the product list into Google Sheets."],
            3: ["Integrated the {API} and Google Sheets API into a reporting system: OAuth 2.0 authentication, token refresh, pagination and rate limiting.",
                "Wrote a module calling 4 sales APIs with expired-token handling, pagination and error logging for retries."]},
    "DA4": {1: ["BigQuery", "Pandas"],
            2: ["Cleaned a {DOMAIN} transaction dataset (missing values, duplicates, date formats) with Pandas.",
                "Processed and standardized a customer survey dataset before analysis for a course project."],
            3: ["Processed {GB} of access logs ({ROWS} rows) on BigQuery, partitioning tables by date to reduce query cost.",
                "Used PySpark to process {ROWS} transaction rows and stored the results in the Google BigQuery cloud data warehouse."]},
    "DA5": {1: ["{BI}"],
            2: ["Built a {BI} dashboard tracking revenue and orders by sales channel for my capstone project.",
                "Created a {BI} visual report on {DOMAIN} customer purchasing behavior."],
            3: ["Built 5 {BI} dashboards for the sales team and board of directors, refreshed daily and used in weekly management meetings.",
                "Maintained {BI} reporting for 4 departments, used by managers to decide monthly purchasing."]},
    "DA6": {1: ["Requirements analysis, database design"],
            2: ["Drew an 8-entity ERD for a {DOMAIN} management system in the Systems Analysis and Design course.",
                "Interviewed {K} users to gather requirements for the team's inventory management system."],
            3: ["Designed a sales data system for {COMPANY} end to end: gathered requirements with the owner, designed the ERD, built the database and handed it over.",
                "Designed and deployed a student management database for a client, from requirements survey to operation."]},
    "DA7": {1: ["Python", "JavaScript"],
            2: ["Wrote a Python (Pandas) script that merges 30 Excel sales reports into one table.",
                "Wrote a Google Apps Script (JavaScript) to standardize customer names and phone numbers."],
            3: ["Developed a Python tool that collects and cleans product price data; source code public at github.com/{GH}/price-tracker.",
                "Wrote a small Python library that reads Excel reports and exports charts, published on GitHub (github.com/{GH}) with outside contributors."]},
    "DA8": {1: ["Interested in business management and operations."],
            2: ["ERP Systems course project: simulated the purchase-to-sale process on Odoo.",
                "Customer Relationship Management (CRM) course assignment on the {DOMAIN} customer care process."],
            3: ["Configured and operated Odoo (sales, inventory) for {COMPANY}, supporting staff in daily use.",
                "Administered customer data on the company's HubSpot CRM, managing permissions and periodic data cleaning."]},
    "DA9": {1: ["Good communication, teamwork"],
            2: ["Presented analysis results to the sales team and agreed on report metrics with the marketing team.",
                "Coordinated with the warehouse team to confirm figures before sending reports."],
            3: ["Presented weekly reports to the department head and board; ran 3 dashboard training sessions for {NUSER} staff.",
                "Regularly worked with clients, led meetings to finalize reporting requirements and trained end users."]},
}
BA_EN = {
    "BA1": {1: ["Requirements analysis (BA)"],
            2: ["Interviewed {K} users and wrote {M} user stories for a {DOMAIN} booking app in the Systems Analysis and Design course.",
                "Gathered requirements from a user group, listing features and acceptance criteria for a {DOMAIN} website."],
            3: ["Worked with {COMPANY} to gather requirements, wrote the BRD and SRS for a {DOMAIN} management system; managed the product backlog in Jira.",
                "Joined 3 software projects for real clients: analyzed requirements, wrote SRS documents, maintained a backlog of 100+ user stories."]},
    "BA2": {1: ["Draw.io, BPMN"],
            2: ["Modeled the ordering and delivery process in BPMN on Draw.io for a course project.",
                "Mapped the current (AS-IS) receiving process with a swimlane diagram for the team."],
            3: ["Designed a cross-department purchase approval process (sales, accounting, warehouse) and built the live workflow on Lark Approval.",
                "Built an approval workflow on {AUTO} and Lark Base for {COMPANY}, now used by {NUSER} employees."]},
    "BA3": {1: ["Documentation"],
            2: ["Wrote a 15-page user guide for the team's library management software.",
                "Wrote the use case specification for the payment module of the course project."],
            3: ["Wrote a set of 12 SOPs following the company standard template for the customer service team, used to train new hires.",
                "Wrote the handover document set (SRS, user guide, training material) when transferring the system to the client."]},
    "BA4": {1: ["Excel, Google Sheets"],
            2: ["Used Excel (PivotTable, XLOOKUP) to compile weekly sales figures for the sales team.",
                "Wrote basic SQL queries to list customers by region for a marketing campaign."],
            3: ["Analyzed {ROWS} order rows with SQL and Power BI, identified 3 loss-making product groups and recommended price changes adopted by the manager.",
                "Built a dashboard tracking order cancellation rate, analyzed root causes and proposed a new delivery policy."]},
    "BA5": {1: ["Problem solving"],
            2: ["Proposed removing duplicate data entry between warehouse and accounting in the shipping process.",
                "Identified the cause of late deliveries and proposed a new shift schedule."],
            3: ["Improved the return-order process, cutting handling time from {DAYS1} days to {DAYS2} days.",
                "Standardized data entry forms, reducing order data errors by {PCT}% after 2 months."]},
    "BA6": {1: ["Good communication"],
            2: ["Worked with pilot users, collecting and summarizing feedback for the development team.",
                "Contacted the project client to confirm requirements and the delivery schedule."],
            3: ["Worked directly with clients every week: handled change requests, assessed impact, supported deployment and trained users.",
                "Acted as the point of contact for 4 business clients, handling change requests and on-site deployment support."]},
    "BA8": {1: ["Eager to learn"],
            2: [],
            3: ["Taught myself Jira and Power BI in 3 weeks, then built a progress-tracking board for the intern team.",
                "Self-studied BPMN and Lark Base, then digitized the club's leave request process."]},
}
EN = {
    "bank": {"DA": DA_EN, "BA": BA_EN},
    "other_certs": ["TOEIC 650", "TOEIC 750", "IELTS 6.5", "MOS Word Certificate"],
    "filler": ["Supported daily data entry and document checks.", "Managed the fanpage and replied to customer messages.",
               "Attended weekly team meetings and updated task progress.", "Organized and archived department records.",
               "Prepared logistics for a product launch event.", "Helped colleagues prepare meeting materials.",
               "Took part in month-end stock counts with the warehouse team."],
    "filler_project": ["Split tasks and tracked progress for a 4-member team.",
                       "Wrote the final report and presented it to the lecturer.",
                       "Reviewed literature and similar products before building.",
                       "Tested features and fixed bugs before the final defense."],
    "part_time": [("Waiter", "Bien Dong Restaurant"), ("Math tutor", "Hoa Khanh Tutoring Center"),
                  ("Sales assistant", "May Fashion Store"), ("Content collaborator", "Da Nang Student News")],
    "clubs": ["IT Club", "Soft Skills Club", "Green Summer Volunteer Team", "Startup Club", "English Club"],
    "unis_it": ["University of Science and Technology – The University of Danang",
                "Vietnam-Korea University of Information and Communication Technology", "Duy Tan University",
                "FPT University Da Nang"],
    "unis_econ": ["University of Economics – The University of Danang", "Duy Tan University", "FPT University Da Nang"],
    "it_majors": ("Information Technology", "Computer Science", "Data Science"),
    "majors": {3: ["Information Technology", "Computer Science", "Information Systems"],
               2: ["Management Information Systems", "E-commerce", "Data Science", "Statistics"],
               0: ["Business Administration", "Accounting", "Marketing", "Finance and Banking", "English Language"]},
    "titles": {"DA": ["Data Analyst Intern", "Data Analyst", "Junior Data Analyst"],
               "BA": ["Business Analyst Intern", "Business Analyst (Intern)", "Junior Business Analyst"]},
    "objectives": {"DA": ["Seeking a data analyst internship to help businesses make data-driven decisions.",
                          "Aiming to become a data analyst within 2 years by learning from real projects.",
                          "Looking for an internship to sharpen my data processing and visualization skills."],
                   "BA": ["Aspiring Business Analyst who bridges users and the development team.",
                          "Seeking a business analysis internship to learn how to work with real clients.",
                          "Eager to develop process analysis and documentation skills in a professional setting."]},
    "roles": {"DA": ["Data Analyst Intern", "Data Collaborator", "Part-time Operations Assistant"],
              "BA": ["Business Analyst Intern", "BA Collaborator", "Part-time Operations Assistant"]},
    "course_project": "Course project: {DOMAIN} management system", "personal_project": "Personal project",
    "project_prefix": ("Course project", "Personal project"), "now": "present", "member": "Member of",
    "base_skill": "Microsoft Office", "major_label": "Major", "location": "Da Nang",
    "h": {"objective": "Career objective", "experience": "Experience", "experience_long": "Work experience and projects",
          "experience_2col": "Experience and projects", "education": "Education", "skills": "Skills",
          "certs": "Certifications", "activities": "Activities and self-learning"},
}
VI = {
    "bank": BANK, "other_certs": OTHER_CERTS, "filler": FILLER, "filler_project": FILLER_PROJECT,
    "part_time": PART_TIME, "clubs": CLUBS, "unis_it": UNIS_IT, "unis_econ": UNIS_ECON,
    "it_majors": ("Công nghệ thông tin", "Khoa học máy tính", "Khoa học dữ liệu"), "majors": MAJORS,
    "titles": TITLES, "objectives": OBJECTIVES,
    "roles": {"DA": ["Thực tập sinh Phân tích dữ liệu", "Cộng tác viên dữ liệu", "Nhân viên part-time vận hành"],
              "BA": ["Thực tập sinh Phân tích nghiệp vụ", "Cộng tác viên BA", "Nhân viên part-time vận hành"]},
    "course_project": "Đồ án môn học: Hệ thống quản lý {DOMAIN}", "personal_project": "Dự án cá nhân",
    "project_prefix": ("Đồ án", "Dự án"), "now": "nay", "member": "Thành viên",
    "base_skill": "Microsoft Office", "major_label": "Chuyên ngành", "location": "Đà Nẵng",
    "h": {"objective": "Mục tiêu nghề nghiệp", "experience": "Kinh nghiệm",
          "experience_long": "Kinh nghiệm làm việc và dự án", "experience_2col": "Kinh nghiệm và dự án",
          "education": "Học vấn", "skills": "Kỹ năng", "certs": "Chứng chỉ", "activities": "Hoạt động và tự học"},
}
LANGS = {"vi": VI, "en": EN}


def strip_accents(s):
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn")


class Gen:
    def __init__(self, seed):
        self.r = random.Random(seed)
        self.lang = "vi"

    def fill(self, text):
        slots = {**SLOTS, **SLOTS_EN} if self.lang == "en" else SLOTS
        return re.sub(r"\{([A-Z0-9]+)\}", lambda m: self.r.choice(slots[m.group(1)]), text)

    def levels(self, job, means):
        out = {}
        for (g, crits), mu in zip(GROUPS[job].items(), means):
            for c in crits:
                out[c] = max(0, min(3, round(mu + self.r.gauss(0, NOISE))))
        return out

    def profile(self, job, arche):
        name, means, _ = arche
        if means is None:  # lai: trộn hai nguyên mẫu khác nhau -> ứng viên nằm giữa hai cụm
            a, b = self.r.sample([x for x in ARCHETYPES if x[1] and x[0] != "toan_dien"], 2)
            means = tuple((x + y) / 2 for x, y in zip(a[1], b[1]))
            name = f"lai_{a[0]}+{b[0]}"
        return name, self.levels(job, means)


def build_cv(g: Gen, job: str, idx: int, arche_name: str, lv: dict, lang: str = "vi"):
    r, L = g.r, LANGS[lang]
    g.lang = lang
    full = f"{r.choice(SURNAMES)} {r.choice(MIDDLES)} {r.choice(GIVENS)}"
    bank = L["bank"][job]
    skills, bullets, certs, self_learn, objective_extra = [], [], [], [], []
    for c, level in lv.items():
        if c == "BA7" or level == 0:
            continue
        opts = bank[c]
        if c == "DA8":  # mức 1 là một câu bày tỏ quan tâm: đặt trong mục tiêu nghề nghiệp, không phải kỹ năng
            if level == 1:
                objective_extra.append(opts[1][0])
                continue
        else:
            skills.append(g.fill(r.choice(opts[1])))
        if level == 1:
            continue
        if c == "BA8":
            certs += r.sample(CERTS, 1 if level == 2 else r.choice([2, 3]))
            if level == 3:
                self_learn.append(g.fill(r.choice(opts[3])))
            continue
        if level >= 2:
            bullets.append((c, level, g.fill(r.choice(opts[level]))))
            if level == 3 and r.random() < 0.4:
                bullets.append((c, 2, g.fill(r.choice(opts[2]))))
    if job == "DA" and r.random() < 0.5:
        certs += r.sample(CERTS, r.choice([1, 2]))
    if r.random() < 0.6:
        certs.append(r.choice(L["other_certs"]))

    # Học vấn: BA7 theo mức dự kiến; mức 1 = ngành khác + chứng chỉ liên quan
    target = lv.get("BA7")
    if job == "BA":
        major = r.choice(L["majors"][3 if target == 3 else 2 if target == 2 else 0])
        if target == 1 and not any(REL_CERT.search(x) for x in certs):
            certs.append(r.choice(["Google Data Analytics Professional Certificate (Coursera)",
                                   "SQL for Data Analysis (Coursera)"]))
    else:
        major = r.choice(L["majors"][3] + L["majors"][2] * 2 + L["majors"][0][:1] + L["majors"][0][3:4])
    if job == "BA":  # đáp án BA7 tính đúng theo quy tắc tra bảng mà hệ thống dùng
        lvl_major = 3 if major in L["majors"][3] else 2 if major in L["majors"][2] else 0
        lv["BA7"] = lvl_major or (1 if any(REL_CERT.search(x) for x in certs) else 0)

    # Phân câu vào 1–3 mục kinh nghiệm/dự án; mức 3 ưu tiên nằm ở công việc thật tại công ty
    r.shuffle(bullets)
    strong = [b for b in bullets if b[1] == 3]
    weak = [b for b in bullets if b[1] < 3]
    entries = []
    year = r.choice([2025, 2026])
    if strong or (weak and r.random() < 0.5):
        role = r.choice(L["roles"][job])
        take = strong + weak[: r.randint(0, len(weak) // 2)]
        entries.append((f"{role} – {g.fill('{COMPANY}')}", f"0{r.randint(1, 6)}/{year} – {L['now']}", take))
        weak = [b for b in weak if b not in take]
    if weak:
        half = (len(weak) + 1) // 2 if len(weak) > 2 else len(weak)
        entries.append((g.fill(L["course_project"]), f"{year - 1}", weak[:half]))
        if weak[half:]:
            entries.append((L["personal_project"], f"{year - 1} – {year}", weak[half:]))
    if not entries or r.random() < 0.35 or arche_name == "moi_bat_dau":
        role, place = r.choice(L["part_time"])
        entries.append((f"{role} – {place}", f"{year - 2} – {year - 1}", []))
    lines = [(t, d, [b[2] for b in bs] + r.sample(L["filler_project"] if t.startswith(L["project_prefix"]) else L["filler"],
                                                  r.choice([0, 1, 1, 2]))) for t, d, bs in entries]

    info = {"name": full, "title": r.choice(L["titles"][job]), "L": L,
            "email": f"{strip_accents(full).lower().replace(' ', '.')}.gl{idx:02d}@example.com",
            "phone": f"0900 {r.randint(100, 999)} {r.randint(100, 999)}",
            "objective": " ".join([r.choice(L["objectives"][job])] + objective_extra),
            "edu": (r.choice(L["unis_it"] if major in L["it_majors"] else L["unis_econ"]), major, f"{year - 4} – {year}", f"{r.uniform(2.6, 3.7):.2f}/4.0"),
            "skills": list(dict.fromkeys(skills + [L["base_skill"]])), "certs": list(dict.fromkeys(certs)),
            "entries": lines, "activities": [], "self_learn": self_learn}
    if r.random() < 0.6:
        info["activities"].append(f"{L['member']} {r.choice(L['clubs'])} ({year - 3} – {year - 1})")
    return info


# ---------------------------------------------------------------------------
# Ba kiểu trình bày DOCX
# ---------------------------------------------------------------------------
def _base_doc():
    d = Document()
    st = d.styles["Normal"]
    st.font.name, st.font.size = "Arial", Pt(10.5)
    for s in d.sections:
        s.left_margin = s.right_margin = s.top_margin = s.bottom_margin = Pt(50)
    return d


def _heading(container, text, style):
    if style == "A":
        container.add_heading(text.upper(), level=2)
    else:
        p = container.add_paragraph()
        run = p.add_run(text.upper() if style == "B" else text)
        run.bold, run.font.size = True, Pt(12)
        run.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)


def _bullets(container, items):
    for it in items:
        container.add_paragraph(it, style="List Bullet")


def _section_experience(c, info, style, label):
    _heading(c, label, style)
    for title, dates, items in info["entries"]:
        p = c.add_paragraph()
        p.add_run(title).bold = True
        p.add_run(f"   ({dates})")
        _bullets(c, items)


def _section_edu(c, info, style):
    uni, major, years, gpa = info["edu"]
    _heading(c, info["L"]["h"]["education"], style)
    c.add_paragraph(f"{uni} ({years})")
    c.add_paragraph(f"{info['L']['major_label']}: {major} – GPA {gpa}")


def _section_skills(c, info, style, as_table=False):
    _heading(c, info["L"]["h"]["skills"], style)
    if as_table:
        t = c.add_table(rows=0, cols=2)
        t.style = "Table Grid"
        for i in range(0, len(info["skills"]), 2):
            row = t.add_row().cells
            for j, s in enumerate(info["skills"][i:i + 2]):
                row[j].text = s
    else:
        _bullets(c, info["skills"])


def _section_rest(c, info, style):
    if info["certs"]:
        _heading(c, info["L"]["h"]["certs"], style)
        _bullets(c, info["certs"])
    if info["activities"] or info["self_learn"]:
        _heading(c, info["L"]["h"]["activities"], style)
        _bullets(c, info["activities"] + info["self_learn"])


def write_docx(info, path, layout):
    d = _base_doc()
    head = d.add_paragraph()
    run = head.add_run(info["name"].upper())
    run.bold, run.font.size = True, Pt(18)
    h = info["L"]["h"]
    d.add_paragraph(f"{info['title']} | {info['email']} | {info['phone']} | {info['L']['location']}")
    if layout == "B":  # hai cột: trái học vấn, kỹ năng, chứng chỉ; phải mục tiêu, kinh nghiệm
        t = d.add_table(rows=1, cols=2)
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        left, right = t.rows[0].cells
        left.width, right.width = Pt(170), Pt(330)
        left.paragraphs[0].text = ""
        _section_edu(left, info, "B")
        _section_skills(left, info, "B")
        _section_rest(left, info, "B")
        right.paragraphs[0].text = ""
        _heading(right, h["objective"], "B")
        right.add_paragraph(info["objective"])
        _section_experience(right, info, "B", h["experience_2col"])
    else:
        _heading(d, h["objective"], layout)
        d.add_paragraph(info["objective"])
        if layout == "C":
            _section_edu(d, info, layout)
            _section_experience(d, info, layout, h["experience_long"])
            _section_skills(d, info, layout, as_table=True)
        else:
            _section_experience(d, info, layout, h["experience"])
            _section_edu(d, info, layout)
            _section_skills(d, info, layout)
        _section_rest(d, info, layout)
    d.save(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=50, help="số CV mỗi vị trí (bội của 50 giữ đúng tỉ lệ nguyên mẫu)")
    ap.add_argument("--out", default="CV")
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--en-ratio", type=float, default=0.2, help="tỉ lệ CV viết bằng tiếng Anh")
    args = ap.parse_args()
    out = Path(args.out) if Path(args.out).is_absolute() else ROOT / args.out
    for job in ("DA", "BA"):
        g = Gen(f"{args.seed}-{job}")
        folder = out / job
        folder.mkdir(parents=True, exist_ok=True)
        plan = [a for a in ARCHETYPES for _ in range(round(a[2] * args.n / 50))][: args.n]
        g.r.shuffle(plan)
        crit_ids = [c for cs in GROUPS[job].values() for c in cs]
        crit_ids = sorted(crit_ids, key=lambda c: int(c[2:]))
        rows = []
        en_ids = set(g.r.sample(range(1, len(plan) + 1), round(args.en_ratio * len(plan))))
        for i, arche in enumerate(plan, 1):
            name, lv = g.profile(job, arche)
            lang = "en" if i in en_ids else "vi"
            info = build_cv(g, job, i, name, lv, lang)
            fname = f"GL-{job}-{i:02d} - {info['name']}.docx"
            write_docx(info, folder / fname, g.r.choice("ABC"))
            groups = {k: round(sum(lv[c] for c in cs) / len(cs), 2) for k, cs in GROUPS[job].items()}
            rows.append({"file": Path(fname).stem, "ngon_ngu": lang, "nguyen_mau": name, **groups, **{c: lv[c] for c in crit_ids}})
        with open(folder / "_dap_an.csv", "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        print(f"{folder}: {len(rows)} CV")


if __name__ == "__main__":
    main()
