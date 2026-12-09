"""Test phần Lark: cấu trúc bảng, bản ghi đúng tên trường, node Lark trong workflow n8n. KHÔNG gọi API."""
import json
import sys
from pathlib import Path

from src.lark import ATTACHMENT, LINK, SCHEMA, T_CRITERIA, T_LOG, T_PROFILE, screening_payload, table_body

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build_n8n_workflow as bw  # noqa: E402

FINAL = {"cv_id": "cv_x", "job_id": "DA", "status": "draft_waiting_hr", "seconds": 50.2,
         "steps": [{"node": "parse", "read_method": "vision"}], "feedback": {"hr_summary": "tóm tắt"},
         "result": {"total": 51.67, "decision": "reject_flag", "required_zero": ["DA3"], "flagged_criteria": [],
                    "model": "gpt-4o-mini", "usage": {"input_tokens": 10, "output_tokens": 5},
                    "review": {"reviewed": 2},
                    "criteria": [{"criterion_id": "DA1", "name": "SQL", "type": "required", "weight": 20, "score": 3,
                                  "method": "llm", "review": {"reviewer_score": 3}},
                                 {"criterion_id": "DA3", "name": "API", "type": "required", "weight": 15, "score": 0,
                                  "method": "no_evidence"}],
                    "explanation": {"text": "giải thích", "contributions": [
                        {"criterion_id": "DA1", "points": 20, "shap": 10, "evidence": "Viết truy vấn", "missing_for_next": ""}],
                        "counterfactual_to_pass": [{"changes": [{"criterion_id": "DA3", "from": 0, "to": 2}]}]}}}


def test_payload_uses_exactly_the_schema_field_names():
    p = screening_payload(FINAL)
    names = {t: {f[0] for f in fields} for t, fields in SCHEMA.items()}
    assert set(p["record"]) <= names[T_PROFILE]
    assert all(set(row) <= names[T_CRITERIA] for row in p["criteria"])
    assert set(p["log"]) <= names[T_LOG]


def test_payload_values():
    p = screening_payload(FINAL)
    r, c = p["record"], p["criteria"]
    assert r["Đề xuất AI"] == "Không đạt (thiếu tiêu chí bắt buộc)" and r["Trạng thái"] == "Chờ duyệt"
    assert r["Phản thực"] == "DA3 0→2" and r["Reviewer chấm lại"] and r["Cách đọc CV"] == "vision"
    assert isinstance(r["Ngày nộp"], int) and r["Ngày nộp"] > 1.7e12  # Lark nhận ngày giờ dạng mili giây
    assert c[0]["Điểm Reviewer"] == 3 and c[0]["Câu trích bằng chứng"] == "Viết truy vấn"
    assert c[1]["Cách chấm"] == "Không có bằng chứng" and "Điểm Reviewer" not in c[1]
    assert p["card"]["header"]["template"] == "grey"
    assert "Ứng viên" not in r and "Email" not in r  # tên, email do n8n thêm, API không có


def test_manual_review_payload_without_result():
    p = screening_payload({"cv_id": "cv_y", "job_id": "BA", "status": "manual_review", "feedback": {"hr_summary": "x"}})
    assert p["record"]["Trạng thái"] == "Cần xem tay" and p["criteria"] == [] and "Không chấm" in p["log"]["Sự kiện"]


def test_link_fields_point_to_profile_table():
    body = table_body(T_CRITERIA, "tblHOSO")["table"]
    link = next(f for f in body["fields"] if f["type"] == LINK)
    assert link["property"] == {"table_id": "tblHOSO", "multiple": False}
    assert body["fields"][0]["field_name"] == "Tiêu chí"


def _built():
    bw.nodes.clear()
    bw.connections.clear()
    return bw.build()


def test_lark_nodes_are_disabled_until_configured():
    wf = _built()
    lark = [n for n in wf["nodes"] if n["type"] == bw.LARK_TYPE]
    assert len(lark) == 15 and all(n["disabled"] and n["onError"] == "continueRegularOutput" for n in lark)


def test_nodes_after_batch_write_run_once():
    # Ghi 9 dòng điểm trả ra 9 item: Nhật ký và thẻ báo HR phải chạy một lần (lỗi gặp khi chạy thật 07/11/2026)
    lark = {n["name"]: n for n in _built()["nodes"] if n["type"] == bw.LARK_TYPE}
    assert lark["Lark: ghi nhật ký"].get("executeOnce") and lark["Lark: báo HR hồ sơ mới"].get("executeOnce")
    assert not lark["Lark: ghi điểm tiêu chí"].get("executeOnce")


def test_localize_fills_base_ids_and_enables_lark():
    wf = bw.localize(_built(), None, {}, None, None,
                     {"app": "bascAPP", "tables": ["tblA", "tblB", "tblC"], "receiver": "chat_id:oc_123",
                      "cred": {"id": "c1", "name": "Lark"}})
    lark = {n["name"]: n for n in wf["nodes"] if n["type"] == bw.LARK_TYPE}
    create = lark["Lark: tạo hồ sơ"]
    assert not create["disabled"] and create["credentials"] == {"larkApi": {"id": "c1", "name": "Lark"}}
    assert create["parameters"]["app_token"]["value"] == "bascAPP" and create["parameters"]["table_id"]["value"] == "tblA"
    assert lark["Lark: ghi điểm tiêu chí"]["parameters"]["table_id"]["value"] == "tblB"
    msg = lark["Lark: báo HR hồ sơ mới"]["parameters"]
    assert msg["receive_id_type"] == "chat_id" and msg["receive_id"]["value"] == "oc_123"
    # Chưa khai báo bảng Vị trí tuyển dụng: node tìm người phỏng vấn tắt (chỉ mời HR), các node đang bật đã đủ mã
    assert lark["Lark: tìm người phỏng vấn"]["disabled"]
    assert "LARK_" not in json.dumps([n for n in wf["nodes"] if not n.get("disabled")], ensure_ascii=False)


def test_setup_workflow_creates_three_tables_in_order():
    setup = bw.build_setup()
    names = [n["name"] for n in setup["nodes"]]
    assert names[1:4] == [f"Tạo bảng {t}" for t in (T_PROFILE, T_CRITERIA, T_LOG)]
    assert "__HO_SO__" in setup["nodes"][2]["parameters"]["body"]  # thay bằng table_id lúc chạy


def test_hr_approvals_move_to_lark_when_lark_is_on():
    """Lark bật: mỗi bước HR duyệt thành thẻ Lark có nút -> node Wait -> node mang tên cũ trả đúng dạng dữ liệu của
    node email ({data: {approved}} / {data: {text}}), nên các bước sau (tham chiếu theo tên) giữ nguyên."""
    lark = {"app": "bascAPP", "tables": ["tblA", "tblB", "tblC"], "receiver": "open_id:ou_1",
            "cred": {"id": "c1", "name": "Lark"}}
    wf = bw.localize(_built(), None, {}, None, None, lark)
    nodes, conns = {n["name"]: n for n in wf["nodes"]}, wf["connections"]
    for name in bw.LARK_APPROVAL:
        short = name.removeprefix("HR ")
        ask, wait = nodes[f"Lark: hỏi {short}"], nodes[f"Chờ HR: {short}"]
        assert ask["type"] == bw.LARK_TYPE and ask["parameters"]["msg_type"] == "interactive"
        assert ask["parameters"]["receive_id_type"] == "open_id" and ask["credentials"] == {"larkApi": lark["cred"]}
        assert wait["type"] == "n8n-nodes-base.wait" and wait.get("webhookId")
        assert nodes[name]["type"] == "n8n-nodes-base.code"
        # thẻ -> ghi "Bước chờ" lên hồ sơ -> chờ (Wait)
        mark = conns[ask["name"]]["main"][0][0]["node"]
        assert mark.startswith("Lark: ghi bước chờ") and conns[mark]["main"][0][0]["node"] == wait["name"]
        assert conns[wait["name"]]["main"][0][0]["node"] == name
        # Bấm xong: thẻ được khóa (bỏ nút, ghi lựa chọn), chạy song song với bước kế tiếp
        lock = nodes[f"Lark: khóa thẻ {short}"]
        assert lock["parameters"]["operation"] == "updateMessageCard" and ask["name"] in lock["parameters"]["message_id"]
        assert lock["name"] in [d["node"] for d in conns[name]["main"][0]] and len(conns[name]["main"][0]) == 2
        assert "update_multi: true" in ask["parameters"]["content"]
        assert not any(d["node"] == name for src, o in conns.items() if src != wait["name"]
                       for outs in o["main"] for d in outs)
    assert nodes["Chờ HR: duyệt thư mời"]["parameters"]["resume"] == "form"
    assert "resumeFormUrl" in nodes["Lark: hỏi duyệt thư mời"]["parameters"]["content"]
    fields = nodes["Chờ HR: duyệt thư mời"]["parameters"]["formFields"]["values"]
    assert fields[0]["fieldType"] == "radio" and "Không gửi (hủy thư)" in str(fields[0]["fieldOptions"])
    assert "approved=true" in nodes["Lark: hỏi chọn kết quả"]["parameters"]["content"]
    assert conns["Kết quả sàng lọc"]["main"][1][0]["node"] == "Lark: hỏi chọn kết quả"
    assert not [n for n in wf["nodes"] if n["type"].endswith("emailSend") and n["parameters"].get("operation") == "sendAndWait"]
    # Chọn giữ email, hoặc Lark chưa đủ thông tin: vẫn duyệt qua email
    for wf2 in (bw.localize(_built(), None, {}, None, None, lark, approval="email"),
                bw.localize(_built(), None, {}, None, None, {**lark, "receiver": None})):
        assert all(n["type"].endswith("emailSend") for n in wf2["nodes"] if n["name"] in bw.LARK_APPROVAL)


def test_cv_file_is_attached_to_profile():
    """Hồ sơ trên Lark có cột File CV: lấy lại file từ node Gắn lại file CV -> tải lên Base -> gắn vào dòng."""
    assert ("File CV", ATTACHMENT, None) in SCHEMA[T_PROFILE]
    wf = bw.localize(_built(), None, {}, None, None,
                     {"app": "bascAPP", "tables": ["tblA", "tblB", "tblC"], "receiver": "open_id:ou_1", "cred": None})
    nodes, conns = {n["name"]: n for n in wf["nodes"]}, wf["connections"]
    up = nodes["Lark: tải CV lên"]["parameters"]
    assert up["parent_type"] == "bitable_file" and up["parent_node"] == "bascAPP" and up["file_binary_field"] == "cv"
    assert "Gắn lại file CV" in nodes["Lấy lại file CV"]["parameters"]["jsCode"]
    assert "'File CV'" in nodes["Lark: gắn CV vào hồ sơ"]["parameters"]["body"]
    assert "Lấy lại file CV" in [d["node"] for d in conns["Lark: tạo hồ sơ"]["main"][0]]
    assert conns["Lark: tải CV lên"]["main"][0][0]["node"] == "Lark: gắn CV vào hồ sơ"


def test_rubric_draft_card_has_buttons_and_locks_after_choice():
    """Rubric nháp: thẻ có danh sách tiêu chí + nút mở Base + nút duyệt/soạn lại (form); chỉ áp dụng khi vị trí
    còn "Chờ HR duyệt", rồi khóa thẻ."""
    bw.nodes.clear()
    bw.connections.clear()
    wf = bw.localize(bw.build_positions(), None, {}, None, None,
                     {"app": "bascAPP", "tables": ["t1", "t2", "t3"], "position_tables": ["tblPOS", "tblCRIT"],
                      "receiver": "open_id:ou_1", "cred": None, "domain": "congty.sg.larksuite.com"})
    nodes, conns = {n["name"]: n for n in wf["nodes"]}, wf["connections"]
    card = nodes["Lark: báo HR rubric nháp"]["parameters"]
    assert card["msg_type"] == "interactive" and "resumeFormUrl" in card["content"]
    assert "https://congty.sg.larksuite.com/base/bascAPP?table=tblCRIT" in card["content"]
    assert nodes["Chờ HR: duyệt rubric"]["parameters"]["resume"] == "form"
    chain = ["Lark: báo HR rubric nháp", "Chờ HR: duyệt rubric", "HR duyệt rubric",
             "Lark: trạng thái vị trí hiện tại", "Vị trí còn chờ duyệt?"]
    for a, b in zip(chain, chain[1:]):
        assert conns[a]["main"][0][0]["node"] == b
    assert conns["Vị trí còn chờ duyệt?"]["main"][0][0]["node"] == "Lark: ghi quyết định rubric"
    assert conns["Vị trí còn chờ duyệt?"]["main"][1][0]["node"] == "Lark: khóa thẻ rubric"
    assert nodes["Lark: khóa thẻ rubric"]["parameters"]["operation"] == "updateMessageCard"


def test_interview_event_for_lark_calendar():
    from datetime import datetime

    from src.emails import VN
    from src.lark import INTERVIEW_REMINDERS, interview_event
    start = datetime(2026, 12, 1, 9, 0, tzinfo=VN)
    ev = interview_event(start, 60, "Data Analyst (Intern)", "cv_abc", "An", {"name": "Yspace", "address": "110B"})
    assert ev["start_time"] == {"timestamp": str(int(start.timestamp())), "timezone": "Asia/Ho_Chi_Minh"}
    assert int(ev["end_time"]["timestamp"]) - int(ev["start_time"]["timestamp"]) == 3600
    assert ev["summary"] == "Phỏng vấn An – Data Analyst (Intern)" and "cv_abc" in ev["description"]
    assert ev["reminders"] == [{"minutes": m} for m in INTERVIEW_REMINDERS] and ev["visibility"] == "private"
    assert ev["location"]["address"] == "110B"
    assert interview_event(start, 30, "BA", "cv_x")["summary"].startswith("Phỏng vấn ứng viên")
    assert "location" not in interview_event(start, 30, "BA", "cv_x")


def test_schema_has_interviewer_and_calendar_columns():
    from src.lark import T_POSITION, URL, USER
    pos = {n: (t, p) for n, t, p in SCHEMA[T_POSITION]}
    assert pos["Người phỏng vấn"] == (USER, {"multiple": True})
    assert dict((n, t) for n, t, _ in SCHEMA[T_PROFILE])["Lịch phỏng vấn"] == URL


def test_invite_creates_lark_calendar_event_and_invites_hr():
    lark = {"app": "AppTok", "tables": ["tP", "tC", "tL"], "position_tables": ["tPos", "tPosC"],
            "receiver": "open_id:ou_hr", "cred": {"id": "c1", "name": "Lark"}}
    wf = bw.localize(_built(), None, {}, None, None, lark)
    by = {n["name"]: n for n in wf["nodes"]}
    names = ["Có giờ để tạo lịch?", "Lark: lịch của bot", "Lark: tạo lịch phỏng vấn", "Lark: tìm người phỏng vấn",
             "Lark: mời HR và người phỏng vấn", "Lark: gắn lịch vào hồ sơ", "Lark: báo chưa tạo được lịch"]
    assert all(n in by for n in names)
    nxt = lambda a, i=0: [d["node"] for d in wf["connections"][a]["main"][i]]
    assert "Có giờ để tạo lịch?" in nxt("Gửi thư mời") and "Lark: ghi kết quả HR" in nxt("Gửi thư mời")
    assert nxt("Có giờ để tạo lịch?", 0) == ["Lark: lịch của bot"]
    assert nxt("Có giờ để tạo lịch?", 1) == ["Lark: báo chưa tạo được lịch"]
    for a, b in zip(names[1:5], names[2:6]):
        assert nxt(a) == [b]
    for n in names[1:]:
        assert not by[n].get("disabled") and by[n]["credentials"] == {"larkApi": lark["cred"]}
    att = by["Lark: mời HR và người phỏng vấn"]["parameters"]
    assert "'open_id'" in att["attendees"] and "'ou_hr'" in att["attendees"] and "Người phỏng vấn" in att["attendees"]
    assert "LARK_" not in json.dumps([by[n]["parameters"] for n in names], ensure_ascii=False)
    assert by["Lark: tìm người phỏng vấn"]["parameters"]["table_id"]["value"] == "tPos"
    assert "lark_event" in by["Lark: tạo lịch phỏng vấn"]["parameters"]["body"]
    # Thử biểu thức danh sách khách mời bằng Node.js nếu có: HR + 2 người phỏng vấn, bỏ trùng HR
    import shutil
    import subprocess
    if shutil.which("node"):
        expr = att["attendees"][len("={{ "):-len(" }}")].replace("$json", "j")
        js = "const j = { items: [{ fields: { 'Người phỏng vấn': [{ id: 'ou_a' }, { id: 'ou_hr' }, { id: 'ou_b' }] } }] };" \
             f"console.log({expr});"
        out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8").stdout)
        assert out == [{"type": "user", "user_id": "ou_hr"}, {"type": "user", "user_id": "ou_a"},
                       {"type": "user", "user_id": "ou_b"}]


def test_approval_writes_stage_and_link_for_reminder_buttons():
    lark = {"app": "AppTok", "tables": ["tP", "tC", "tL"], "receiver": "open_id:ou_hr", "cred": {"id": "c", "name": "L"}}
    wf = bw.localize(_built(), None, {}, None, None, lark)
    by, conns = {n["name"]: n for n in wf["nodes"]}, wf["connections"]
    for name, stage in bw.STAGE.items():
        short = name.removeprefix("HR ")
        mark = by[f"Lark: ghi bước chờ {short}"]
        assert [d["node"] for d in conns[f"Lark: hỏi {short}"]["main"][0]] == [mark["name"]]
        assert [d["node"] for d in conns[mark["name"]]["main"][0]] == [f"Chờ HR: {short}"]
        body = mark["parameters"]["body"]
        assert f"'Bước chờ': '{stage}'" in body and mark["parameters"]["table_id"]["value"] == "tP"
        assert ("resumeFormUrl" if "form" in bw.LARK_APPROVAL[name] else "$execution.resumeUrl") in body
        assert mark["onError"] == "continueRegularOutput" and not mark.get("disabled")
    names = {n for n, _, _ in bw.SCHEMA[bw.T_PROFILE]} if hasattr(bw, "SCHEMA") else None
    from src.lark import SCHEMA as S, T_PROFILE as TP
    assert {"Bước chờ", "Link duyệt"} <= {n for n, _, _ in S[TP]}
