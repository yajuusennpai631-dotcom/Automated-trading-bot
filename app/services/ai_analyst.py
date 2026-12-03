from groq import Groq

from app.config import settings


def explain_market_metrics(
    symbol: str,
    last_price: float,
    change_pct: float,
    volume: float,
) -> str:
    if not settings.groq_api_key:
        raise RuntimeError("GROQ_API_KEY is not configured")

    client = Groq(api_key=settings.groq_api_key, timeout=20.0)
    response = client.chat.completions.create(
        model=settings.groq_model,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a market-data explainer for an educational simulator. "
                    "Describe only the supplied figures and their limitations. "
                    "Do not recommend buying, selling, holding, leverage, or any "
                    "financial action. Do not invent causes or missing data."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Symbol: {symbol}\n"
                    f"Last price: {last_price}\n"
                    f"Change: {change_pct}%\n"
                    f"Volume: {volume}\n"
                    "Explain these metrics briefly in Japanese. State that "
                    "the figures alone cannot establish future price movement."
                ),
            },
        ],
        temperature=0.2,
        max_completion_tokens=500,
    )
    return response.choices[0].message.content or ""
