"""Giá API (USD / 1 triệu token: vào, ra) để ước tính chi phí trong thí nghiệm.

Giá có thể thay đổi: kiểm tra trang giá của nhà cung cấp và sửa ở đây. Model chưa có giá thì báo
"chưa có giá" thay vì đoán. Model chạy trên máy ("local:...") và gói Gemini miễn phí tính 0.
"""
PRICES = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-5": (1.25, 10.00),
    "gpt-5-mini": (0.25, 2.00),
    "gpt-5-nano": (0.05, 0.40),
    # Theo các trang tổng hợp giá (tra 07/11/2026), chưa đối chiếu trang chính thức của OpenAI
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.4": (2.50, 15.00),
    "gpt-5.5": (5.00, 30.00),
    "text-embedding-3-small": (0.02, 0.0),
    "text-embedding-3-large": (0.13, 0.0),
}


def cost_usd(model: str, input_tokens: int, output_tokens: int = 0) -> float | None:
    if model.startswith("local:") or model.startswith("gemini"):
        return 0.0
    price = PRICES.get(model) or next((p for name, p in PRICES.items() if model.startswith(name + "-20")), None)
    if price is None:
        return None
    return round(input_tokens / 1e6 * price[0] + output_tokens / 1e6 * price[1], 6)
