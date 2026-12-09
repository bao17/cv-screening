"""Chuẩn bị bộ CV thí nghiệm: đọc file (PDF/DOCX), trích hồ sơ bằng Parser, lưu logs/parsed/<cv_id>.json.

CV đặt trong data/eval/cv/ (không đưa lên git). Vị trí ứng tuyển của từng CV ghi trong data/eval/manifest.json:
    {"cv_id_hoac_ten_file_khong_duoi": ["DA"], "cv_khac": ["BA", "DA"]}
CV chưa có trong manifest thì được thêm vào với vị trí rỗng để bạn điền.

Xem trước (không API):  .venv\\Scripts\\python scripts\\prepare_cvs.py
Chạy (TỐN API: Parser, đọc ảnh nếu PDF toàn ảnh): .venv\\Scripts\\python scripts\\prepare_cvs.py --yes
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config  # noqa: E402
from src.parser import extract_profile, extract_text, not_verbatim, vision_transcribe  # noqa: E402

EVAL_DIR = config.DATA_DIR / "eval"
CV_DIR = EVAL_DIR / "cv"
MANIFEST = EVAL_DIR / "manifest.json"
PARSED = config.LOGS_DIR / "parsed"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--yes", action="store_true", help="Cho phép gọi API")
    ap.add_argument("--force", action="store_true", help="Parse lại cả CV đã có kết quả")
    args = ap.parse_args()

    files = sorted(p for p in CV_DIR.glob("*") if p.suffix.lower() in (".pdf", ".docx"))
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}
    for f in files:
        manifest.setdefault(f.stem, [])
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    todo = [f for f in files if args.force or not (PARSED / f"{f.stem}.json").exists()]
    print(f"{len(files)} CV trong {CV_DIR}, cần parse {len(todo)} | Parser: {config.PARSER_MODEL}"
          f" | đọc PDF ảnh: {config.VISION_MODEL if config.VISION_OCR != 'off' else 'tắt'}")
    missing_job = [k for k, v in manifest.items() if not v]
    if missing_job:
        print(f"Chưa ghi vị trí trong {MANIFEST.name}: {missing_job}")
    if not args.yes:
        print("Chưa gọi API. Thêm --yes để chạy.")
        return
    PARSED.mkdir(parents=True, exist_ok=True)
    for f in todo:
        doc = extract_text(f, transcriber=vision_transcribe if config.VISION_OCR != "off" else None)
        if doc.needs_ocr or not doc.looks_like_cv:
            print(f"  BỎ QUA {f.name}: {' '.join(doc.notes)}")
            continue
        profile, usage = extract_profile(doc.text)
        out = {"source": str(f), "layout": doc.layout, "read_method": doc.method, "vision_usage": doc.usage,
               "usage": usage, "not_verbatim": not_verbatim(profile, doc.text), "text": doc.text,
               "profile": profile.model_dump()}
        (PARSED / f"{f.stem}.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  {f.name}: {doc.method}, {usage['input_tokens']}/{usage['output_tokens']} token,"
              f" {len(out['not_verbatim'])} dòng không nguyên văn")


if __name__ == "__main__":
    main()
