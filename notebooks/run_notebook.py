"""Chạy một notebook (.ipynb) bằng kernel Jupyter và LƯU KẾT QUẢ (chữ, bảng, ảnh biểu đồ) vào chính file đó,
kèm bản HTML để xem trên trình duyệt hoặc in làm phụ lục. Không cần nbconvert: dùng jupyter_client + ipykernel.

Chạy (trong thư mục dự án):  python notebooks\\run_notebook.py notebooks\\01_fcm_nhom_nang_luc.ipynb
"""
import html
import json
import sys
from datetime import datetime
from pathlib import Path

from jupyter_client import KernelManager


def run(path: Path, timeout: int = 600) -> None:
    nb = json.loads(path.read_text(encoding="utf-8"))
    km = KernelManager(kernel_name="python3")
    km.start_kernel(cwd=str(path.parent))
    kc = km.client()
    kc.start_channels()
    kc.wait_for_ready(timeout=120)
    count = 0
    try:
        for cell in nb["cells"]:
            if cell["cell_type"] != "code":
                continue
            count += 1
            msg_id = kc.execute("".join(cell["source"]))
            outputs = []
            while True:
                msg = kc.get_iopub_msg(timeout=timeout)
                if msg["parent_header"].get("msg_id") != msg_id:
                    continue
                t, c = msg["msg_type"], msg["content"]
                if t == "stream":
                    if outputs and outputs[-1]["output_type"] == "stream" and outputs[-1]["name"] == c["name"]:
                        outputs[-1]["text"] += c["text"]
                    else:
                        outputs.append({"output_type": "stream", "name": c["name"], "text": c["text"]})
                elif t in ("display_data", "execute_result"):
                    out = {"output_type": t, "data": c["data"], "metadata": c.get("metadata", {})}
                    if t == "execute_result":
                        out["execution_count"] = count
                    outputs.append(out)
                elif t == "error":
                    outputs.append({"output_type": "error", "ename": c["ename"], "evalue": c["evalue"],
                                    "traceback": c["traceback"]})
                elif t == "status" and c["execution_state"] == "idle":
                    break
            cell["outputs"], cell["execution_count"] = outputs, count
            if any(o["output_type"] == "error" for o in outputs):
                raise RuntimeError(f"Ô code thứ {count} lỗi: {outputs[-1].get('evalue')}")
    finally:
        kc.stop_channels()
        km.shutdown_kernel(now=True)
    nb.setdefault("metadata", {})["da_chay_luc"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    path.write_text(json.dumps(nb, ensure_ascii=False, indent=1), encoding="utf-8")
    path.with_suffix(".html").write_text(to_html(nb, path.stem), encoding="utf-8")
    print(f"Đã chạy {count} ô code: {path} (+ .html)")


def _text(v):
    return "".join(v) if isinstance(v, list) else v


def to_html(nb: dict, title: str) -> str:
    """HTML đơn giản: ô markdown hiển thị dạng chữ, ô code kèm kết quả (bảng, ảnh nhúng base64)."""
    import re

    def md(src: str) -> str:
        out = []
        for line in src.splitlines():
            e = html.escape(line)
            e = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", e)
            e = re.sub(r"`(.+?)`", r"<code>\1</code>", e)
            h = re.match(r"(#+)\s+(.*)", e)
            out.append(f"<h{len(h.group(1))}>{h.group(2)}</h{len(h.group(1))}>" if h else
                       (f"<li>{e[2:]}</li>" if e.startswith("- ") else f"<p>{e}</p>" if e else ""))
        return "\n".join(out)

    parts = [f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title><style>"
             "body{font-family:'Times New Roman',serif;max-width:1000px;margin:24px auto;padding:0 16px;color:#1F2A3D}"
             "pre{background:#F4F6FA;padding:10px;overflow-x:auto;font-size:13px;border-left:3px solid #003DA4}"
             ".out{background:#fff;border-left:3px solid #9AA3AF;padding:4px 10px;margin:6px 0 18px}"
             "img{max-width:100%} table{border-collapse:collapse;font-size:13px} td,th{border:1px solid #ccc;"
             "padding:3px 6px} .n{color:#9AA3AF;font-size:12px}</style></head><body>",
             f"<p class='n'>Chạy lúc {nb.get('metadata', {}).get('da_chay_luc', '')}</p>"]
    for cell in nb["cells"]:
        src = _text(cell["source"])
        if cell["cell_type"] == "markdown":
            parts.append(md(src))
            continue
        parts.append(f"<p class='n'>In [{cell.get('execution_count')}]:</p><pre>{html.escape(src)}</pre>")
        for o in cell.get("outputs", []):
            if o["output_type"] == "stream":
                parts.append(f"<div class='out'><pre>{html.escape(_text(o['text']))}</pre></div>")
            elif o["output_type"] in ("display_data", "execute_result"):
                d = o["data"]
                if "image/png" in d:
                    parts.append(f"<div class='out'><img src='data:image/png;base64,{_text(d['image/png'])}'></div>")
                elif "text/html" in d:
                    parts.append(f"<div class='out'>{_text(d['text/html'])}</div>")
                elif "text/plain" in d:
                    parts.append(f"<div class='out'><pre>{html.escape(_text(d['text/plain']))}</pre></div>")
    parts.append("</body></html>")
    return "\n".join(parts)


if __name__ == "__main__":
    for p in sys.argv[1:]:
        run(Path(p).resolve())
