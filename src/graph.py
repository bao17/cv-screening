"""Orchestrator: nối các agent thành một đồ thị LangGraph.

    START -> parse --(không đọc được chữ dù đã tự OCR, hoặc file không giống CV)--> manual_review -> END
               \\-> index -> retrieve -> assess --(có tiêu chí kém chắc chắn)--> review --> explain
                                               \\-(chắc chắn)-------------------------> explain
             explain --(đạt / không đạt)--> feedback -> END
                     \\-(sát ngưỡng / bị gắn cờ)-> hr_review -> END

- parse    : Parsing Agent (đọc file, LLM trích hồ sơ). Dùng lại kết quả đã parse nếu có (không tốn API).
- index    : cắt đoạn theo dòng, embedding, lưu ChromaDB. Bỏ qua nếu kho đã khớp (không tốn API).
- retrieve : Retriever lai cho mọi tiêu chí (vector câu hỏi đã cache).
- assess   : Assessor + Validator + chấm lại + tổng điểm; các tiêu chí chấm song song.
- review   : điều phối theo độ chắc chắn: chỉ tiêu chí kém chắc chắn hoặc đủ sức đổi kết quả mới được
             Reviewer Agent (model khác) chấm lại độc lập; bất đồng có ảnh hưởng thì chuyển HR.
- explain  : Explainer Agent: SHAP từng tiêu chí, phản thực, bằng chứng (không API).
- feedback : Feedback Agent soạn BẢN NHÁP email đậu/rớt (chờ HR duyệt, không tự gửi).
- hr_review: ca sát ngưỡng hoặc bị gắn cờ: chỉ tóm tắt cho HR, email soạn sau khi HR quyết định.

Mỗi node ghi thời gian và token vào state["steps"] để phục vụ mục 4.3. Mọi thành phần gọi API được
truyền qua Deps để test bằng bản giả.

Xem kế hoạch (KHÔNG API): .venv\\Scripts\\python -m src.graph data\\samples\\cv_002_ba.pdf BA
Chạy thật (TỐN API):      .venv\\Scripts\\python -m src.graph data\\samples\\cv_002_ba.pdf BA --model gpt-4o-mini --yes
"""
import argparse
import json
import operator
import time
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Annotated, Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from src import config
from src.candidate import contact_from_text
from src.agents.explainer import explain, load_results, reference_scores
from src.agents.feedback import draft_feedback, hr_summary, collect_points, outcome_of
from src.agents.reviewer import review_case, review_targets
from src.indexer import GRANULARITY, build_chunks, embed_texts, get_collection, store_chunks
from src.parser import CVProfile, extract_profile, extract_text, not_verbatim, vision_transcribe
from src.retriever import retrieve_all
from src.rubric import load_rubric, job_ids
from src.scoring import score_evidences

RUNS_DIR = config.LOGS_DIR / "runs"


class State(TypedDict, total=False):
    cv_path: str
    cv_id: str
    job_id: str
    status: str  # running | manual_review | waiting_hr_decision | draft_waiting_hr
    parsed: dict
    evidences: list
    result: dict
    feedback: dict
    steps: Annotated[list, operator.add]  # mỗi node thêm một dòng log


@dataclass
class Deps:
    """Các thành phần có thể thay bằng bản giả khi test. None = dùng bản thật (có thể TỐN API)."""
    extract_profile: Callable | None = None  # (text) -> (CVProfile, usage)
    transcribe: Callable | None = None       # (path) -> (text, usage): đọc PDF toàn ảnh bằng LLM thị giác
    vision_ocr: str = config.VISION_OCR      # auto | off (chỉ OCR cục bộ)
    embed: Callable | None = None            # (texts) -> (vectors, tokens)
    retrieve: Callable | None = None         # (cv_id, job_id) -> (evidences, tokens)
    assessor_runner: Any = None
    feedback_runner: Any = None
    feedback_mode: str = "template"          # template (không API) | llm
    model: str | None = None                 # model cho Assessor (mặc định MODEL_STRONG)
    reuse_parsed: bool = True
    parsed_dir: Path = config.LOGS_DIR / "parsed"
    chroma_path: Path | None = None
    review_mode: str = config.REVIEW_MODE    # auto: gọi Reviewer khi kém chắc chắn | off
    reviewer_runner: Any = None
    reviewer_model: str | None = None        # mặc định REVIEWER_MODEL (gpt-4o)
    parallel: int = config.PARALLEL_CRITERIA


def _step(name: str, t0: float, **info) -> dict:
    return {"node": name, "seconds": round(time.perf_counter() - t0, 2), **info}


def build_graph(deps: Deps | None = None):
    deps = deps or Deps()

    # ---------------- Các node ----------------
    def parse(state: State) -> dict:
        t0 = time.perf_counter()
        cv_id = state.get("cv_id") or Path(state["cv_path"]).stem
        out_path = Path(deps.parsed_dir) / f"{cv_id}.json"
        if deps.reuse_parsed and out_path.exists():
            parsed = json.loads(out_path.read_text(encoding="utf-8"))
            # Hồ sơ đọc trước 30/11/2026 chưa có thông tin liên hệ: đọc lại file bằng Docling (trên máy, không API)
            if "contact" not in parsed and parsed.get("read_method") == "docling" and Path(parsed.get("source", "")).exists():
                try:
                    parsed["contact"] = contact_from_text(extract_text(parsed["source"], transcriber=None).text)
                    out_path.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:  # noqa: BLE001 - thiếu thông tin liên hệ không làm hỏng lượt chấm
                    pass
            return {"cv_id": cv_id, "parsed": parsed, "status": "running",
                    "steps": [_step("parse", t0, reused=True, llm_calls=0)]}
        transcriber = None if deps.vision_ocr == "off" else (deps.transcribe or vision_transcribe)
        doc = extract_text(state["cv_path"], transcriber=transcriber)
        v = doc.usage  # token của bước đọc ảnh (chỉ có với PDF toàn ảnh)
        if doc.needs_ocr or not doc.looks_like_cv:  # không đọc được chữ, hoặc file không phải CV: chưa gọi LLM trích
            return {"cv_id": cv_id, "status": "manual_review",
                    "parsed": {"layout": doc.layout, "read_method": doc.method, "needs_ocr": doc.needs_ocr,
                               "looks_like_cv": doc.looks_like_cv, "notes": doc.notes, "vision_usage": v},
                    "steps": [_step("parse", t0, read_method=doc.method, needs_ocr=doc.needs_ocr,
                                    looks_like_cv=doc.looks_like_cv, llm_calls=v.get("calls", 0),
                                    input_tokens=v.get("input_tokens", 0), output_tokens=v.get("output_tokens", 0))]}
        profile, usage = (deps.extract_profile or extract_profile)(doc.text)
        parsed = {"source": doc.path, "layout": doc.layout, "read_method": doc.method, "needs_ocr": False,
                  "usage": usage, "vision_usage": v, "notes": doc.notes,
                  "not_verbatim": not_verbatim(profile, doc.text), "profile": profile.model_dump(),
                  # họ tên, SĐT, link cho HR (tìm bằng quy tắc, không gửi LLM); văn bản gốc không lưu
                  "contact": contact_from_text(doc.text)}
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"cv_id": cv_id, "parsed": parsed, "status": "running",
                "steps": [_step("parse", t0, reused=False, read_method=doc.method,
                                llm_calls=usage.get("calls", 1) + v.get("calls", 0),
                                input_tokens=usage.get("input_tokens", 0) + v.get("input_tokens", 0),
                                output_tokens=usage.get("output_tokens", 0) + v.get("output_tokens", 0))]}

    def index(state: State) -> dict:
        t0 = time.perf_counter()
        profile = CVProfile.model_validate(state["parsed"]["profile"])
        chunks = build_chunks(state["cv_id"], profile, GRANULARITY)
        col = get_collection(granularity=GRANULARITY, path=deps.chroma_path)
        stored = col.get(where={"cv_id": state["cv_id"]}, include=["documents"])
        if dict(zip(stored["ids"], stored["documents"])) == {c.id: c.text for c in chunks}:
            return {"steps": [_step("index", t0, reused=True, chunks=len(chunks), embedding_tokens=0)]}
        vectors, tokens = (deps.embed or embed_texts)([c.text for c in chunks])
        store_chunks(col, chunks, vectors)
        return {"steps": [_step("index", t0, reused=False, chunks=len(chunks), embedding_tokens=tokens)]}

    def retrieve(state: State) -> dict:
        t0 = time.perf_counter()
        # Retriever đọc đúng thư mục parse và kho vector mà hai node trước vừa ghi
        fn = deps.retrieve or (lambda cv, job: retrieve_all(cv, job, use_dense=True, allow_api=True,
                                                            parsed_dir=deps.parsed_dir, chroma_path=deps.chroma_path))
        evidences, tokens = fn(state["cv_id"], state["job_id"])
        return {"evidences": evidences,
                "steps": [_step("retrieve", t0, embedding_tokens=tokens,
                                no_evidence=[e.criterion_id for e in evidences if e.no_evidence])]}

    def assess(state: State) -> dict:
        t0 = time.perf_counter()
        rubric = load_rubric(state["job_id"])
        res = score_evidences(state["cv_id"], rubric, state["evidences"], model=deps.model,
                              runner=deps.assessor_runner, parallel=deps.parallel)
        u = res["usage"]
        return {"result": res, "steps": [_step("assess", t0, llm_calls=u["assessor_calls"],
                                               input_tokens=u["input_tokens"], output_tokens=u["output_tokens"],
                                               decision=res["decision"], total=res["total"],
                                               sequential_seconds=res["sequential_seconds"])]}

    def review(state: State) -> dict:
        t0 = time.perf_counter()
        rubric = load_rubric(state["job_id"])
        before = state["result"]["decision"]
        res = review_case(rubric, state["result"], state["evidences"], runner=deps.reviewer_runner,
                          model=deps.reviewer_model)
        rv = res["review"]
        return {"result": res, "steps": [_step("review", t0, llm_calls=rv["reviewed"],
                                               input_tokens=rv.get("usage", {}).get("input_tokens", 0),
                                               output_tokens=rv.get("usage", {}).get("output_tokens", 0),
                                               reviewed=[t["criterion_id"] for t in rv["targets"]],
                                               agreed=rv.get("agreed", 0), decision_before=before,
                                               decision=res["decision"])]}

    def explain_node(state: State) -> dict:
        t0 = time.perf_counter()
        rubric = load_rubric(state["job_id"])
        reference = reference_scores(rubric, load_results(state["job_id"], RUNS_DIR))
        exp = explain(rubric, state["result"], reference)
        return {"result": {**state["result"], "explanation": exp},
                "steps": [_step("explain", t0, llm_calls=0, reference=exp["reference"])]}

    def feedback(state: State) -> dict:
        t0 = time.perf_counter()
        res = state["result"]
        fb = draft_feedback(res, load_rubric(state["job_id"]).title, outcome_of(res["decision"]),
                            mode=deps.feedback_mode, runner=deps.feedback_runner)
        u = fb["usage"]
        return {"feedback": fb, "status": "draft_waiting_hr",
                "steps": [_step("feedback", t0, mode=fb["mode"], llm_calls=u.get("calls", 0),
                                input_tokens=u.get("input_tokens", 0), output_tokens=u.get("output_tokens", 0))]}

    def hr_review(state: State) -> dict:
        t0 = time.perf_counter()
        res = state["result"]
        strengths, gaps = collect_points(res)
        return {"feedback": {"status": "waiting_hr_decision", "email": None,
                             "hr_summary": hr_summary(res, strengths, gaps)},
                "status": "waiting_hr_decision", "steps": [_step("hr_review", t0, llm_calls=0)]}

    def manual_review(state: State) -> dict:
        t0 = time.perf_counter()
        notes = (state.get("parsed") or {}).get("notes") or ["Không đọc được nội dung CV, cần HR xem tay."]
        return {"feedback": {"status": "manual_review", "email": None, "hr_summary": " ".join(notes)},
                "steps": [_step("manual_review", t0, llm_calls=0)]}

    # ---------------- Định tuyến ----------------
    def after_parse(state: State) -> str:
        return "manual_review" if state.get("status") == "manual_review" else "index"

    def after_assess(state: State) -> str:
        # Điều phối theo độ chắc chắn: chỉ gọi Reviewer (tốn API) khi có tiêu chí kém chắc chắn
        if deps.review_mode != "off" and review_targets(load_rubric(state["job_id"]), state["result"]):
            return "review"
        return "explain"

    def after_explain(state: State) -> str:
        return "feedback" if outcome_of(state["result"]["decision"]) else "hr_review"

    g = StateGraph(State)
    for name, fn in [("parse", parse), ("index", index), ("retrieve", retrieve), ("assess", assess),
                     ("review", review), ("explain", explain_node),
                     ("feedback", feedback), ("hr_review", hr_review), ("manual_review", manual_review)]:
        g.add_node(name, fn)
    g.add_edge(START, "parse")
    g.add_conditional_edges("parse", after_parse, {"index": "index", "manual_review": "manual_review"})
    g.add_edge("index", "retrieve")
    g.add_edge("retrieve", "assess")
    g.add_conditional_edges("assess", after_assess, {"review": "review", "explain": "explain"})
    g.add_edge("review", "explain")
    g.add_conditional_edges("explain", after_explain, {"feedback": "feedback", "hr_review": "hr_review"})
    for end in ("feedback", "hr_review", "manual_review"):
        g.add_edge(end, END)
    return g.compile()


def _jsonable(obj):
    if is_dataclass(obj):
        return asdict(obj)
    if isinstance(obj, list):
        return [_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    return obj


def run(cv_path: str, job_id: str, deps: Deps | None = None, cv_id: str | None = None, save: bool = True) -> dict:
    """Chạy cả đồ thị cho một CV và một vị trí. Có thể TỐN API (tùy Deps)."""
    t0 = time.perf_counter()
    state: State = {"cv_path": str(cv_path), "job_id": job_id, "steps": []}
    if cv_id:
        state["cv_id"] = cv_id
    final = build_graph(deps).invoke(state)
    final["seconds"] = round(time.perf_counter() - t0, 2)
    if save:
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        out = RUNS_DIR / f"{final['cv_id']}__{job_id}.json"
        out.write_text(json.dumps(_jsonable(final), ensure_ascii=False, indent=2), encoding="utf-8")
        final["saved_to"] = str(out)
    return final


# ---------------------------------------------------------------------------
# Kế hoạch (không API) và CLI
# ---------------------------------------------------------------------------
def plan(cv_path: str, job_id: str, feedback_mode: str, reuse_parsed: bool = True) -> list[str]:
    from src.retriever import CACHE_PATH, dense_queries
    from src.scoring import plan as scoring_plan

    cv_id = Path(cv_path).stem
    lines = []
    parsed_path = config.LOGS_DIR / "parsed" / f"{cv_id}.json"
    if reuse_parsed and parsed_path.exists():
        lines.append("parse   : dùng lại kết quả đã parse (0 lượt gọi)")
        profile = CVProfile.model_validate(json.loads(parsed_path.read_text(encoding="utf-8"))["profile"])
    else:
        lines.append("parse   : 1 lượt gọi LLM (gpt-4o-mini), có thể thêm 1 lượt gọi lại; các bước sau chưa ước tính được")
        return lines
    chunks = build_chunks(cv_id, profile, GRANULARITY)
    stored = get_collection(granularity=GRANULARITY).get(where={"cv_id": cv_id}, include=["documents"])
    fresh = dict(zip(stored["ids"], stored["documents"])) == {c.id: c.text for c in chunks}
    lines.append("index   : kho đã khớp, không embedding" if fresh else f"index   : embedding {len(chunks)} đoạn")
    cache = json.loads(CACHE_PATH.read_text(encoding="utf-8")) if CACHE_PATH.exists() else {}
    missing = [c.id for c in load_rubric(job_id).criteria
               if c.source == "retrieval" and any(f"{config.EMBEDDING_MODEL}::{q}" not in cache for q in dense_queries(c))]
    lines.append(f"retrieve: {'vector câu hỏi đã cache' if not missing else 'cần embedding câu hỏi ' + str(missing)}")
    if fresh:
        p = scoring_plan(cv_id, job_id)
        lines.append(f"assess  : ~{p['llm_calls']} lượt gọi Assessor, ~{p['est_input_tokens']} token vào (+ có thể chấm lại)")
    lines.append(f"review  : chỉ khi có tiêu chí kém chắc chắn, tối đa 4 lượt {config.REVIEWER_MODEL}"
                 f"{' (đang tắt)' if config.REVIEW_MODE == 'off' else ''}")
    lines.append("explain : SHAP, phản thực, bằng chứng (0 lượt gọi)")
    lines.append(f"feedback: {'1 lượt gọi LLM (gpt-4o-mini)' if feedback_mode == 'llm' else 'mẫu cố định, 0 lượt gọi'}"
                 " (chỉ khi đạt/không đạt rõ ràng)")
    return lines


def main():
    ap = argparse.ArgumentParser(description="Chạy cả luồng sàng lọc cho một CV")
    ap.add_argument("cv_path")
    ap.add_argument("job_id", choices=job_ids())
    ap.add_argument("--model", default=None, help=f"Model Assessor, mặc định {config.MODEL_STRONG}")
    ap.add_argument("--feedback", choices=["template", "llm"], default="template")
    ap.add_argument("--no-reuse-parsed", action="store_true", help="Parse lại bằng LLM dù đã có kết quả")
    ap.add_argument("--diagram", action="store_true", help="Lưu sơ đồ đồ thị (Mermaid) vào figures/, không API")
    ap.add_argument("--yes", action="store_true", help="Cho phép gọi API")
    args = ap.parse_args()

    if args.diagram:
        out = config.ROOT / "figures" / "graph.mmd"
        out.write_text(build_graph().get_graph().draw_mermaid(), encoding="utf-8")
        print(f"Đã lưu sơ đồ: {out}")
        return
    print("\n".join(plan(args.cv_path, args.job_id, args.feedback, not args.no_reuse_parsed)))
    if not args.yes:
        print("Chưa gọi API. Thêm --yes để chạy thật.")
        return
    deps = Deps(model=args.model, feedback_mode=args.feedback, reuse_parsed=not args.no_reuse_parsed)
    final = run(args.cv_path, args.job_id, deps)
    print(f"\nTrạng thái: {final['status']} | quyết định: {final.get('result', {}).get('decision')}"
          f" | tổng: {final.get('result', {}).get('total')} | {final['seconds']} giây")
    for s in final["steps"]:
        print("  ", s)
    fb = final.get("feedback") or {}
    if fb.get("email"):
        print(f"\nTIÊU ĐỀ: {fb['email']['subject']}\n{fb['email']['body']}")
    print(f"\n--- Tóm tắt cho HR ---\n{fb.get('hr_summary', '')}\n\nĐã lưu: {final['saved_to']}")


if __name__ == "__main__":
    main()
