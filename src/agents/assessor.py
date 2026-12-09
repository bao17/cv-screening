"""Assessor Agent: chấm MỘT tiêu chí (0–3) chỉ dựa trên bằng chứng Retriever đưa vào, kèm câu trích nguyên văn.

Nguyên tắc chống ảo giác:
- Không có bằng chứng (Retriever trả no_evidence) -> chấm 0 ngay, KHÔNG gọi LLM.
- Tiêu chí có quy tắc riêng (BA7 ngành học) -> chấm bằng quy tắc tra bảng, KHÔNG gọi LLM.
- LLM chỉ thấy tiêu chí, thang điểm và các mục CV đã truy xuất, không thấy cả CV.
- LLM KHÔNG tự cho điểm. Nó xét lần lượt mức 1, 2, 3: mức nào đạt thì phải chỉ ra câu trích cho mức đó,
  mức nào không đạt thì ghi điều kiện còn thiếu. Điểm = mức cao nhất đạt, do code tính
  (thay đổi sau lần chạy thử 18/10/2026: LLM hay cho điểm vượt điều kiện của mức, ví dụ mức 3 mà thiếu
  "mã nguồn công khai", hoặc suy ra "tự học" từ một việc làm không nói gì về tự học).

- Chấm lặp (ASSESSOR_SAMPLES > 1): chấm N lần, mỗi mức lấy theo đa số; độ tin cậy = mức đồng thuận
  giữa các lần (thay đổi 07/11/2026: hai lần chạy chỉ cùng điểm ở 34/43 tiêu chí, ví dụ DA2 lúc 3 lúc 1).

`runner` là đối tượng có .invoke(messages) trả về {"parsed", "raw", "parsing_error"} giống
ChatOpenAI.with_structured_output(..., include_raw=True). Truyền runner giả để test không tốn API.
"""
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from src import config
from src.retriever import Evidence
from src.rubric import Criterion


class Quote(BaseModel):
    source: int = Field(description="Số thứ tự của đoạn ngữ cảnh chứa câu trích, ví dụ 1")
    text: str = Field(description="Câu chép NGUYÊN VĂN từ đoạn ngữ cảnh đó, đúng từng chữ, không sửa, không dịch")


class LevelCheck(BaseModel):
    level: int = Field(ge=1, le=3)
    met: bool = Field(description="true chỉ khi CV có bằng chứng trực tiếp cho MỌI điều kiện của mức này "
                                  "(điều kiện nối bằng 'hoặc' thì một nhánh là đủ)")
    quotes: list[Quote] = Field(default_factory=list,
                                description="Câu trích chứng minh trực tiếp mức này; bắt buộc khi met=true")
    missing: str | None = Field(None, description="Khi met=false: điều kiện nào của mức này CV chưa có bằng chứng")


class AssessorOutput(BaseModel):
    levels: list[LevelCheck] = Field(description="Đánh giá lần lượt mức 1, mức 2, mức 3 (đủ 3 phần tử)")
    reasoning: str = Field(description="1–2 câu tiếng Việt tóm tắt kết luận")
    confidence: Literal["low", "medium", "high"]


SYSTEM_PROMPT = """Bạn là chuyên viên tuyển dụng, đánh giá MỘT tiêu chí của một CV theo rubric.
Cách làm: xét lần lượt Mức 1, Mức 2, Mức 3.
- Tách mô tả của mức thành các điều kiện. met = true chỉ khi MỌI điều kiện đều có câu trích chứng minh trực tiếp
  (điều kiện nối bằng "hoặc" thì một nhánh là đủ). Thiếu một điều kiện thì met = false và ghi điều kiện đó vào missing.
- Bạn KHÔNG cho điểm. Hệ thống tự lấy mức cao nhất có met = true.
Quy tắc bắt buộc:
1. Chỉ dựa vào các đoạn ngữ cảnh được cung cấp. Không dùng hiểu biết bên ngoài, không suy đoán điều CV không viết.
2. Câu trích phải CHÉP NGUYÊN VĂN từ phần "NGỮ CẢNH TỪ CV" (đúng từng chữ, không thêm bớt, không dịch) và phải
   nói TRỰC TIẾP về điều kiện đó. Không suy ra một đặc điểm (ví dụ "tự học", "quan tâm tới quản trị", "thường xuyên",
   "có mã nguồn công khai") từ một câu không nêu đặc điểm ấy.
   TUYỆT ĐỐI KHÔNG trích mô tả mức điểm, căn cứ JD hay tên tiêu chí: đó là rubric, không phải CV.
   Nếu mức thấp hơn đạt nhờ chính bằng chứng của mức cao hơn thì dùng lại câu trích của mức cao hơn.
3. Câu phủ định hoặc đang học ("chưa có", "không có", "đang tìm hiểu", "đang tự học") không chứng minh được mức 2, 3.
4. Chỉ liệt kê tên kỹ năng hoặc công cụ, không có việc cụ thể, chỉ chứng minh được mức 1.
5. Mức 3 không đòi hỏi số năm kinh nghiệm, nhưng phải đủ mọi điều kiện ghi trong mô tả mức 3.
6. Ngữ cảnh có thể chứa đoạn không liên quan tới tiêu chí: bỏ qua chúng, không trích chúng.
7. Không dựa vào tên công ty, tên trường, giới tính, tuổi hay quê quán."""


def build_prompt(c: Criterion, ev: Evidence, job_title: str) -> str:
    levels = "\n".join(f"- Mức {k}: {v}" for k, v in sorted(c.levels.items()))
    contexts = "\n\n".join(f"[{i}] {ctx['text']}" for i, ctx in enumerate(ev.contexts, 1))
    hints = [line for ctx in ev.contexts for line in ctx.get("matched_lines", [])]
    hint_block = ("\n\nCác dòng hệ thống truy xuất thấy liên quan nhất (chỉ là gợi ý, có thể sai):\n"
                  + "\n".join(f"- {h}" for h in hints)) if hints else ""
    return (f"=== RUBRIC (không được trích phần này) ===\n"
            f"Vị trí: {job_title}\n"
            f"Tiêu chí {c.id}: {c.name} ({'bắt buộc' if c.type == 'required' else 'ưu tiên'})\n"
            f"Căn cứ trong JD: {c.jd_evidence}\n"
            f"Thang điểm:\n- Mức 0: Không có bằng chứng trong CV\n{levels}\n\n"
            f"=== NGỮ CẢNH TỪ CV (chỉ được trích từ phần này) ===\n{contexts}{hint_block}\n\n"
            f"Hãy xét lần lượt mức 1, 2, 3 cho tiêu chí {c.id}.")


@dataclass
class Assessment:
    criterion_id: str
    score: int
    quotes: list[dict]
    reasoning: str
    confidence: str
    skipped_llm: bool = False
    usage: dict = field(default_factory=dict)
    levels: list[dict] = field(default_factory=list)
    method: str = "llm"  # llm | rule | no_evidence
    votes: list[int] = field(default_factory=list)  # điểm của từng lần chấm khi chấm lặp

    def to_dict(self):
        return asdict(self)


def derive_score(levels: list[dict]) -> int:
    """Điểm = mức cao nhất được đánh dấu đạt."""
    return max((lv["level"] for lv in levels if lv["met"]), default=0)


def make_runner(model: str | None = None, temperature: float = 0.0):
    """Runner thật (TỐN API khi .invoke). Model nào cũng được: gpt-4o, gpt-5.x, gemini (xem src/llm.py)."""
    from src.llm import structured

    return structured(model or config.MODEL_STRONG, AssessorOutput, temperature)


def sample_temperature(samples: int) -> float:
    """Chấm lặp cần mỗi lần ra một chút khác nhau mới có ý nghĩa; chấm một lần thì để 0 cho ổn định."""
    return 0.5 if samples > 1 else 0.0


def _levels_of(p: AssessorOutput) -> list[dict]:
    """Chuẩn hóa: đủ 3 mức, mỗi mức một lần (LLM có thể thiếu hoặc lặp)."""
    by_level = {lv.level: lv for lv in p.levels}
    return [{"level": n, "met": by_level[n].met if n in by_level else False,
             "quotes": [q.model_dump() for q in by_level[n].quotes] if n in by_level else [],
             "missing": by_level[n].missing if n in by_level else "LLM không đánh giá mức này"}
            for n in (1, 2, 3)]


def majority(outputs: list[AssessorOutput]) -> tuple[list[dict], str, str, list[int]]:
    """Gộp nhiều lần chấm: mỗi mức đạt khi QUÁ NỬA số lần chấm đánh dấu đạt (câu trích lấy từ một lần đạt).
    Độ tin cậy lấy từ mức đồng thuận về điểm (khách quan hơn để LLM tự khai): tất cả cùng điểm -> high,
    đa số -> medium, không có đa số -> low (điều phối sẽ gọi Reviewer). Trả về (levels, reasoning, confidence, votes)."""
    each = [_levels_of(p) for p in outputs]
    votes = [derive_score(lv) for lv in each]
    if len(outputs) == 1:
        return each[0], outputs[0].reasoning, outputs[0].confidence, votes
    levels = []
    for i in range(3):
        marks = [lv[i] for lv in each]
        yes = [m for m in marks if m["met"]]
        met = len(yes) * 2 > len(marks)
        src = yes[0] if met else next(m for m in marks if not m["met"])
        levels.append({"level": i + 1, "met": met, "quotes": src["quotes"] if met else [],
                       "missing": None if met else src["missing"]})
    final = derive_score(levels)
    agree = votes.count(final)
    confidence = "high" if agree == len(votes) else "medium" if agree * 2 > len(votes) else "low"
    reasoning = outputs[votes.index(final) if final in votes else 0].reasoning
    return levels, reasoning, confidence, votes


def assess(c: Criterion, ev: Evidence, job_title: str, runner=None, model: str | None = None,
           feedback: list[str] | None = None, samples: int | None = None) -> Assessment:
    """Chấm một tiêu chí. Chỉ gọi LLM (TỐN API) khi có bằng chứng và tiêu chí không có quy tắc riêng.
    samples > 1: chấm lặp song song rồi lấy đa số (xem majority)."""
    if c.rules and c.rules.get("type") == "major_lookup":
        from src.agents.education_rule import assess_education
        return assess_education(c, ev)
    if ev.no_evidence:
        return Assessment(c.id, 0, [], "Retriever không tìm thấy đoạn nào liên quan trong CV.", "high",
                          skipped_llm=True, usage={"calls": 0}, method="no_evidence")

    samples = samples or config.ASSESSOR_SAMPLES
    runner = runner or make_runner(model, sample_temperature(samples))
    messages = [("system", SYSTEM_PROMPT), ("human", build_prompt(c, ev, job_title))]
    if feedback:
        messages.append(("human", "Lần đánh giá trước bị Validator từ chối vì:\n- " + "\n- ".join(feedback)
                         + "\nHãy đánh giá lại. Câu trích phải chép đúng nguyên văn từ phần NGỮ CẢNH TỪ CV"
                         " và chứng minh trực tiếp mức được đánh dấu đạt."))
    t0 = time.perf_counter()
    if samples == 1:
        outs = [runner.invoke(messages)]
    else:
        with ThreadPoolExecutor(max_workers=samples) as pool:
            outs = list(pool.map(lambda _: runner.invoke(messages), range(samples)))
    for out in outs:
        if out.get("parsing_error"):
            raise RuntimeError(f"Assessor trả sai schema ở {c.id}: {out['parsing_error']}")
    us = [getattr(out["raw"], "usage_metadata", None) or {} for out in outs]
    usage = {"calls": len(outs), "input_tokens": sum(u.get("input_tokens", 0) for u in us),
             "output_tokens": sum(u.get("output_tokens", 0) for u in us),
             "seconds": round(time.perf_counter() - t0, 2)}

    levels, reasoning, confidence, votes = majority([out["parsed"] for out in outs])
    quotes = [q for lv in levels if lv["met"] for q in lv["quotes"]]
    return Assessment(c.id, derive_score(levels), quotes, reasoning, confidence,
                      usage=usage, levels=levels, method="llm", votes=votes)
