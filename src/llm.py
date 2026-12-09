"""Tạo model chat cho mọi tác tử, một chỗ duy nhất.

Lý do có file này: các dòng model khác nhau nhận tham số khác nhau.
- gpt-4o, gpt-4.1: nhận temperature (0 = ổn định nhất).
- gpt-5.x, o-series (model suy luận): KHÔNG nhận temperature, thay bằng reasoning_effort (low | medium | high).
- gemini-*: gọi qua cổng tương thích OpenAI của Google bằng GOOGLE_API_KEY.
Đổi model của một tác tử chỉ cần sửa .env (ASSESSOR_MODEL, REVIEWER_MODEL...), không phải sửa code.
"""
from src import config


def is_reasoning(model: str) -> bool:
    return model.startswith(("gpt-5", "o1", "o3", "o4"))


def chat_model(model: str, temperature: float = 0.0):
    """ChatOpenAI cấu hình đúng theo loại model. Gọi .invoke mới TỐN API."""
    from langchain_openai import ChatOpenAI

    # Trần độ dài câu trả lời: chấm hàng loạt 13/11/2026, Reviewer gpt-4o có một lần sinh lặp vô tận tới 16.384 token
    # (~0,16 USD) rồi lỗi, làm hỏng cả lượt chấm CV. Câu trả lời bình thường chỉ vài trăm token. Model suy luận
    # tính cả token suy nghĩ vào trần nên được nhân 4.
    kwargs = {"model": model, "max_tokens": config.MAX_OUTPUT_TOKENS * (4 if is_reasoning(model) else 1)}
    if is_reasoning(model):
        kwargs["reasoning_effort"] = config.REASONING_EFFORT
    else:
        kwargs["temperature"] = temperature
    if model.startswith("gemini"):
        if not config.GOOGLE_API_KEY:
            raise RuntimeError("Chưa đặt GOOGLE_API_KEY trong .env")
        kwargs.update(api_key=config.GOOGLE_API_KEY, base_url=config.GEMINI_BASE_URL)
    return ChatOpenAI(**kwargs)


def structured(model: str, schema, temperature: float = 0.0):
    """Runner trả {"parsed", "raw", "parsing_error"} theo schema Pydantic (dùng chung cho mọi tác tử)."""
    return chat_model(model, temperature).with_structured_output(schema, include_raw=True)
