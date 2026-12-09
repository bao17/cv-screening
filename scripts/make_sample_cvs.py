"""Tạo 3 CV mẫu tổng hợp (người không có thật) để thử parser, không dùng API.

Mỗi CV cố ý chứa một tình huống khó:
- cv_001_da_strong.docx : DA mạnh nhưng viết bằng từ đồng nghĩa (PostgreSQL, Make, Looker Studio),
                          không có chữ "dashboard"; có bảng kỹ năng trong DOCX.
- cv_002_ba.pdf         : BA intern, PDF một cột, ngày tháng căn phải trên cùng dòng với chức danh.
- cv_003_da_2col.pdf    : DA yếu, PDF hai cột (cột trái kỹ năng, cột phải kinh nghiệm), có câu phủ định
                          về API và không có công cụ tích hợp dữ liệu (DA2 = 0, dự kiến bị gắn cờ).

Chạy: .venv\\Scripts\\python scripts\\make_sample_cvs.py
"""
from pathlib import Path

import pymupdf
from docx import Document
from docx.shared import Pt

OUT = Path(__file__).resolve().parent.parent / "data" / "samples"
FONT = "C:/Windows/Fonts/arial.ttf"
FONT_BOLD = "C:/Windows/Fonts/arialbd.ttf"


# ---------- CV 1: DOCX ----------
def make_cv1():
    d = Document()
    d.styles["Normal"].font.name = "Arial"
    d.styles["Normal"].font.size = Pt(10.5)
    d.add_heading("NGUYỄN VĂN AN", level=1)
    d.add_paragraph("Data Analyst | an.nguyen@example.com | 0900 000 001 | Đà Nẵng")

    d.add_heading("Mục tiêu nghề nghiệp", level=2)
    d.add_paragraph("Xây dựng hệ thống dữ liệu giúp doanh nghiệp vừa và nhỏ ra quyết định nhanh hơn.")

    d.add_heading("Kinh nghiệm làm việc", level=2)
    d.add_paragraph("Chuyên viên dữ liệu – Công ty TNHH Bán Lẻ Miền Trung (07/2024 – nay)")
    for b in [
        "Thiết kế lược đồ 14 bảng trên PostgreSQL cho hệ thống quản lý đơn hàng, viết truy vấn dùng window function để tính doanh thu lũy kế theo cửa hàng.",
        "Dựng 6 kịch bản trên Make đồng bộ đơn hàng từ website Haravan và CRM về kho dữ liệu, chạy mỗi giờ, có cảnh báo khi lỗi.",
        "Gọi REST API của Haravan và Google Sheets bằng Python (thư viện requests), xử lý phân trang và token hết hạn.",
        "Làm báo cáo trực quan trên Looker Studio cho ban giám đốc, cập nhật hằng ngày, dùng trong họp giao ban.",
    ]:
        d.add_paragraph(b, style="List Bullet")

    d.add_paragraph("Thực tập sinh phân tích dữ liệu – Công ty CP Logistics Sông Hàn (01/2024 – 06/2024)")
    for b in [
        "Làm sạch 2,3 triệu dòng dữ liệu vận đơn bằng BigQuery, chuẩn hóa mã tỉnh thành.",
        "Trình bày kết quả phân tích tỷ lệ giao trễ cho trưởng phòng vận hành mỗi tuần.",
    ]:
        d.add_paragraph(b, style="List Bullet")

    d.add_heading("Kỹ năng", level=2)
    t = d.add_table(rows=4, cols=2)
    for i, (k, v) in enumerate([
        ("Cơ sở dữ liệu", "PostgreSQL, MySQL, BigQuery"),
        ("Tự động hóa", "Make, Zapier"),
        ("Lập trình", "Python (pandas, requests), Apps Script"),
        ("Trực quan hóa", "Looker Studio, Power BI"),
    ]):
        t.cell(i, 0).text, t.cell(i, 1).text = k, v

    d.add_heading("Học vấn", level=2)
    d.add_paragraph("Cử nhân Hệ thống thông tin quản lý – Trường Đại học Kinh tế, ĐH Đà Nẵng (2020 – 2024)")
    d.save(OUT / "cv_001_da_strong.docx")


# ---------- Tiện ích vẽ PDF ----------
class PdfWriter:
    def __init__(self, page):
        self.page = page
        page.insert_font(fontname="R", fontfile=FONT)
        page.insert_font(fontname="B", fontfile=FONT_BOLD)
        self.fonts = {"R": pymupdf.Font(fontfile=FONT), "B": pymupdf.Font(fontfile=FONT_BOLD)}

    def block(self, x0, x1, y, text, bold=False, size=10, gap=3):
        """Viết một đoạn tự xuống dòng trong khoảng [x0, x1], trả về y mới."""
        fn = "B" if bold else "R"
        words, line = text.split(), ""
        lines = []
        for w in words:
            trial = f"{line} {w}".strip()
            if self.fonts[fn].text_length(trial, fontsize=size) <= x1 - x0:
                line = trial
            else:
                lines.append(line)
                line = w
        lines.append(line)
        for ln in lines:
            y += size + 2
            self.page.insert_text((x0, y), ln, fontname=fn, fontsize=size)
        return y + gap

    def right(self, x1, y, text, size=10):
        """Viết chữ căn phải tại dòng y (dùng cho ngày tháng)."""
        w = self.fonts["R"].text_length(text, fontsize=size)
        self.page.insert_text((x1 - w, y), text, fontname="R", fontsize=size)


def save_pdf(doc, name):
    doc.subset_fonts()  # chỉ nhúng các ký tự đã dùng, file nhỏ hơn nhiều
    doc.save(OUT / name, garbage=4, deflate=True)


# ---------- CV 2: PDF một cột ----------
def make_cv2():
    doc = pymupdf.open()
    page = doc.new_page()  # A4: 595 x 842
    p = PdfWriter(page)
    L, R = 50, 545
    y = p.block(L, R, 40, "TRẦN THỊ BÌNH", bold=True, size=16)
    y = p.block(L, R, y, "Business Analyst Intern | binh.tran@example.com | 0900 000 002")

    y = p.block(L, R, y + 6, "HỌC VẤN", bold=True, size=11)
    y = p.block(L, R, y, "Sinh viên năm 4, ngành Thương mại điện tử – Trường Đại học Kinh tế, ĐH Đà Nẵng (2022 – 2026)")

    y = p.block(L, R, y + 6, "KINH NGHIỆM", bold=True, size=11)
    y_title = y
    y = p.block(L, 400, y, "Thực tập sinh phân tích nghiệp vụ – Công ty Phần mềm Hải Châu", bold=True)
    p.right(R, y_title + 12, "03/2025 – 08/2025")
    for b in [
        "• Phỏng vấn 8 trưởng bộ phận để khảo sát quy trình mua hàng, viết 25 user story cho phân hệ đề xuất mua.",
        "• Vẽ sơ đồ swimlane BPMN cho quy trình phê duyệt chi phí liên phòng ban trên draw.io.",
        "• Soạn bộ SOP và tài liệu hướng dẫn sử dụng, bàn giao cho đội phát triển và đội dữ liệu.",
        "• Đề xuất gộp hai bước duyệt trùng lặp, giảm thời gian duyệt từ 3 ngày xuống 1 ngày.",
        "• Tổng hợp phản hồi của người dùng trong giai đoạn UAT và cập nhật yêu cầu thay đổi.",
    ]:
        y = p.block(L + 10, R, y, b)

    y = p.block(L, R, y + 6, "DỰ ÁN HỌC TẬP", bold=True, size=11)
    y = p.block(L, R, y, "Phân tích doanh số cửa hàng thời trang: dùng Excel (pivot table, XLOOKUP) và SQL cơ bản "
                         "để tìm nhóm sản phẩm bán chậm, đề xuất giảm tồn kho 15%.")

    y = p.block(L, R, y + 6, "KỸ NĂNG VÀ CHỨNG CHỈ", bold=True, size=11)
    y = p.block(L, R, y, "Excel, Google Sheets, SQL cơ bản, draw.io, Lark Base. Chứng chỉ Google Data Analytics (Coursera, 2024).")
    save_pdf(doc, "cv_002_ba.pdf")


# ---------- CV 3: PDF hai cột ----------
def make_cv3():
    doc = pymupdf.open()
    page = doc.new_page()
    p = PdfWriter(page)
    # Tiêu đề trải ngang trang
    y = p.block(40, 555, 40, "LÊ MINH CHÂU", bold=True, size=16)
    y = p.block(40, 555, y, "Ứng tuyển: Data Analyst")
    top = y + 8
    # Cột trái: 40–190
    yl = p.block(40, 190, top, "LIÊN HỆ", bold=True, size=11)
    yl = p.block(40, 190, yl, "chau.le@example.com")
    yl = p.block(40, 190, yl, "0900 000 003")
    yl = p.block(40, 190, yl + 6, "KỸ NĂNG", bold=True, size=11)
    yl = p.block(40, 190, yl, "SQL, Excel, Power BI, Python cơ bản")
    yl = p.block(40, 190, yl + 6, "HỌC VẤN", bold=True, size=11)
    yl = p.block(40, 190, yl, "Cử nhân Quản trị kinh doanh, Trường Đại học Duy Tân (2019 – 2023)")
    # Cột phải: 215–555
    yr = p.block(215, 555, top, "KINH NGHIỆM", bold=True, size=11)
    yr = p.block(215, 555, yr, "Nhân viên kinh doanh – Công ty Thương mại Ngũ Hành Sơn (2023 – nay)", bold=True)
    for b in [
        "Theo dõi doanh số khu vực trên Excel và gửi báo cáo tuần cho trưởng phòng.",
        "Xây dựng một báo cáo Power BI về doanh thu theo kênh bán hàng.",
        "Chưa có kinh nghiệm làm việc với API, đang tự học qua khóa học trực tuyến.",
    ]:
        yr = p.block(215, 555, yr, b)
    yr = p.block(215, 555, yr + 6, "DỰ ÁN CÁ NHÂN", bold=True, size=11)
    yr = p.block(215, 555, yr, "Phân tích bộ dữ liệu bán hàng mẫu trên Kaggle bằng Python (pandas) và vẽ biểu đồ.")
    save_pdf(doc, "cv_003_da_2col.pdf")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    make_cv1()
    make_cv2()
    make_cv3()
    for f in sorted(OUT.iterdir()):
        print(f.name, f.stat().st_size, "bytes")
