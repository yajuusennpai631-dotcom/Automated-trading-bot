from types import SimpleNamespace

from app.services import ai_analyst


def test_explain_market_metrics_includes_supplied_indicators(monkeypatch):
    captured = {}

    class FakeCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="分析結果"))])

    class FakeGroq:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(ai_analyst, "Groq", FakeGroq)
    monkeypatch.setattr(ai_analyst.settings, "groq_api_key", "test-key")
    monkeypatch.setattr(ai_analyst.settings, "groq_model", "test-model")

    result = ai_analyst.explain_market_metrics(
        symbol="XBTUSD", last_price=65000, change_pct=1.2, volume=123,
        indicators={"rsi": 58.0, "macd": 120.0, "atr": 450.0},
    )

    assert result == "分析結果"
    user_message = captured["messages"][1]["content"]
    assert '"rsi": 58.0' in user_message
    assert '"macd": 120.0' in user_message
    assert '"atr": 450.0' in user_message
    assert captured["temperature"] == 0.2


def test_explain_market_metrics_works_without_indicators(monkeypatch):
    captured = {}

    class FakeCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="分析結果"))])

    class FakeGroq:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(ai_analyst, "Groq", FakeGroq)
    monkeypatch.setattr(ai_analyst.settings, "groq_api_key", "test-key")
    ai_analyst.explain_market_metrics("XBTUSD", 65000, 1.2, 123)
    assert '"technical_indicators": {}' in captured["messages"][1]["content"]
