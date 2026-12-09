import json

from groq import Groq

from app.config import settings


def explain_market_metrics(
    symbol: str,
    last_price: float,
    change_pct: float,
    volume: float,
    indicators: dict[str, float | None] | None = None,
) -> str:
    if not settings.groq_api_key:
        raise RuntimeError("GROQ_API_KEY is not configured")

    metrics = {
        "symbol": symbol,
        "last_price": last_price,
        "change_pct": change_pct,
        "volume": volume,
        "technical_indicators": indicators or {},
    }
    client = Groq(api_key=settings.groq_api_key, timeout=20.0)
    response = client.chat.completions.create(
        model=settings.groq_model,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a market-data explainer for an educational simulator. "
                    "Explain only the supplied numerical data, indicator definitions, "
                    "and relationships directly supported by those values. "
                    "Do not recommend buying, selling, holding, leverage, or any "
                    "financial action. Do not invent causes, missing values, or "
                    "future prices. Clearly distinguish observations from uncertainty. "
                    "If an indicator is null or absent, say it is unavailable. "
                    "Respond in concise Japanese."
                ),
            },
            {
                "role": "user",
                "content": (
                    "次の市場データとテクニカル指標を説明してください。数値はJSONです。\n"
                    f"{json.dumps(metrics, ensure_ascii=False, allow_nan=False)}\n"
                    "各指標の現在値と相互関係を説明し、データだけでは将来の価格変動を"
                    "判断できないこと、投資行動の推奨ではないことを明記してください。"
                ),
            },
        ],
        temperature=0.2,
        max_completion_tokens=700,
    )
    return response.choices[0].message.content or ""
