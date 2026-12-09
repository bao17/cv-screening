"""Tạo file workflow n8n (n8n/workflows/cv-screening.json) để import vào n8n.

Luồng:
  Nhận email (IMAP) -> Đọc email (bỏ qua người gửi tự động) -> Triage Agent (/triage)
    -> sàng lọc : gắn lại file CV -> Gọi API /screen
    -> báo HR   : email mập mờ, hỏi về tuyển dụng, thiếu CV, vị trí chưa có rubric
    -> bỏ qua   : không liên quan (không có nhánh nào nhận)
  /screen -> trạng thái:
       - có email nháp        -> Chuẩn bị email
       - sát ngưỡng / gắn cờ  -> HR chọn kết quả -> API /feedback -> Chuẩn bị email
       - cần xem tay          -> báo HR
  Chuẩn bị email -> loại email:
       - mời phỏng vấn -> HR nhập thời gian (hoặc KHÔNG) -> gửi thư mời
       - từ chối       -> HR bấm duyệt                  -> gửi thư từ chối
  API lỗi -> báo HR.
  Lark (tắt sẵn, bật bằng --lark-*): sau khi chấm -> ghi Hồ sơ, 9 dòng Điểm tiêu chí, Nhật ký, gửi thẻ báo HR;
  sau khi HR quyết định -> tìm hồ sơ theo mã, cập nhật trạng thái, ghi Nhật ký; email cần xem -> nhắn HR.
  Workflow phụ n8n/workflows/lark-setup.json: chạy một lần để tạo 3 bảng trong Base trống.

Phiên bản node lấy theo n8n 2.43.7 (tra trong container 18/10/2026). Không có credential nào trong file:
sau khi import, chọn credential IMAP, SMTP và Header Auth cho từng node (xem docs/huong-dan-n8n.md).

Chạy: .venv\\Scripts\\python scripts\\build_n8n_workflow.py
"""
import json
import re
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.lark import SCHEMA, T_CRITERIA, T_LOG, T_POS_CRITERIA, T_POSITION, T_PROFILE, table_body  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "n8n" / "workflows" / "cv-screening.json"
SETUP_OUT = OUT.with_name("lark-setup.json")
API = "http://host.docker.internal:8000"
SPLIT = "Đọc email và file đính kèm"
TRIAGE = "Phân loại email (Triage Agent)"
ATTACH = "Gắn lại file CV"
PREP = "Chuẩn bị email"
SCREEN = "Gọi API sàng lọc"
EMAIL = f"$('{SPLIT}').item.json"  # dữ liệu email gốc, dùng trong biểu thức của các node sau

nodes, connections = [], {}


def node(name, type_, version, params, x, y, **extra):
    nodes.append({"parameters": params, "id": str(uuid.uuid4()), "name": name, "type": f"n8n-nodes-base.{type_}",
                  "typeVersion": version, "position": [x, y], **extra})


def link(src, dst, out=0):
    outs = connections.setdefault(src, {"main": []})["main"]
    while len(outs) <= out:
        outs.append([])
    outs[out].append({"node": dst, "type": "main", "index": 0})


def cond(left, op_type, operation, right=None):
    c = {"id": str(uuid.uuid4()), "leftValue": left, "operator": {"type": op_type, "operation": operation}}
    if right is None:
        c["rightValue"] = ""
        c["operator"]["singleValue"] = True
    else:
        c["rightValue"] = right
    return {"options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
            "conditions": [c], "combinator": "and"}


def if_node(name, left, x, y):
    node(name, "if", 2.3, {"conditions": cond(left, "boolean", "true"), "options": {}}, x, y)


def switch_node(name, left, cases, x, y):
    rules = [{"conditions": cond(left, "string", "equals", value), "renameOutput": True, "outputKey": label}
             for value, label in cases]
    node(name, "switch", 3.4, {"rules": {"values": rules}, "options": {}}, x, y)


def send_email(name, to, subject, text, x, y, html=None, files=None):
    """html: gửi cả HTML lẫn chữ thường (ứng dụng mail không hiển thị HTML thì dùng chữ); files: tên binary đính kèm."""
    params = {"fromEmail": f"={{{{ $('{SPLIT}').item.json.from_email }}}}", "toEmail": to, "subject": subject,
              "emailFormat": "both" if html else "text", "text": text, "options": {"appendAttribution": False}}
    if html:
        params["html"] = html
    if files:
        params["options"]["fileAttachments"] = files
    node(name, "emailSend", 2.1, params, x, y)


def ask_hr(name, subject, message, response, x, y, approve=None, disapprove=None):
    params = {"operation": "sendAndWait", "fromEmail": f"={{{{ $('{SPLIT}').item.json.from_email }}}}",
              "toEmail": f"={{{{ $('{SPLIT}').item.json.hr_email }}}}", "subject": subject, "message": message,
              "responseType": response, "options": {"appendAttribution": False}}
    if response == "approval":
        params["approvalOptions"] = {"values": {"approvalType": "double", "approveLabel": approve,
                                                "disapproveLabel": disapprove}}
    else:
        params["options"].update({"messageButtonLabel": "Trả lời", "responseFormTitle": "Thời gian phỏng vấn"})
    node(name, "emailSend", 2.1, params, x, y)


def api_call(name, path, x, y, multipart=False, json_body=None, **extra):
    params = {"method": "POST", "url": f"{API}{path}", "authentication": "genericCredentialType",
              # 300 giây: CV dạng ảnh đọc bằng LLM thị giác cộng chấm điểm và chấm lại có thể quá 3 phút
              "genericAuthType": "httpHeaderAuth", "sendBody": True, "options": {"timeout": 300000}}
    if multipart:
        params.update({"contentType": "multipart-form-data", "bodyParameters": {"parameters": [
            {"parameterType": "formBinaryData", "name": "file", "inputDataFieldName": "cv"},
            {"name": "position", "value": "={{ $json.position }}"}]}})
    else:
        params.update({"specifyBody": "json", "jsonBody": json_body})
    node(name, "httpRequest", 4.5, params, x, y, **extra)


# ---------------------------------------------------------------------------
# Lark (node cộng đồng n8n-nodes-lark-global). Tạo sẵn ở trạng thái TẮT; localize() bật lên khi có
# app_token của Base, mã các bảng và người nhận thông báo. Lỗi ở Lark không làm dừng việc chấm và gửi thư.
# ---------------------------------------------------------------------------
LARK_TYPE = "n8n-nodes-lark-global.lark"
LARK_PH = {"app": "LARK_APP_TOKEN", T_PROFILE: "LARK_TABLE_HO_SO", T_CRITERIA: "LARK_TABLE_DIEM",
           T_LOG: "LARK_TABLE_NHAT_KY", "receiver": "LARK_NGUOI_NHAN", "domain": "LARK_TEN_MIEN",
           "receiver_kind": "LARK_KIEU_NGUOI_NHAN", "pending_view": "LARK_VIEW_CHO_HR",
           T_POSITION: "LARK_TABLE_VI_TRI", T_POS_CRITERIA: "LARK_TABLE_TIEU_CHI_VI_TRI"}
POSITIONS_OUT = Path(__file__).resolve().parent.parent / "n8n" / "workflows" / "positions.json"


def rl(value):
    """Tham số kiểu resourceLocator của node Lark, nhập thẳng mã (mode id)."""
    return {"__rl": True, "mode": "id", "value": value}


def lark_node(name, params, x, y, once=False):
    """once=True: chỉ chạy một lần dù node trước trả nhiều dòng (ghi 9 dòng điểm trả ra 9 item;
    thiếu cờ này thì Nhật ký và thẻ báo HR bị lặp 9 lần, gặp khi chạy thật 07/11/2026)."""
    nodes.append({"parameters": {"authentication": "larkApi", **params}, "id": str(uuid.uuid4()), "name": name,
                  "type": LARK_TYPE, "typeVersion": 1, "position": [x, y], "disabled": True,
                  "onError": "continueRegularOutput", **({"executeOnce": True} if once else {})})


def lark_base(name, operation, table, body, x, y, once=False, **extra):
    lark_node(name, {"resource": "base", "operation": operation, "app_token": rl(LARK_PH["app"]),
                     "table_id": rl(LARK_PH[table]), "body": body, "options": {}, **extra}, x, y, once)


def lark_message(name, msg_type, content, x, y, once=False):
    lark_node(name, {"resource": "message", "operation": "send", "receive_id_type": "email",
                     "receive_id": rl(LARK_PH["receiver"]), "msg_type": msg_type, "content": content,
                     "options": {}}, x, y, once)


def build_setup() -> dict:
    """Workflow chạy MỘT lần: tạo 3 bảng (đủ trường, đúng kiểu) trong Base trống. Bảng Điểm tiêu chí và Nhật ký
    có trường liên kết tới bảng Hồ sơ nên tạo sau và lấy table_id của bảng Hồ sơ vừa tạo."""
    first = "Tạo bảng " + T_PROFILE
    steps = [(first, json.dumps(table_body(T_PROFILE), ensure_ascii=False))]
    for t in (T_CRITERIA, T_LOG):
        # Biểu thức n8n kết thúc bằng "}}", nên tách mọi "}}" trong JSON thành "} }" (JSON vẫn hợp lệ)
        body = re.sub(r"}(?=})", "} ", json.dumps(table_body(t, "__HO_SO__"), ensure_ascii=False))
        steps.append(("Tạo bảng " + t, f"={{{{ JSON.stringify({body}).replaceAll('__HO_SO__', "
                                        f"$('{first}').item.json.table_id) }}}}"))
    wf_nodes = [{"parameters": {}, "id": str(uuid.uuid4()), "name": "Bấm để tạo bảng", "position": [0, 0],
                 "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1}]
    conns, prev = {}, "Bấm để tạo bảng"
    for i, (name, body) in enumerate(steps, 1):
        wf_nodes.append({"parameters": {"authentication": "larkApi", "resource": "base", "operation": "createTable",
                                        "app_token": rl(LARK_PH["app"]), "body": body},
                         "id": str(uuid.uuid4()), "name": name, "type": LARK_TYPE, "typeVersion": 1,
                         "position": [220 * i, 0]})
        conns[prev] = {"main": [[{"node": name, "type": "main", "index": 0}]]}
        prev = name
    summary = ("return [{ json: { " + ", ".join(
        f"'{t}': $('Tạo bảng {t}').first().json.table_id" for t in (T_PROFILE, T_CRITERIA, T_LOG))
        + " } }];")
    wf_nodes.append({"parameters": {"jsCode": "// Mã các bảng vừa tạo: dùng cho tham số --lark-tables\n" + summary},
                     "id": str(uuid.uuid4()), "name": "Mã các bảng", "type": "n8n-nodes-base.code", "typeVersion": 2,
                     "position": [220 * (len(steps) + 1), 0]})
    conns[prev] = {"main": [[{"node": "Mã các bảng", "type": "main", "index": 0}]]}
    return {"name": "Lark: thiết lập Base tuyển dụng (chạy một lần)", "nodes": wf_nodes, "connections": conns,
            "settings": {"executionOrder": "v1"}, "pinData": {}, "active": False}


SPLIT_CODE = r"""// ===== CẤU HÌNH: sửa 2 dòng này =====
const HR_EMAIL = 'HR_NHAN_EMAIL_DUYET@example.com';   // email HR nhận email duyệt
const FROM_EMAIL = 'GMAIL_DU_AN@gmail.com';           // Gmail dự án, trùng tài khoản trong credential SMTP
// =====================================
// Người gửi tự động (no-reply, thông báo hệ thống) bị BỎ QUA im lặng, không gọi API.
// Mọi email còn lại chuyển sang Triage Agent (/triage) quyết định: sàng lọc, báo HR hay bỏ qua.
// Tiêu đề theo JD của Yspace: "[Vị trí] – [Họ tên]"; tên trong tiêu đề chỉ dùng để chào ứng viên và để API che tên.
const AUTOMATED = /(no-?reply|mailer-daemon|postmaster|notifications?@|@accounts\.google\.com|@google\.com$)/i;
const strip = h => String(h || '').replace(/<style[\s\S]*?<\/style>/gi, ' ').replace(/<[^>]+>/g, ' ')
  .replace(/&nbsp;/g, ' ').replace(/\s+/g, ' ').trim();
const out = [];
for (const item of $input.all()) {
  const subject = item.json.subject || '';
  const from = (item.json.from && item.json.from.value && item.json.from.value[0]) || {};
  if (AUTOMATED.test(from.address || '')) continue;
  const parts = subject.split(/\s+[–—-]\s+/);
  const subjectName = parts.length >= 2 ? parts[1].replace(/[\[\]]/g, '').trim() : '';
  const bin = item.binary || {};
  const files = Object.keys(bin).map(k => bin[k].fileName || '').filter(Boolean);
  const key = Object.keys(bin).find(k => /\.(pdf|docx)$/i.test(bin[k].fileName || ''));
  out.push({
    json: { subject, body: (item.json.text || strip(item.json.html)).slice(0, 4000), attachments: files,
            names: [from.name || '', subjectName].filter(Boolean),
            candidate_name: subjectName || from.name || '', candidate_email: from.address || '',
            greet_name: subjectName,  // chỉ chào bằng tên khi tên nằm trong tiêu đề đúng mẫu (tên hiển thị Gmail hay là biệt danh)
            hr_email: HR_EMAIL, from_email: FROM_EMAIL },
    binary: key ? { cv: bin[key] } : {},
  });
}
return out;"""

ATTACH_CODE = r"""// Node HTTP không mang theo file: lấy lại file CV và thông tin email từ node đọc email.
// Vị trí lấy theo quyết định của Triage Agent (đúng cả khi ứng viên viết sai mẫu tiêu đề).
const src = $('__SPLIT__').item;
return { json: { ...src.json, position: $json.job_id, triage: { reason: $json.reason, method: $json.method } },
         binary: src.binary };""".replace("__SPLIT__", SPLIT)

# Họ tên ứng viên để hiển thị: tên đọc được trong CV (src/candidate.py, API trả ở lark.record) đáng tin hơn tên hiển
# thị Gmail (hay là biệt danh); CV không có tên dạng chữ thì dùng tên trong tiêu đề email hoặc tên người gửi.
NAME_JS = ("((($('__SCREEN__').item.json.lark || {}).record || {})['Ứng viên'] || "
           "$('__SPLIT__').item.json.candidate_name)").replace("__SCREEN__", "Gọi API sàng lọc")



PREP_CODE = r"""// Gom dữ liệu cho cả hai nhánh (có email nháp ngay, hoặc sau khi HR quyết định) và dựng email duyệt HTML cho HR.
// Nội dung tóm tắt (điểm, điểm mạnh, giải thích, bản nháp thư) do API dựng sẵn ở hr_html.
const c = $('__SPLIT__').item.json;
const cvName = (($('__SCREEN__').item.json.lark || {}).record || {})['Ứng viên'] || '';  // họ tên đọc từ CV
const nm = cvName || c.candidate_name;
const r = $json;
const esc = s => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\n/g, '<br>');
const p = 'font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#1F2A3D';
const head = `<p style="${p}">Ứng viên: <b>${esc(nm)}</b> (${esc(c.candidate_email)})</p>`;
const ask = r.outcome === 'pass'
  ? `<p style="${p};background:#D9EDFE;border-radius:8px;padding:10px 14px"><b>Nhập thời gian phỏng vấn</b> `
    + '(ví dụ: 9h00 thứ Hai 27/10/2026) để gửi thư mời. Hệ thống tự gắn lịch và bản đồ vào thư. Nhập KHÔNG để hủy.</p>'
  : `<p style="${p};background:#F1EFE8;border-radius:8px;padding:10px 14px">Bấm <b>Gửi email</b> để gửi thư từ chối, `
    + 'hoặc <b>Không gửi</b> để hủy.</p>';
// Bản cho tin nhắn duyệt trên Lark (markdown). Node Lark mã hóa < > & " ' nên đổi sang ký tự tương đương.
const md = s => String(s || '').replace(/"/g, '“').replace(/'/g, '’').replace(/&/g, '＆').replace(/</g, '‹').replace(/>/g, '›');
const askMd = r.outcome === 'pass'
  ? '👉 Bấm **Duyệt thư mời** để mở form: chọn **Gửi thư mời** và nhập thời gian phỏng vấn (ví dụ: 9h00 thứ Hai '
    + '27/10/2026), hoặc chọn **Không gửi** để hủy thư. Hệ thống tự gắn lịch và bản đồ vào thư.'
  : '👉 Bấm **Gửi email** để gửi thư từ chối, hoặc **Không gửi** để hủy.';
const hr_md = `**Ứng viên:** ${md(nm)} (${md(c.candidate_email)})\n**Vị trí:** ${md(r.job_id)} · `
  + `**Mã hồ sơ:** ${md(r.cv_id)}\n\n**Bản nháp thư gửi ứng viên**\n**Tiêu đề:** ${md(r.email.subject)}\n\n`
  + md(r.email.body) + '\n\n' + askMd;
return { json: { to: c.candidate_email, name: cvName || c.greet_name || '', outcome: r.outcome, subject: r.email.subject,
                 cv_id: r.cv_id, job_id: r.job_id, hr_message: head + (r.hr_html || esc(r.hr_summary)) + ask,
                 hr_md } };""".replace("__SPLIT__", SPLIT).replace("__SCREEN__", SCREEN)

ICS_CODE = r"""// Thư mời: gắn file lịch .ics (API trả base64) làm tệp đính kèm "ics" cho node gửi email.
const r = $json;
const item = { json: r };
if (r.ics_b64) item.binary = { ics: { data: r.ics_b64, mimeType: 'text/calendar', fileName: 'lich-phong-van.ics',
                                      fileExtension: 'ics' } };
return item;"""


def build():
    node("Nhận email ứng tuyển", "emailReadImap", 2.2,
         {"mailbox": "INBOX", "postProcessAction": "read", "format": "resolved",
          # Không đặt forceReconnect: n8n 2.43 tự giám sát và nối lại kết nối IMAP. Ngày 30/11/2026, lần nối lại bắt buộc
          # (mỗi 5 phút) rơi đúng lúc mạng mất DNS vài chục giây -> trigger bị tắt hẳn, không đọc thư nữa.
          "options": {"customEmailConfig": "[\"UNSEEN\"]"}}, 0, 300)
    node(SPLIT, "code", 2, {"jsCode": SPLIT_CODE}, 220, 300)
    api_call(TRIAGE, "/triage", 440, 300, onError="continueErrorOutput",
             json_body="={{ JSON.stringify({ subject: $json.subject, body: $json.body, attachments: $json.attachments,"
                       " names: $json.names }) }}")
    switch_node("Hướng xử lý", "={{ $json.action }}", [("screen", "Sàng lọc"), ("notify_hr", "Báo HR")], 660, 300)
    node(ATTACH, "code", 2, {"jsCode": ATTACH_CODE, "mode": "runOnceForEachItem"}, 880, 200)
    # Thư cảm ơn tự động: gửi ngay khi Triage xác định là hồ sơ ứng tuyển, TRƯỚC khi chấm (nhánh nằm phía trên nên
    # n8n chạy trước nhánh chấm). Không gọi LLM, HR không cần duyệt; lỗi ở đây không làm dừng việc chấm.
    api_call("Soạn thư cảm ơn", "/ack-email", 880, 40, onError="continueErrorOutput",
             json_body="={{ JSON.stringify({ job_id: $json.job_id, name: $('" + SPLIT + "').item.json.greet_name }) }}")
    send_email("Gửi thư cảm ơn", f"={{{{ $('{SPLIT}').item.json.candidate_email }}}}", "={{ $json.subject }}",
               "={{ $json.text }}", 1100, 40, html="={{ $json.html }}")
    nodes[-1]["onError"] = "continueRegularOutput"
    api_call(SCREEN, "/screen", 1100, 200, multipart=True, onError="continueErrorOutput")
    switch_node("Kết quả sàng lọc", "={{ $json.status }}",
                [("draft_waiting_hr", "Có email nháp"), ("waiting_hr_decision", "HR quyết định"),
                 ("manual_review", "Cần xem tay")], 1340, 180)
    ask_hr("HR chọn kết quả", "={{ '[Cần quyết định] ' + " + EMAIL + ".subject }}",
           "={{ '<p style=\"font-family:Segoe UI,Arial,sans-serif;font-size:14px;background:#FAEEDA;border-radius:8px;"
           "padding:10px 14px\">Hệ thống chưa đủ chắc chắn để đề xuất. Vui lòng xem tóm tắt và chọn kết quả.</p>' + "
           "($json.hr_html || $json.hr_summary) }}", "approval", 1580, 180, approve="Mời phỏng vấn", disapprove="Từ chối")
    api_call("Soạn email theo quyết định", "/feedback", 1800, 180,
             json_body="={{ JSON.stringify({ cv_id: $('" + SCREEN + "').item.json.cv_id, job_id: $('" + SCREEN
                       + "').item.json.job_id, outcome: $json.data.approved ? 'pass' : 'reject', mode: 'llm' }) }}")
    node(PREP, "code", 2, {"jsCode": PREP_CODE, "mode": "runOnceForEachItem"}, 2020, 60)
    switch_node("Loại email", "={{ $json.outcome }}", [("pass", "Mời phỏng vấn"), ("reject", "Từ chối")], 2240, 60)
    ask_hr("HR duyệt thư mời", "={{ '[Duyệt thư mời] ' + $json.subject }}", "={{ $json.hr_message }}",
           "freeText", 2460, -40)
    if_node("HR đã nhập thời gian?",
            "={{ !!($json.data.text || '').trim() && !/^kh[oô]ng$/i.test(($json.data.text || '').trim()) }}",
            2680, -40)
    # Thư gửi ứng viên: API dựng HTML theo nhận diện Yspace từ bản nháp HR đã duyệt (thư mời kèm lịch, bản đồ)
    prep = f"$('{PREP}').item.json"
    render = lambda interview: ("={{ JSON.stringify({ cv_id: " + prep + ".cv_id, job_id: " + prep + ".job_id, name: "
                                + prep + ".name, interview: " + interview + " }) }}")
    api_call("Soạn thư mời (HTML)", "/render-email", 2900, -40, onError="continueErrorOutput",
             json_body=render("$json.data.text.trim()"))
    node("Gắn file lịch", "code", 2, {"jsCode": ICS_CODE, "mode": "runOnceForEachItem"}, 3120, -40)
    send_email("Gửi thư mời", f"={{{{ {prep}.to }}}}", "={{ $json.subject }}", "={{ $json.text }}", 3340, -40,
               html="={{ $json.html }}", files="ics")
    ask_hr("HR duyệt thư từ chối", "={{ '[Duyệt thư từ chối] ' + $json.subject }}", "={{ $json.hr_message }}",
           "approval", 2460, 160, approve="Gửi email", disapprove="Không gửi")
    if_node("HR đồng ý gửi?", "={{ $json.data.approved }}", 2680, 160)
    api_call("Soạn thư từ chối (HTML)", "/render-email", 2900, 160, onError="continueErrorOutput",
             json_body=render("''"))
    send_email("Gửi thư từ chối", f"={{{{ {prep}.to }}}}", "={{ $json.subject }}", "={{ $json.text }}", 3120, 160,
               html="={{ $json.html }}")
    # Email báo HR: HTML do API dựng; tên, email người gửi chỉ có trong n8n nên thay vào chỗ __NGUOI_GUI__
    who = EMAIL + ".candidate_name + ' – ' + " + EMAIL + ".candidate_email"
    sender = "' + " + EMAIL + ".candidate_name + ' <' + " + EMAIL + ".candidate_email + '>"
    send_email("Báo HR: cần xem tay", "={{ " + EMAIL + ".hr_email }}",
               "={{ '[Cần xem tay] ' + " + EMAIL + ".subject }}",
               "={{ $json.hr_summary + '\\n\\nỨng viên: " + sender + "' }}", 1580, 380,
               html="={{ ($json.notice_html || '').replace('__NGUOI_GUI__', " + who + ") }}")
    send_email("Báo HR: cần xem email", "={{ " + EMAIL + ".hr_email }}",
               "={{ '[' + $json.label + '] ' + " + EMAIL + ".subject }}",
               "={{ 'Hệ thống phân loại email này là: ' + $json.label + '.\\nLý do: ' + $json.reason"
               " + '\\n\\nNgười gửi: " + sender + "'"
               " + '\\nTệp đính kèm: ' + (" + EMAIL + ".attachments.join(', ') || 'không có')"
               " + '\\n\\n--- Nội dung email ---\\n' + " + EMAIL + ".body }}", 880, 420,
               html="={{ ($json.notice_html || '').replace('__NGUOI_GUI__', " + who + ") }}")
    send_email("Báo HR: lỗi API", "={{ " + EMAIL + ".hr_email }}",
               "={{ '[Lỗi sàng lọc] ' + " + EMAIL + ".subject }}",
               # Chỉ nêu thông báo lỗi và mã HTTP: JSON.stringify($json.error) có cả tiêu đề request, trong đó có
               # X-API-Key (gặp khi chạy thật 09/11/2026). Chi tiết lỗi xem ở cửa sổ uvicorn.
               "={{ 'API phân loại hoặc sàng lọc báo lỗi (có thể API chưa chạy, xử lý quá lâu, vị trí chưa có "
               "rubric hoặc file không đọc được).\\n\\nLỗi: ' + (($json.error && $json.error.message) || 'không rõ')"
               " + (($json.error && $json.error.status) ? ' (HTTP ' + $json.error.status + ')' : '')"
               " + '\\nChi tiết: xem cửa sổ chạy API (uvicorn) trên máy chủ.' }}", 1340, 560)

    link("Nhận email ứng tuyển", SPLIT)
    link(SPLIT, TRIAGE)
    link(TRIAGE, "Hướng xử lý", 0)
    link(TRIAGE, "Báo HR: lỗi API", 1)
    link("Hướng xử lý", "Soạn thư cảm ơn", 0)
    link("Soạn thư cảm ơn", "Gửi thư cảm ơn", 0)
    link("Hướng xử lý", ATTACH, 0)
    link("Hướng xử lý", "Báo HR: cần xem email", 1)
    link(ATTACH, SCREEN)
    link(SCREEN, "Kết quả sàng lọc", 0)
    link(SCREEN, "Báo HR: lỗi API", 1)
    link("Kết quả sàng lọc", PREP, 0)
    link("Kết quả sàng lọc", "HR chọn kết quả", 1)
    link("Kết quả sàng lọc", "Báo HR: cần xem tay", 2)
    link("HR chọn kết quả", "Soạn email theo quyết định")
    link("Soạn email theo quyết định", PREP)
    link(PREP, "Loại email")
    link("Loại email", "HR duyệt thư mời", 0)
    link("Loại email", "HR duyệt thư từ chối", 1)
    link("HR duyệt thư mời", "HR đã nhập thời gian?")
    link("HR đã nhập thời gian?", "Soạn thư mời (HTML)", 0)
    link("Soạn thư mời (HTML)", "Gắn file lịch", 0)
    link("Soạn thư mời (HTML)", "Báo HR: lỗi API", 1)
    link("Gắn file lịch", "Gửi thư mời")
    link("HR duyệt thư từ chối", "HR đồng ý gửi?")
    link("HR đồng ý gửi?", "Soạn thư từ chối (HTML)", 0)
    link("Soạn thư từ chối (HTML)", "Gửi thư từ chối", 0)
    link("Soạn thư từ chối (HTML)", "Báo HR: lỗi API", 1)

    # ---- Lark: ghi kết quả chấm (nhánh song song sau khi API chấm xong) ----
    scr, att = f"$('{SCREEN}').item.json", f"$('{ATTACH}').item.json"
    lark_base("Lark: tạo hồ sơ", "createRecord", T_PROFILE,
              "={{ JSON.stringify({ fields: Object.assign({ 'Ứng viên': " + att + ".candidate_name, "
              "'Nguồn ứng tuyển': 'Email' }, " + scr + ".lark.record, { 'Email': " + att + ".candidate_email, "
              "'Thư cảm ơn': $('Gửi thư cảm ơn').isExecuted && !$('Gửi thư cảm ơn').first().json.error }) }) }}",
              1340, -280)
    lark_base("Lark: ghi điểm tiêu chí", "batchCreateRecords", T_CRITERIA,
              "={{ JSON.stringify({ records: " + scr + ".lark.criteria.map(f => ({ fields: Object.assign({}, f, "
              "{ 'Hồ sơ': [$json.record_id] }) })) }) }}", 1560, -280)
    lark_base("Lark: ghi nhật ký", "createRecord", T_LOG,
              "={{ JSON.stringify({ fields: Object.assign({}, " + scr + ".lark.log, { 'Hồ sơ': "
              "[$('Lark: tạo hồ sơ').item.json.record_id] }) }) }}", 1780, -280, once=True)
    lark_message("Lark: báo HR hồ sơ mới", "interactive", "={{ JSON.stringify(" + scr + ".lark.card) }}", 2000, -280,
                 once=True)
    link(SCREEN, "Lark: tạo hồ sơ", 0)
    link("Lark: tạo hồ sơ", "Lark: ghi điểm tiêu chí")
    link("Lark: ghi điểm tiêu chí", "Lark: ghi nhật ký")
    link("Lark: ghi nhật ký", "Lark: báo HR hồ sơ mới")
    # Gắn file CV vào cột "File CV" của hồ sơ (nhánh song song, lỗi không ảnh hưởng việc chấm và báo HR):
    # node Lark không mang theo file nên lấy lại file từ node "Gắn lại file CV" -> tải lên Base -> gắn vào dòng.
    node("Lấy lại file CV", "code", 2, {"jsCode": "return [{ json: { record_id: $json.record_id }, binary: $('"
                                        + ATTACH + "').item.binary }];"}, 1560, -460)
    lark_node("Lark: tải CV lên", {"resource": "space", "operation": "uploadMedia", "parent_type": "bitable_file",
                                    "parent_node": LARK_PH["app"], "file_binary_field": "cv", "options": {}},
              1780, -460)
    lark_base("Lark: gắn CV vào hồ sơ", "updateRecord", T_PROFILE,
              "={{ JSON.stringify({ fields: { 'File CV': [{ file_token: $json.file_token }] } }) }}", 2000, -460,
              record_id="={{ $('Lấy lại file CV').item.json.record_id }}")
    link("Lark: tạo hồ sơ", "Lấy lại file CV")
    link("Lấy lại file CV", "Lark: tải CV lên")
    link("Lark: tải CV lên", "Lark: gắn CV vào hồ sơ")

    # ---- Lark: cập nhật sau khi HR quyết định: 2 node dùng chung cho cả 3 kết cục (mời / từ chối / hủy) ----
    # Mã dòng hồ sơ lấy từ "Lark: tạo hồ sơ" trong cùng lượt chạy (không cần tìm lại); kết cục suy ra từ nhánh
    # đã chạy ($('...').isExecuted). Trước đây là 9 node: tìm -> cập nhật -> nhật ký cho từng kết cục.
    cv = f"$('{PREP}').item.json.cv_id"
    k = "($('Gửi thư mời').isExecuted ? 0 : $('Gửi thư từ chối').isExecuted ? 1 : 2)"
    rec = "$('Lark: tạo hồ sơ').first().json.record_id"
    lark_base("Lark: ghi kết quả HR", "updateRecord", T_PROFILE,
              "={{ JSON.stringify({ fields: { 'Trạng thái': ['Đã mời PV', 'Đã gửi thư từ chối', 'Đã hủy thư'][" + k
              + "], 'Quyết định HR': ['Mời phỏng vấn', 'Từ chối', 'Không gửi'][" + k + "], 'Giờ duyệt': Date.now(), "
              "'Thời gian phỏng vấn': " + k + " === 0 ? String($('HR duyệt thư mời').first().json.data.text || '')"
              ".trim() : '' } }) }}", 0, 0,
              record_id="={{ " + rec + " }}")
    lark_base("Lark: nhật ký HR", "createRecord", T_LOG,
              "={{ JSON.stringify({ fields: { 'Sự kiện': ['HR duyệt, đã gửi thư mời phỏng vấn', 'HR duyệt, đã gửi thư "
              "từ chối', 'HR chọn không gửi thư'][" + k + "], 'Mã hồ sơ': " + cv + ", 'Ai': 'HR', "
              "'Thời điểm': Date.now(), 'Hồ sơ': [" + rec + "] } }) }}", 0, 0)
    for src, out in [("Gửi thư mời", 0), ("Gửi thư từ chối", 0), ("HR đã nhập thời gian?", 1), ("HR đồng ý gửi?", 1)]:
        link(src, "Lark: ghi kết quả HR", out)
    link("Lark: ghi kết quả HR", "Lark: nhật ký HR")

    # ---- Lark Calendar: sau khi gửi thư mời, tạo lịch phỏng vấn và mời HR + người phỏng vấn của vị trí ----
    # API (/render-email) dựng sẵn nội dung sự kiện (lark_event); None khi không đọc được giờ HR nhập -> báo HR
    # tạo lịch tay. Sự kiện nằm trong lịch của bot; Lark gửi lời mời và nhắc lịch (trước 1 ngày, 1 giờ) cho người
    # được mời. Người phỏng vấn lấy ở cột "Người phỏng vấn" (kiểu Người) của bảng Vị trí tuyển dụng; vị trí không
    # có dòng ở bảng đó (DA, BA) thì chỉ mời HR, HR thêm khách ngay trên lịch (sự kiện cho phép người dự sửa).
    inv = "$('Soạn thư mời (HTML)').item.json"
    if_node("Có giờ để tạo lịch?", "={{ !!" + inv + ".lark_event }}", 0, 0)
    lark_node("Lark: lịch của bot", {"resource": "calendar", "operation": "getPrimaryInfo", "options": {}}, 0, 0,
              once=True)
    lark_node("Lark: tạo lịch phỏng vấn", {"resource": "calendar", "operation": "createEvent",
                                            "calendar_id": rl("={{ $json.calendar.calendar_id }}"),
                                            "body": "={{ JSON.stringify(" + inv + ".lark_event) }}", "options": {}},
              0, 0, once=True)
    lark_base("Lark: tìm người phỏng vấn", "searchRecords", T_POSITION,
              "={{ JSON.stringify({ filter: { conjunction: 'and', conditions: [{ field_name: 'Mã vị trí', "
              "operator: 'is', value: [$('" + PREP + "').item.json.job_id] }] } }) }}", 0, 0, once=True,
              whether_paging=True, page_size=1)
    # HR (người nhận thẻ) + người phỏng vấn, bỏ trùng. Người nhận có thể là open_id, email hoặc nhóm chat.
    attendees = (
        "={{ JSON.stringify((() => { const kind = '" + LARK_PH["receiver_kind"] + "', who = '"
        + LARK_PH["receiver"] + "'; "
        "const hr = kind === 'open_id' ? { type: 'user', user_id: who } : kind === 'chat_id' ? "
        "{ type: 'chat', chat_id: who } : kind === 'email' ? { type: 'third_party', third_party_email: who } : null; "
        "const row = (($json.items || [])[0] || { fields: {} }).fields['Người phỏng vấn'] || []; "
        "const ids = [...new Set(row.map(u => u && u.id).filter(id => id && id !== who))]; "
        "return (hr ? [hr] : []).concat(ids.map(id => ({ type: 'user', user_id: id }))); })()) }}")
    lark_node("Lark: mời HR và người phỏng vấn", {
        "resource": "calendar", "operation": "createEventAttendee",
        "calendar_id": rl("={{ $('Lark: lịch của bot').item.json.calendar.calendar_id }}"),
        "calendar_event_id": rl("={{ $('Lark: tạo lịch phỏng vấn').item.json.event_id }}"),
        "attendees": attendees, "options": {"need_notification": True}}, 0, 0, once=True)
    lark_base("Lark: gắn lịch vào hồ sơ", "updateRecord", T_PROFILE,
              "={{ JSON.stringify({ fields: { 'Lịch phỏng vấn': { link: $('Lark: tạo lịch phỏng vấn').item.json"
              ".app_link, text: 'Mở lịch phỏng vấn' } } }) }}", 0, 0, once=True, record_id="={{ " + rec + " }}")
    lark_message("Lark: báo chưa tạo được lịch", "text",
                 "={{ JSON.stringify({ text: 'Đã gửi thư mời cho ' + (" + NAME_JS.replace("__SPLIT__", SPLIT) + " || "
                 "'ứng viên') + ' nhưng chưa tạo được lịch phỏng vấn trên Lark: không đọc được thời gian “' + "
                 "String($('HR duyệt thư mời').first().json.data.text || '').trim() + '”. Hãy tạo lịch trên Lark "
                 "Calendar (ví dụ cách ghi giờ: 9h00 thứ Hai 01/12/2026).' }) }}", 0, 0, once=True)
    link("Gửi thư mời", "Có giờ để tạo lịch?")
    link("Có giờ để tạo lịch?", "Lark: lịch của bot", 0)
    link("Có giờ để tạo lịch?", "Lark: báo chưa tạo được lịch", 1)
    link("Lark: lịch của bot", "Lark: tạo lịch phỏng vấn")
    link("Lark: tạo lịch phỏng vấn", "Lark: tìm người phỏng vấn")
    link("Lark: tìm người phỏng vấn", "Lark: mời HR và người phỏng vấn")
    link("Lark: mời HR và người phỏng vấn", "Lark: gắn lịch vào hồ sơ")


    # ---- Lark: báo HR email cần người xem (thiếu CV, hỏi thông tin, vị trí chưa có rubric...) ----
    tri = f"$('{TRIAGE}').item.json"
    lark_message("Lark: báo HR email cần xem", "text",
                 "={{ JSON.stringify({ text: '[' + " + tri + ".label + '] ' + " + EMAIL + ".subject + '\\nNgười gửi: "
                 + sender + "' + '\\nLý do: ' + " + tri + ".reason }) }}", 1100, 420)
    link("Báo HR: cần xem email", "Lark: báo HR email cần xem")

    return arrange({"name": "Sàng lọc CV: nhận email, chấm điểm, HR duyệt, gửi phản hồi", "nodes": nodes,
                    "connections": connections, "settings": {"executionOrder": "v1"}, "pinData": {}, "active": False})


# ---------------------------------------------------------------------------
# Workflow "Vị trí mới": HR nhập tên vị trí + JD vào bảng "Vị trí tuyển dụng" trên Lark -> Rubric Agent soạn
# rubric, ghi từng tiêu chí ra bảng "Tiêu chí vị trí" -> HR xem, sửa ngay trên Lark rồi chọn trạng thái "HR duyệt"
# (hoặc "Làm lại" + góp ý) -> API kiểm tra và mở vị trí. Lark trên mây không gọi được vào máy chạy n8n nên
# workflow tự quét bảng mỗi 2 phút; mỗi lượt xử lý tối đa MỘT vị trí cho mỗi việc (soạn / duyệt).
# ---------------------------------------------------------------------------
PICK_CODE = r"""// Chọn một vị trí đã có tên và file JD đính kèm (ô văn bản Lark trả về danh sách đoạn chữ; ô tệp đính kèm
// trả về danh sách { file_token, name, size, type }). Độ dài JD do API kiểm tra sau khi đọc file.
const text = v => Array.isArray(v) ? v.map(x => (x && x.text) || '').join('') : (v == null ? '' : String(v));
for (const it of ($json.items || [])) {
  const f = it.fields || {};
  const title = text(f['Vị trí']).trim();
  const file = (Array.isArray(f['File JD']) ? f['File JD'] : []).find(x => x && x.file_token);
  if (title && file) {
    return [{ json: { record_id: it.record_id, title, file_token: file.file_token, file_name: file.name || '',
                      status: text(f['Trạng thái']),
                      feedback: text(f['Trạng thái']) === 'Làm lại' ? text(f['Góp ý của HR']) : '' } }];
  }
}
return [];"""

PICK_APPROVED_CODE = r"""// Vị trí HR vừa chọn "HR duyệt": lấy mã vị trí để đọc các dòng tiêu chí (có thể HR đã sửa).
const text = v => Array.isArray(v) ? v.map(x => (x && x.text) || '').join('') : (v == null ? '' : String(v));
const it = ($json.items || [])[0];
if (!it) return [];
const f = it.fields || {};
return [{ json: { record_id: it.record_id, title: text(f['Vị trí']).trim(), job_id: text(f['Mã vị trí']).trim(),
                  aliases: text(f['Tên gọi khác']).trim() } }];"""


# ---------------------------------------------------------------------------
# Workflow "Nhắc HR": 9h00 và 14h00 các ngày làm việc, tìm hồ sơ còn chờ HR (chờ duyệt thư, cần quyết định, cần xem
# tay) và nhắn HR một thẻ Lark liệt kê các hồ sơ, hồ sơ chờ quá REMIND_HOURS giờ được đánh dấu. Không có thì im lặng.
# ---------------------------------------------------------------------------
REMIND_HOURS = 24
PENDING = ["Chờ duyệt", "Cần HR quyết định", "Cần xem tay"]
REMINDER_OUT = Path(__file__).resolve().parent.parent / "n8n" / "workflows" / "reminder.json"
REMIND_CODE = r"""// Hồ sơ còn chờ HR, cũ nhất lên đầu; mỗi hồ sơ kèm nút duyệt của đúng bước đang chờ (ghi ở cột "Bước chờ",
// "Link duyệt" lúc gửi thẻ duyệt), để HR duyệt ngay trên thẻ nhắc, không phải tìm lại thẻ cũ trong tin nhắn.
const text = v => Array.isArray(v) ? v.map(x => (x && x.text) || x).join('') : (v == null ? '' : String(v));
const url = v => (v && typeof v === 'object' && !Array.isArray(v)) ? (v.link || '') : text(v);
const now = Date.now(), H = __HOURS__, MAX = 8;
const rows = ($json.items || []).map(it => {
  const f = it.fields || {};
  const hours = f['Ngày nộp'] ? Math.floor((now - Number(f['Ngày nộp'])) / 3600000) : 0;
  return { name: text(f['Ứng viên']) || text(f['Mã hồ sơ']), job: text(f['Vị trí']), status: text(f['Trạng thái']),
           total: f['Tổng điểm'], hours, stage: text(f['Bước chờ']), link: url(f['Link duyệt']) };
}).sort((a, b) => b.hours - a.hours);
if (!rows.length) return [];
const late = rows.filter(r => r.hours >= H).length;
const q = (u, v) => u + (u.includes('?') ? '&' : '?') + 'approved=' + v;
const btn = (label, type, u) => ({ tag: 'column', width: 'auto', elements: [{ tag: 'button',
  text: { tag: 'plain_text', content: label }, type, size: 'small', behaviors: [{ type: 'open_url', default_url: u }] }] });
const buttons = r => {
  if (!r.link) return null;
  const cols = r.stage === 'Chọn kết quả' ? [btn('Mời phỏng vấn', 'primary_filled', q(r.link, 'true')), btn('Từ chối', 'danger_filled', q(r.link, 'false'))]
    : r.stage === 'Duyệt thư mời' ? [btn('Duyệt thư mời', 'primary_filled', r.link)]
    : r.stage === 'Duyệt thư từ chối' ? [btn('Gửi thư từ chối', 'primary_filled', q(r.link, 'true')), btn('Không gửi', 'default', q(r.link, 'false'))]
    : [];
  return cols.length ? { tag: 'column_set', columns: cols } : null;
};
const line = r => `${r.hours >= H ? '⏰ ' : ''}**${r.name}** · ${r.job} · ${r.status}`
  + (r.total != null && r.total !== '' ? ` · ${r.total} điểm` : '') + ` · chờ ${r.hours < 24 ? r.hours + ' giờ' : Math.floor(r.hours / 24) + ' ngày'}`;
const md = `Có **${rows.length} hồ sơ** đang chờ bạn xử lý` + (late ? `, trong đó **${late} hồ sơ chờ quá ${H} giờ** (⏰)` : '') + '.';
const elements = [{ tag: 'markdown', content: md }];
for (const r of rows.slice(0, MAX)) {
  elements.push({ tag: 'hr' }, { tag: 'markdown', content: line(r) });
  const b = buttons(r);
  if (b) elements.push(b);
}
if (rows.length > MAX) elements.push({ tag: 'markdown', content: `… và ${rows.length - MAX} hồ sơ khác (xem trên Base).` });
return [{ json: { md, count: rows.length, late, elements } }];""".replace("__HOURS__", str(REMIND_HOURS))


def build_reminder() -> dict:
    global nodes, connections
    saved = (nodes, connections)
    nodes, connections = [], {}
    try:
        node("9h và 14h ngày làm việc", "scheduleTrigger", 1.2,
             {"rule": {"interval": [{"field": "cronExpression", "expression": "0 9,14 * * 1-5"}]}}, 0, 0)
        lark_base("Lark: hồ sơ chờ HR", "searchRecords", T_PROFILE,
                  "={{ JSON.stringify({ filter: { conjunction: 'or', conditions: ["
                  + ", ".join("{ field_name: 'Trạng thái', operator: 'is', value: ['" + x + "'] }" for x in PENDING)
                  + "] } }) }}", 220, 0, whether_paging=True, page_size=100)
        node("Danh sách cần nhắc", "code", 2, {"jsCode": REMIND_CODE}, 440, 0)
        # mở thẳng view "Chờ HR xử lý" (lọc 3 trạng thái chờ, cũ nhất lên đầu) nếu đã khai báo --lark-pending-view
        url = ("https://" + LARK_PH["domain"] + "/base/" + LARK_PH["app"] + "?table=" + LARK_PH[T_PROFILE]
               + "&view=" + LARK_PH["pending_view"])
        lark_message("Lark: nhắc HR", "interactive",
                     "={{ JSON.stringify({ schema: '2.0', config: { update_multi: true }, header: { template: "
                     "$json.late ? 'red' : 'orange', title: { tag: 'plain_text', content: 'Nhắc việc: ' + $json.count "
                     "+ ' hồ sơ đang chờ HR' } }, body: { elements: $json.elements.concat([ { tag: 'hr' }, "
                     "{ tag: 'button', text: { tag: 'plain_text', content: 'Xem hồ sơ chờ trên Base' }, "
                     "type: 'default', behaviors: [{ type: 'open_url', default_url: '" + url + "' }] } ]) } }) }}",
                     660, 0)
        link("9h và 14h ngày làm việc", "Lark: hồ sơ chờ HR")
        link("Lark: hồ sơ chờ HR", "Danh sách cần nhắc")
        link("Danh sách cần nhắc", "Lark: nhắc HR")
        return {"name": "Nhắc HR: hồ sơ đang chờ duyệt (9h, 14h ngày làm việc)", "nodes": nodes,
                "connections": connections, "settings": {"executionOrder": "v1"}, "pinData": {}, "active": False}
    finally:
        nodes, connections = saved


def build_positions() -> dict:
    global nodes, connections
    saved = (nodes, connections)
    nodes, connections = [], {}
    try:
        node("Mỗi 2 phút", "scheduleTrigger", 1.2,
             {"rule": {"interval": [{"field": "minutes", "minutesInterval": 2}]}}, 0, 200)
        # ---- Soạn rubric cho vị trí mới hoặc vị trí HR yêu cầu làm lại ----
        lark_base("Lark: tìm vị trí cần soạn", "searchRecords", T_POSITION,
                  "={{ JSON.stringify({ filter: { conjunction: 'or', conditions: ["
                  "{ field_name: 'Trạng thái', operator: 'is', value: ['Mới'] }, "
                  "{ field_name: 'Trạng thái', operator: 'is', value: ['Làm lại'] }, "
                  "{ field_name: 'Trạng thái', operator: 'isEmpty', value: [] } ] } }) }}",
                  220, 80, whether_paging=True, page_size=10)
        node("Chọn một vị trí", "code", 2, {"jsCode": PICK_CODE}, 440, 80)
        pick = "$('Chọn một vị trí').item.json"
        lark_base("Lark: đánh dấu đang soạn", "updateRecord", T_POSITION,
                  "={{ JSON.stringify({ fields: { 'Trạng thái': 'Đang soạn rubric' } }) }}", 660, 80,
                  record_id="={{ $json.record_id }}")
        # Link tải tạm (24 giờ) của file JD; API tự tải và đọc file. Lỗi (app thiếu quyền tải tệp) thì gửi lý do
        # sang API để báo lại HR ở cột Kết quả kiểm tra.
        lark_node("Lark: lấy link tải JD", {"resource": "space", "operation": "getMediaTempDownloadLink",
                                             "media_file_tokens": "={{ JSON.stringify([" + pick + ".file_token]) }}",
                                             "options": {}}, 880, 80)
        api_call("Soạn rubric (Rubric Agent)", "/positions/draft", 1100, 80, onError="continueErrorOutput",
                 json_body="={{ JSON.stringify({ title: " + pick + ".title, jd_url: $json.tmp_download_url || '', "
                           "jd_name: " + pick + ".file_name, jd_error: $json.error ? String($json.error) : '', "
                           "feedback: " + pick + ".feedback, record_id: " + pick + ".record_id }) }}")
        lark_base("Lark: ghi tiêu chí nháp", "batchCreateRecords", T_POS_CRITERIA,
                  "={{ JSON.stringify({ records: $json.rows.map(f => ({ fields: f })) }) }}", 1320, 0)
        draft = "$('Soạn rubric (Rubric Agent)').item.json"
        lark_base("Lark: chờ HR duyệt", "updateRecord", T_POSITION,
                  "={{ JSON.stringify({ fields: { 'Trạng thái': 'Chờ HR duyệt', 'Mã vị trí': " + draft + ".job_id, "
                  "'Kết quả kiểm tra': " + draft + ".check, 'Số tiêu chí': " + draft + ".rows.length, "
                  "'Lần soạn': " + draft + ".round, 'Tên gọi khác': " + draft + ".aliases.join(', ') } }) }}",
                  1540, 0, once=True, record_id="={{ " + pick + ".record_id }}")
        # Thẻ rubric nháp: danh sách tiêu chí + nút mở bảng trên Base + nút duyệt/soạn lại (form của n8n).
        # HR vẫn có thể duyệt bằng cách đổi trạng thái trên Base; nút trên thẻ chỉ áp dụng khi vị trí còn
        # "Chờ HR duyệt" (đã xử lý trên Base rồi thì chỉ khóa thẻ, không làm lại).
        base_url = ("'https://" + LARK_PH["domain"] + "/base/" + LARK_PH["app"] + "?table="
                    + LARK_PH[T_POS_CRITERIA] + "'")
        card = (
            "={{ JSON.stringify({ schema: '2.0', config: { update_multi: true }, header: { template: 'blue', "
            "title: { tag: 'plain_text', content: 'Rubric nháp: ' + " + pick + ".title } }, body: { elements: [ "
            "{ tag: 'markdown', content: '**Mã vị trí:** ' + " + draft + ".job_id + ' · **Lần soạn:** ' + " + draft
            + ".round + '\\n**Kiểm tra tự động:** ' + " + draft + ".check + '\\n\\n**' + " + draft
            + ".rows.length + ' tiêu chí**\\n' + " + draft + ".rows.map(r => '• **' + r['Tiêu chí'] + '** · ' + "
            "r['Loại'] + ' · ' + r['Trọng số'] + '%').join('\\n') }, { tag: 'hr' }, { tag: 'column_set', "
            "columns: [ ...('" + LARK_PH["domain"] + "' ? [{ tag: 'column', width: 'auto', elements: [{ tag: "
            "'button', text: { tag: 'plain_text', content: 'Xem/sửa trên Base' }, type: 'default', behaviors: "
            "[{ type: 'open_url', default_url: " + base_url + " }] }] }] : []), { tag: 'column', width: 'auto', "
            "elements: [{ tag: 'button', text: { tag: 'plain_text', content: 'Duyệt hoặc soạn lại' }, type: "
            "'primary_filled', behaviors: [{ type: 'open_url', default_url: $execution.resumeFormUrl }] }] } ] } "
            "] } }) }}")
        lark_message("Lark: báo HR rubric nháp", "interactive", card, 1760, 0, once=True)
        node("Chờ HR: duyệt rubric", "wait", 1.1,
             {"resume": "form", "formTitle": "Duyệt rubric vị trí mới",
              "formDescription": "Duyệt để mở vị trí (hệ thống kiểm tra lại toàn bộ trước khi mở), hoặc yêu cầu "
                                 "Rubric Agent soạn lại theo góp ý.",
              "formFields": {"values": [
                  {"fieldLabel": "Quyết định", "fieldType": "radio", "requiredField": True,
                   "fieldOptions": {"values": [{"option": "Duyệt, mở vị trí"}, {"option": "Soạn lại"}]}},
                  {"fieldLabel": "Góp ý (khi soạn lại)", "fieldType": "textarea", "requiredField": False}]},
              "responseMode": "onReceived", "options": {}}, 1980, 0, webhookId=str(uuid.uuid4()))
        node("HR duyệt rubric", "code", 2, {"jsCode": (
            "return [{ json: { approve: String($json['Quyết định'] || '').startsWith('Duyệt'), "
            "feedback: String($json['Góp ý (khi soạn lại)'] || '').trim() } }];")}, 2200, 0)
        lark_base("Lark: trạng thái vị trí hiện tại", "searchRecords", T_POSITION,
                  "={{ JSON.stringify({ filter: { conjunction: 'and', conditions: [{ field_name: 'Mã vị trí', "
                  "operator: 'is', value: [" + draft + ".job_id] }] } }) }}", 2420, 0,
                  whether_paging=True, page_size=1)
        status_js = ("(v => Array.isArray(v) ? v.map(x => (x && x.text) || x).join('') : String(v || ''))"
                     "((($json.items || [])[0] || { fields: {} }).fields['Trạng thái'])")
        if_node("Vị trí còn chờ duyệt?", "={{ " + status_js + " === 'Chờ HR duyệt' }}", 2640, 0)
        decision = "$('HR duyệt rubric').item.json"
        lark_base("Lark: ghi quyết định rubric", "updateRecord", T_POSITION,
                  "={{ JSON.stringify({ fields: " + decision + ".approve ? { 'Trạng thái': 'HR duyệt' } : "
                  "{ 'Trạng thái': 'Làm lại', 'Góp ý của HR': " + decision + ".feedback } }) }}", 2860, -80,
                  record_id="={{ " + pick + ".record_id }}")
        status_now = status_js.replace("$json", "$('Lark: trạng thái vị trí hiện tại').item.json")
        lark_node("Lark: khóa thẻ rubric", {
            "resource": "message", "operation": "updateMessageCard",
            "message_id": "={{ $('Lark: báo HR rubric nháp').item.json.message_id }}",
            "content": "={{ JSON.stringify({ schema: '2.0', config: { update_multi: true }, header: { template: "
                       "(" + status_now + " !== 'Chờ HR duyệt') ? 'grey' : " + decision + ".approve ? 'green' : "
                       "'orange', title: { tag: 'plain_text', content: 'Rubric nháp: ' + " + pick + ".title } }, "
                       "body: { elements: [{ tag: 'markdown', content: ((" + status_now + " !== 'Chờ HR duyệt') "
                       "? 'ℹ️ Vị trí đã được xử lý trên Base (trạng thái: ' + " + status_now + " + '), lựa chọn "
                       "trên thẻ không được áp dụng.' : " + decision + ".approve ? '✅ Đã duyệt. Hệ thống kiểm tra "
                       "lại và mở vị trí trong vòng 2 phút.' : '🔁 Đã yêu cầu soạn lại' + (" + decision
                       + ".feedback ? '. Góp ý: ' + " + decision + ".feedback : '') + '. Rubric mới sẽ gửi trong "
                       "vòng 2 phút.') + '\\n\\nLúc ' + $now.toFormat('HH:mm dd/MM/yyyy') + '.' }] } }) }}"},
            3080, 0)
        lark_base("Lark: báo lỗi soạn", "updateRecord", T_POSITION,
                  "={{ JSON.stringify({ fields: { 'Trạng thái': 'Lỗi', 'Kết quả kiểm tra': "
                  "'Soạn rubric lỗi: ' + (($json.error && $json.error.message) || 'không rõ') } }) }}",
                  1320, 200, record_id="={{ " + pick + ".record_id }}")
        # ---- Mở vị trí sau khi HR duyệt ----
        lark_base("Lark: tìm vị trí HR duyệt", "searchRecords", T_POSITION,
                  "={{ JSON.stringify({ filter: { conjunction: 'and', conditions: ["
                  "{ field_name: 'Trạng thái', operator: 'is', value: ['HR duyệt'] } ] } }) }}",
                  220, 420, whether_paging=True, page_size=1)
        node("Lấy vị trí được duyệt", "code", 2, {"jsCode": PICK_APPROVED_CODE}, 440, 420)
        appr = "$('Lấy vị trí được duyệt').item.json"
        lark_base("Lark: đọc tiêu chí", "searchRecords", T_POS_CRITERIA,
                  "={{ JSON.stringify({ filter: { conjunction: 'and', conditions: ["
                  "{ field_name: 'Mã vị trí', operator: 'is', value: [$json.job_id] } ] } }) }}",
                  660, 420, whether_paging=True, page_size=100)
        api_call("Mở vị trí (duyệt rubric)", "/positions/approve", 880, 420, onError="continueErrorOutput",
                 json_body="={{ JSON.stringify({ job_id: " + appr + ".job_id, rows: $json.items || [], aliases: "
                           + appr + ".aliases || '' }) }}")
        lark_base("Lark: đang tuyển", "updateRecord", T_POSITION,
                  "={{ JSON.stringify({ fields: { 'Trạng thái': 'Đang tuyển', 'Ngày mở': Date.now(), "
                  "'Kết quả kiểm tra': 'Đã mở vị trí: ' + $json.criteria + ' tiêu chí' } }) }}",
                  1100, 360, record_id="={{ " + appr + ".record_id }}")
        lark_message("Lark: báo đã mở vị trí", "text",
                     "={{ JSON.stringify({ text: '[Đã mở vị trí] ' + " + appr + ".title + ' (' + " + appr
                     + ".job_id + '). Hệ thống bắt đầu nhận CV gửi tới hộp thư tuyển dụng với tiêu đề: ' + "
                     + appr + ".title + ' – Họ tên' }) }}", 1320, 360)
        lark_base("Lark: duyệt chưa đạt", "updateRecord", T_POSITION,
                  "={{ JSON.stringify({ fields: { 'Trạng thái': 'Chờ HR duyệt', 'Kết quả kiểm tra': "
                  "'Chưa mở được vị trí: ' + (($json.error && $json.error.message) || 'không rõ') } }) }}",
                  1100, 540, record_id="={{ " + appr + ".record_id }}")
        link("Mỗi 2 phút", "Lark: tìm vị trí cần soạn")
        link("Mỗi 2 phút", "Lark: tìm vị trí HR duyệt")
        link("Lark: tìm vị trí cần soạn", "Chọn một vị trí")
        link("Chọn một vị trí", "Lark: đánh dấu đang soạn")
        link("Lark: đánh dấu đang soạn", "Lark: lấy link tải JD")
        link("Lark: lấy link tải JD", "Soạn rubric (Rubric Agent)")
        link("Soạn rubric (Rubric Agent)", "Lark: ghi tiêu chí nháp", 0)
        link("Soạn rubric (Rubric Agent)", "Lark: báo lỗi soạn", 1)
        link("Lark: ghi tiêu chí nháp", "Lark: chờ HR duyệt")
        link("Lark: chờ HR duyệt", "Lark: báo HR rubric nháp")
        link("Lark: báo HR rubric nháp", "Chờ HR: duyệt rubric")
        link("Chờ HR: duyệt rubric", "HR duyệt rubric")
        link("HR duyệt rubric", "Lark: trạng thái vị trí hiện tại")
        link("Lark: trạng thái vị trí hiện tại", "Vị trí còn chờ duyệt?")
        link("Vị trí còn chờ duyệt?", "Lark: ghi quyết định rubric", 0)
        link("Vị trí còn chờ duyệt?", "Lark: khóa thẻ rubric", 1)
        link("Lark: ghi quyết định rubric", "Lark: khóa thẻ rubric")
        link("Lark: tìm vị trí HR duyệt", "Lấy vị trí được duyệt")
        link("Lấy vị trí được duyệt", "Lark: đọc tiêu chí")
        link("Lark: đọc tiêu chí", "Mở vị trí (duyệt rubric)")
        link("Mở vị trí (duyệt rubric)", "Lark: đang tuyển", 0)
        link("Mở vị trí (duyệt rubric)", "Lark: duyệt chưa đạt", 1)
        link("Lark: đang tuyển", "Lark: báo đã mở vị trí")
        return {"name": "Vị trí mới: HR nhập JD trên Lark, Rubric Agent soạn rubric, HR duyệt", "nodes": nodes,
                "connections": connections, "settings": {"executionOrder": "v1"}, "pinData": {}, "active": False}
    finally:
        nodes, connections = saved


CRED_KEY = {"n8n-nodes-base.emailReadImap": "imap", "n8n-nodes-base.emailSend": "smtp",
            "n8n-nodes-base.httpRequest": "httpHeaderAuth"}


# Khi Lark đã bật, 3 bước HR duyệt chuyển từ email sang tin nhắn Lark có nút. Mỗi bước thành 3 node:
#   "Lark: hỏi ..." gửi thẻ có nút  ->  "Chờ HR: ..." (node Wait, chờ HR bấm)  ->  node mang TÊN CŨ chuyển câu trả lời
#   về đúng dạng node email trả ra ({data: {approved}} hoặc {data: {text}}), nên các bước sau giữ nguyên.
# Không dùng chế độ "gửi và chờ" của node Lark cộng đồng: lỗi "context.setSignatureValidationRequired is not a
# function" với n8n 2.43 (chạy thật 12/11/2026). Nút mở link ký số của n8n ($execution.resumeUrl/resumeFormUrl):
# bấm được trên máy chạy n8n, giống nút trong email trước đây.
LARK_APPROVAL = {
    "HR chọn kết quả": {
        "subject": "'Cần quyết định: ' + __NAME__ + ' (' + $json.job_id + ')'",
        "message": "'**Ứng viên:** ' + __NAME__ + ' · **Mã hồ sơ:** ' + $json.cv_id"
                   " + '\\n\\nĐiểm **' + $json.total + '/100**, sát ngưỡng nên hệ thống chưa tự đề xuất. Xem phân tích ở"
                   " thẻ “Hồ sơ mới” ngay phía trên rồi chọn kết quả. Hệ thống sẽ soạn thư theo lựa chọn và gửi bạn"
                   " duyệt trước khi gửi ứng viên.'",
        "buttons": [("Mời phỏng vấn", "primary_filled", "true"), ("Từ chối", "danger_filled", "false")]},
    "HR duyệt thư mời": {
        "subject": "'Duyệt thư mời: ' + __NAME__",
        "message": "$json.hr_md",
        "form": ("Thời gian phỏng vấn", "9h00 thứ Hai 27/10/2026",
                 "Chọn Gửi thư mời và nhập thời gian phỏng vấn, hoặc chọn Không gửi để hủy thư.")},
    "HR duyệt thư từ chối": {
        "subject": "'Duyệt thư từ chối: ' + __NAME__",
        "message": "$json.hr_md",
        "buttons": [("Gửi email", "primary_filled", "true"), ("Không gửi", "default", "false")]},
}
DONE_PAGE = ("<html><head><meta charset='utf-8'></head><body style='font-family:Segoe UI,Arial,sans-serif;"
             "padding:40px;color:#1F2A3D'><h3>Đã ghi nhận lựa chọn của bạn.</h3><p>Hệ thống đang xử lý, có thể đóng "
             "trang này.</p></body></html>")


def _button(label, style, url_js):
    return ("{ tag: 'button', text: { tag: 'plain_text', content: '" + label + "' }, type: '" + style + "', "
            "behaviors: [{ type: 'open_url', default_url: " + url_js + " }] }")


def _approval_card(spec) -> str:
    """Biểu thức n8n dựng thẻ Lark (JSON 2.0) có nút mở link tiếp tục luồng của n8n."""
    add = "(u => u + (u.includes('?') ? '&' : '?') + 'approved=__V__')($execution.resumeUrl)"
    if "form" in spec:
        buttons = [_button("Duyệt thư mời", "primary_filled", "$execution.resumeFormUrl")]
    else:
        buttons = [_button(lbl, st, add.replace("__V__", v)) for lbl, st, v in spec["buttons"]]
    cols = ", ".join("{ tag: 'column', width: 'auto', elements: [" + b + "] }" for b in buttons)
    return ("={{ JSON.stringify({ schema: '2.0', config: { update_multi: true }, header: { template: 'blue', "
            "title: { tag: 'plain_text', content: "
            + spec["subject"] + " } }, body: { elements: [ { tag: 'markdown', content: " + spec["message"]
            + " }, { tag: 'hr' }, { tag: 'column_set', columns: [" + cols + "] } ] } }) }}")


# Sau khi HR bấm: sửa lại chính thẻ đó (bỏ nút, đổi màu, ghi lựa chọn và giờ bấm) để HR biết bước này đã xong và
# không bấm lại nút cũ (bấm lại sẽ gặp lỗi 409 "execution has finished already" của n8n, gặp 12/11/2026).
# (tiêu đề, điều kiện "đồng ý", câu khi đồng ý, câu khi không) - biểu thức JS, $json là câu trả lời đã chuẩn hóa.
LARK_DONE = {
    "HR chọn kết quả": ("'Cần quyết định: ' + __NAME__", "$json.data.approved",
                        "'✅ Đã chọn **Mời phỏng vấn**. Hệ thống đang soạn thư mời và sẽ gửi bạn duyệt.'",
                        "'✅ Đã chọn **Từ chối**. Hệ thống đang soạn thư từ chối và sẽ gửi bạn duyệt.'"),
    "HR duyệt thư mời": ("'Duyệt thư mời: ' + __NAME__", "!!$json.data.text",
                         "'✅ Đã duyệt **gửi thư mời**, phỏng vấn lúc **' + $json.data.text + '**.'",
                         "'⛔ Đã chọn **Không gửi**: thư mời đã hủy.'"),
    "HR duyệt thư từ chối": ("'Duyệt thư từ chối: ' + __NAME__", "$json.data.approved",
                             "'✅ Đã duyệt **gửi thư từ chối**.'", "'⛔ Đã chọn **Không gửi**: thư đã hủy.'"),
}


def _locked_card(name: str) -> str:
    title, ok, yes, no = (x.replace("__NAME__", NAME_JS).replace("__SPLIT__", SPLIT) for x in LARK_DONE[name])
    return ("={{ JSON.stringify({ schema: '2.0', config: { update_multi: true }, header: { template: (" + ok
            + ") ? 'green' : 'grey', title: { tag: 'plain_text', content: " + title + " } }, body: { elements: [ "
            "{ tag: 'markdown', content: ((" + ok + ") ? " + yes + " : " + no + ") + '\\n\\nLúc ' + "
            "$now.toFormat('HH:mm dd/MM/yyyy') + '. Bước này đã xong, không cần bấm lại.' } ] } }) }}")


STAGE = {"HR chọn kết quả": "Chọn kết quả", "HR duyệt thư mời": "Duyệt thư mời",
         "HR duyệt thư từ chối": "Duyệt thư từ chối"}


def lark_approvals(wf: dict, kind: str, who: str, cred: dict | None, app: str | None = None,
                   profile_table: str | None = None) -> int:
    """Đổi mỗi node email "gửi và chờ" thành: thẻ Lark có nút -> Wait -> node chuẩn hóa mang tên cũ."""
    by_name = {n["name"]: n for n in wf["nodes"]}
    changed = 0
    for name, spec in LARK_APPROVAL.items():
        n = by_name.get(name)
        if not n or n["parameters"].get("operation") != "sendAndWait":
            continue
        spec = {k: (v.replace("__NAME__", NAME_JS).replace("__SPLIT__", SPLIT) if isinstance(v, str) else v)
                for k, v in spec.items()}
        x, y = n["position"]
        short = name.removeprefix("HR ")
        ask, wait = f"Lark: hỏi {short}", f"Chờ HR: {short}"
        ask_node = {"parameters": {"authentication": "larkApi", "resource": "message", "operation": "send",
                                   "receive_id_type": kind, "receive_id": rl(who), "msg_type": "interactive",
                                   "content": _approval_card(spec), "options": {}},
                    "id": str(uuid.uuid4()), "name": ask, "type": LARK_TYPE, "typeVersion": 1,
                    "position": [x - 220, y + 120]}
        if cred:
            ask_node["credentials"] = {"larkApi": cred}
        if "form" in spec:
            label, placeholder, desc = spec["form"]
            # Form: chọn Gửi / Không gửi (bấm là hủy được, không phải gõ chữ KHÔNG) + ô nhập giờ phỏng vấn.
            # Chọn gửi mà bỏ trống giờ thì coi như chưa duyệt: trả text rỗng -> nhánh hủy thư.
            wparams = {"resume": "form", "formTitle": "Duyệt thư mời phỏng vấn", "formDescription": desc,
                       "formFields": {"values": [
                           {"fieldLabel": "Quyết định", "fieldType": "radio", "requiredField": True,
                            "fieldOptions": {"values": [{"option": "Gửi thư mời"}, {"option": "Không gửi (hủy thư)"}]}},
                           {"fieldLabel": label, "placeholder": placeholder, "requiredField": False}]},
                       "responseMode": "onReceived", "options": {}}
            norm = ("const send = String($json['Quyết định'] || '').startsWith('Gửi');\n"
                    "const v = String($json['" + label + "'] || '').trim();\n"
                    "return [{ json: { data: { text: send ? v : '' } } }];")
        else:
            wparams = {"resume": "webhook", "httpMethod": "GET", "responseMode": "onReceived",
                       "options": {"responseData": DONE_PAGE, "responseHeaders": {"entries": [
                           {"name": "Content-Type", "value": "text/html; charset=utf-8"}]}}}
            norm = ("const q = $json.query || {};\n"
                    "return [{ json: { data: { approved: String(q.approved) === 'true' } } }];")
        wait_node = {"parameters": wparams, "id": str(uuid.uuid4()), "name": wait, "type": "n8n-nodes-base.wait",
                     "typeVersion": 1.1, "position": [x - 110, y + 120], "webhookId": str(uuid.uuid4())}
        n.clear()
        n.update({"parameters": {"jsCode": norm}, "id": str(uuid.uuid4()), "name": name,
                  "type": "n8n-nodes-base.code", "typeVersion": 2, "position": [x, y]})
        lock = f"Lark: khóa thẻ {short}"
        lock_node = {"parameters": {"authentication": "larkApi", "resource": "message",
                                    "operation": "updateMessageCard",
                                    "message_id": "={{ $('" + ask + "').item.json.message_id }}",
                                    "content": _locked_card(name)},
                     "id": str(uuid.uuid4()), "name": lock, "type": LARK_TYPE, "typeVersion": 1,
                     "position": [x, y + 120], "onError": "continueRegularOutput"}
        if cred:
            lock_node["credentials"] = {"larkApi": cred}
        wf["nodes"] += [ask_node, wait_node, lock_node]
        mark = None
        if app and profile_table:  # ghi "Bước chờ" + "Link duyệt" (cùng link với nút trên thẻ) vào dòng hồ sơ
            mark = f"Lark: ghi bước chờ {short}"
            link_js = "$execution.resumeFormUrl" if "form" in spec else "$execution.resumeUrl"
            mark_node = {"parameters": {
                "authentication": "larkApi", "resource": "base", "operation": "updateRecord", "app_token": rl(app),
                "table_id": rl(profile_table), "record_id": "={{ $('Lark: tạo hồ sơ').first().json.record_id }}",
                "body": "={{ JSON.stringify({ fields: { 'Bước chờ': '" + STAGE[name] + "', 'Link duyệt': { link: "
                        + link_js + ", text: 'Mở bước duyệt' } } }) }}", "options": {}},
                "id": str(uuid.uuid4()), "name": mark, "type": LARK_TYPE, "typeVersion": 1,
                "position": [x - 165, y + 240], "onError": "continueRegularOutput", "executeOnce": True}
            if cred:
                mark_node["credentials"] = {"larkApi": cred}
            wf["nodes"].append(mark_node)
        for outs in wf["connections"].values():
            for o in outs["main"]:
                for d in o:
                    if d["node"] == name:
                        d["node"] = ask
        if mark:
            wf["connections"][ask] = {"main": [[{"node": mark, "type": "main", "index": 0}]]}
            wf["connections"][mark] = {"main": [[{"node": wait, "type": "main", "index": 0}]]}
        else:
            wf["connections"][ask] = {"main": [[{"node": wait, "type": "main", "index": 0}]]}
        wf["connections"][wait] = {"main": [[{"node": name, "type": "main", "index": 0}]]}
        outs = wf["connections"].setdefault(name, {"main": [[]]})["main"]
        outs[0].append({"node": lock, "type": "main", "index": 0})  # chạy song song, không chặn các bước sau
        changed += 1
    return changed


# ---------------------------------------------------------------------------
# Bố cục luồng chính: 8 khu, mỗi khu một ô ghi chú (sticky note) có tiêu đề. Đơn vị: cột 220, hàng 160.
# Node không có trong bảng giữ nguyên vị trí; node vắng mặt (ví dụ bản duyệt qua email) được bỏ qua.
# ---------------------------------------------------------------------------
def _c(col, row):
    return [col * 220, row * 160]


LAYOUT = [
    ("① Nhận và phân loại email", "Đọc hộp thư tuyển dụng; Triage Agent chia: sàng lọc / báo HR / bỏ qua", 7,
     {"Nhận email ứng tuyển": _c(0, 0), "Đọc email và file đính kèm": _c(1, 0),
      "Phân loại email (Triage Agent)": _c(2, 0), "Hướng xử lý": _c(3, 0)}),
    ("② Cảm ơn và chấm CV", "Gửi ngay thư cảm ơn (tự động); API đọc CV, AI chấm từng tiêu chí, Reviewer soát lại, "
     "giải thích", 4,
     {"Soạn thư cảm ơn": _c(4, -1), "Gửi thư cảm ơn": _c(5, -1),
      "Gắn lại file CV": _c(4, 0), "Gọi API sàng lọc": _c(5, 0), "Kết quả sàng lọc": _c(6, 0)}),
    ("③ Lưu kết quả lên Lark Base", "Hồ sơ, điểm từng tiêu chí, nhật ký, file CV; thẻ báo HR có hồ sơ mới", 6,
     {"Lark: tạo hồ sơ": _c(6, -4), "Lark: ghi điểm tiêu chí": _c(7, -4), "Lark: ghi nhật ký": _c(8, -4),
      "Lark: báo HR hồ sơ mới": _c(9, -4), "Lấy lại file CV": _c(7, -3), "Lark: tải CV lên": _c(8, -3),
      "Lark: gắn CV vào hồ sơ": _c(9, -3)}),
    ("④ HR quyết định (hồ sơ sát ngưỡng)", "HR chọn Mời / Từ chối, hệ thống soạn thư theo lựa chọn", 3,
     {"Lark: hỏi chọn kết quả": _c(7, 2), "Chờ HR: chọn kết quả": _c(8, 2), "Lark: ghi bước chờ chọn kết quả": _c(8, 3), "HR chọn kết quả": _c(9, 2),
      "Lark: khóa thẻ chọn kết quả": _c(9, 3), "Soạn email theo quyết định": _c(10, 2)}),
    ("⑤ Duyệt và gửi thư mời", "HR nhập giờ phỏng vấn (hoặc hủy); thư HTML kèm lịch .ics và bản đồ", 5,
     {"Chuẩn bị email": _c(11, 0), "Loại email": _c(12, 0),
      "Lark: hỏi duyệt thư mời": _c(13, -1), "Chờ HR: duyệt thư mời": _c(14, -1), "Lark: ghi bước chờ duyệt thư mời": _c(14, -2), "HR duyệt thư mời": _c(15, -1),
      "Lark: khóa thẻ duyệt thư mời": _c(15, -2), "HR đã nhập thời gian?": _c(16, -1),
      "Soạn thư mời (HTML)": _c(17, -1), "Gắn file lịch": _c(18, -1), "Gửi thư mời": _c(19, -1)}),
    ("⑥ Duyệt và gửi thư từ chối", "HR chọn Gửi email / Không gửi", 2,
     {"Lark: hỏi duyệt thư từ chối": _c(13, 2), "Chờ HR: duyệt thư từ chối": _c(14, 2), "Lark: ghi bước chờ duyệt thư từ chối": _c(14, 3),
      "HR duyệt thư từ chối": _c(15, 2), "Lark: khóa thẻ duyệt thư từ chối": _c(15, 3),
      "HR đồng ý gửi?": _c(16, 2), "Soạn thư từ chối (HTML)": _c(17, 2), "Gửi thư từ chối": _c(19, 2)}),
    ("⑦ Cập nhật Lark sau khi HR duyệt", "Trạng thái hồ sơ (Đã mời PV / Đã gửi thư từ chối / Đã hủy thư) + nhật ký", 6,
     {"Lark: ghi kết quả HR": _c(20, 0), "Lark: nhật ký HR": _c(21, 0)}),
    ("⑨ Lịch phỏng vấn trên Lark", "Tạo sự kiện trong Lark Calendar, mời HR và người phỏng vấn (Lark tự nhắc lịch)", 4,
     {"Có giờ để tạo lịch?": _c(20, -3), "Lark: lịch của bot": _c(21, -3), "Lark: tạo lịch phỏng vấn": _c(22, -3),
      "Lark: tìm người phỏng vấn": _c(23, -3), "Lark: mời HR và người phỏng vấn": _c(24, -3),
      "Lark: gắn lịch vào hồ sơ": _c(25, -3), "Lark: báo chưa tạo được lịch": _c(21, -2)}),
    ("⑧ Báo HR trường hợp đặc biệt", "Email không phải hồ sơ, CV không đọc được, API lỗi", 1,
     {"Báo HR: cần xem email": _c(4, 5), "Lark: báo HR email cần xem": _c(5, 5), "Báo HR: cần xem tay": _c(7, 5),
      "Báo HR: lỗi API": _c(8, 5)}),
]


def arrange(wf: dict) -> dict:
    """Đặt node theo LAYOUT và vẽ ô ghi chú bao quanh từng khu (bỏ ghi chú cũ trước khi vẽ lại)."""
    wf["nodes"] = [n for n in wf["nodes"] if n["type"] != "n8n-nodes-base.stickyNote"]
    by_name = {n["name"]: n for n in wf["nodes"]}
    notes = []
    for i, (title, desc, color, places) in enumerate(LAYOUT):
        pts = []
        for name, pos in places.items():
            if name in by_name:
                by_name[name]["position"] = pos
                pts.append(pos)
        if not pts:
            continue
        x0, y0 = min(p[0] for p in pts), min(p[1] for p in pts)
        x1, y1 = max(p[0] for p in pts), max(p[1] for p in pts)
        notes.append({"parameters": {"content": f"## {title}\n{desc}", "width": x1 - x0 + 200,
                                     "height": y1 - y0 + 230, "color": color},
                      "id": f"note-{i}", "name": f"Ghi chú {i + 1}", "type": "n8n-nodes-base.stickyNote",
                      "typeVersion": 1, "position": [x0 - 50, y0 - 110]})
    wf["nodes"] = notes + wf["nodes"]
    return wf


def localize(wf: dict, workflow_id: str | None, creds: dict, hr_email: str | None, from_email: str | None,
             lark: dict | None = None, approval: str = "lark") -> dict:
    """Bản dùng trên máy này: gắn credential (theo id trong n8n), điền email, giữ id workflow để import đè.
    lark = {"app", "tables": [hồ sơ, điểm, nhật ký], "receiver": "email:..." | "chat_id:...", "cred"}: điền mã
    Base và BẬT các node Lark. Bản này có email thật nên lưu ở *.local.json và không đưa lên git."""
    wf = json.loads(json.dumps(wf))
    if workflow_id:
        wf["id"] = workflow_id
    if lark and lark.get("app"):
        values = {LARK_PH["app"]: lark["app"]}
        values.update(zip([LARK_PH[T_PROFILE], LARK_PH[T_CRITERIA], LARK_PH[T_LOG]], lark.get("tables") or []))
        values.update(zip([LARK_PH[T_POSITION], LARK_PH[T_POS_CRITERIA]], lark.get("position_tables") or []))
        kind, _, who = (lark.get("receiver") or "email:").partition(":")
        values[LARK_PH["receiver"]] = who
        values[LARK_PH["receiver_kind"]] = kind
        values[LARK_PH["pending_view"]] = lark.get("pending_view") or ""
        values[LARK_PH["domain"]] = lark.get("domain") or ""
        for n in wf["nodes"]:
            if n["type"] != LARK_TYPE:
                continue
            text = json.dumps(n["parameters"], ensure_ascii=False)
            for ph, v in values.items():
                text = text.replace(ph, v)
            n["parameters"] = json.loads(text)
            if n["parameters"].get("resource") == "message":
                n["parameters"]["receive_id_type"] = kind
            if lark.get("cred"):
                n["credentials"] = {"larkApi": lark["cred"]}
            n["disabled"] = not (lark.get("tables") and who) if n["parameters"].get("operation") != "createTable" else False
            if n["name"] == "Lark: tìm người phỏng vấn" and not lark.get("position_tables"):
                n["disabled"] = True  # chưa có bảng Vị trí tuyển dụng: bỏ qua, lịch vẫn tạo và chỉ mời HR
        if approval == "lark" and lark.get("tables") and who:
            lark_approvals(wf, kind, who, lark.get("cred"), lark.get("app"), (lark.get("tables") or [None])[0])
            arrange(wf)
    for n in wf["nodes"]:
        key = CRED_KEY.get(n["type"])
        if key and creds.get(key):
            n["credentials"] = {key: creds[key]}
        if n["name"] == SPLIT:
            code = n["parameters"]["jsCode"]
            if hr_email:
                code = code.replace("HR_NHAN_EMAIL_DUYET@example.com", hr_email)
            if from_email:
                code = code.replace("GMAIL_DU_AN@gmail.com", from_email)
            n["parameters"]["jsCode"] = code
    return wf


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Tạo workflow n8n; thêm tham số để tạo bản .local.json đã gắn credential")
    ap.add_argument("--workflow-id")
    ap.add_argument("--api-cred", help="id:tên credential Header Auth")
    ap.add_argument("--imap-cred", help="id:tên credential IMAP")
    ap.add_argument("--smtp-cred", help="id:tên credential SMTP")
    ap.add_argument("--hr-email")
    ap.add_argument("--from-email")
    ap.add_argument("--lark-app", help="app_token của Base (đoạn sau /base/ trong link)")
    ap.add_argument("--lark-tables", help="mã 3 bảng Hồ sơ,Điểm tiêu chí,Nhật ký (in ra ở node 'Mã các bảng')")
    ap.add_argument("--lark-receiver", help="người nhận thông báo: email:ten@congty.vn hoặc chat_id:oc_...")
    ap.add_argument("--lark-cred", help="id:tên credential Lark (larkApi) trong n8n")
    ap.add_argument("--lark-domain", default="", help="tên miền Lark của công ty, ví dụ congty.sg.larksuite.com "
                                                       "(để nút mở bảng trên Base)")
    ap.add_argument("--lark-position-tables", help="mã 2 bảng Vị trí tuyển dụng,Tiêu chí vị trí")
    ap.add_argument("--positions-workflow-id", help="id workflow Vị trí mới trong n8n (để import đè)")
    ap.add_argument("--reminder-workflow-id", default="NhacHRChoDuyet01", help="id workflow Nhắc HR trong n8n")
    ap.add_argument("--lark-pending-view", default="", help="mã view 'Chờ HR xử lý' của bảng Hồ sơ (nút trên thẻ nhắc)")
    ap.add_argument("--approval", choices=["lark", "email"], default="lark",
                    help="HR duyệt qua tin nhắn Lark (mặc định khi Lark đã bật) hay qua email")
    args = ap.parse_args()

    wf, setup = build(), build_setup()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(wf, ensure_ascii=False, indent=2), encoding="utf-8")
    SETUP_OUT.write_text(json.dumps(setup, ensure_ascii=False, indent=2), encoding="utf-8")
    names = {n["name"] for n in wf["nodes"]}
    dangling = [d["node"] for outs in wf["connections"].values() for o in outs["main"] for d in o if d["node"] not in names]
    print(f"{OUT} | {len(wf['nodes'])} node | liên kết hỏng: {dangling or 'không'}")
    print(f"{SETUP_OUT} | {len(setup['nodes'])} node")

    def cred(s):
        if not s:
            return None
        cid, name = s.split(":", 1)
        return {"id": cid, "name": name}

    creds = {"httpHeaderAuth": cred(args.api_cred), "imap": cred(args.imap_cred), "smtp": cred(args.smtp_cred)}
    lark = {"app": args.lark_app, "tables": args.lark_tables.split(",") if args.lark_tables else [],
            "receiver": args.lark_receiver, "cred": cred(args.lark_cred), "domain": args.lark_domain,
            "position_tables": args.lark_position_tables.split(",") if args.lark_position_tables else [],
            "pending_view": args.lark_pending_view}
    positions = build_positions()
    POSITIONS_OUT.write_text(json.dumps(positions, ensure_ascii=False, indent=2), encoding="utf-8")
    pnames = {n["name"] for n in positions["nodes"]}
    pdang = [d["node"] for outs in positions["connections"].values() for o in outs["main"] for d in o
             if d["node"] not in pnames]
    print(f"{POSITIONS_OUT} | {len(positions['nodes'])} node | liên kết hỏng: {pdang or 'không'}")
    if args.lark_app and lark["position_tables"]:
        plocal = POSITIONS_OUT.with_name("positions.local.json")
        plocal.write_text(json.dumps(localize(positions, args.positions_workflow_id, creds, None, None, lark),
                                     ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{plocal} | Lark: bật")
    reminder = build_reminder()
    REMINDER_OUT.write_text(json.dumps(reminder, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{REMINDER_OUT} | {len(reminder['nodes'])} node")
    if args.lark_app and lark["tables"] and args.lark_receiver:
        rlocal = REMINDER_OUT.with_name("reminder.local.json")
        rlocal.write_text(json.dumps(localize(reminder, args.reminder_workflow_id, creds, None, None, lark),
                                     ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{rlocal} | Lark: bật")
    if any(creds.values()) or args.hr_email or args.from_email or args.workflow_id or args.lark_app:
        local = OUT.with_name("cv-screening.local.json")
        local.write_text(json.dumps(localize(wf, args.workflow_id, creds, args.hr_email, args.from_email, lark,
                                             args.approval),
                                    ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{local} | credential đã gắn: {[k for k, v in creds.items() if v]}"
              f" | Lark: {'bật' if lark['app'] and lark['tables'] and args.lark_receiver else 'tắt'}")
    if args.lark_app:
        setup_local = SETUP_OUT.with_name("lark-setup.local.json")
        setup_local.write_text(json.dumps(localize(setup, None, {}, None, None, lark), ensure_ascii=False, indent=2),
                               encoding="utf-8")
        print(f"{setup_local} | đã điền app_token, sẵn sàng tạo bảng")
