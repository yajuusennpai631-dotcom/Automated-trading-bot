import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models
from app.database import Base, get_db
from app.main import app


@pytest.fixture
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def add_record(client, symbol, price, change, volume, indicators, explanation):
    db_generator = app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        record = models.AnalysisRecord(
            symbol=symbol, last_price=price, change_pct=change, volume=volume,
            indicators_json=json.dumps(indicators), explanation=explanation,
            model_name="test-model", created_at=datetime.now(timezone.utc),
        )
        db.add(record)
        db.commit()
        db.refresh(record)
        return record.id
    finally:
        db.close()
        db_generator.close()


def test_analysis_history_filters_by_symbol(client):
    add_record(client, "XBTUSD", 65000, 1.0, 100, {"rsi": 55}, "first")
    add_record(client, "ETHUSD", 3000, -0.5, 200, {"rsi": 45}, "second")
    response = client.get("/api/analysis/history", params={"symbol": "xbtusd"})
    assert response.status_code == 200
    assert response.json()["count"] == 1
    assert response.json()["items"][0]["indicators"] == {"rsi": 55}


def test_compare_analysis_records(client):
    first_id = add_record(client, "XBTUSD", 65000, 1.0, 100, {"rsi": 55}, "first")
    second_id = add_record(client, "XBTUSD", 66300, 2.0, 120, {"rsi": 60}, "second")
    response = client.get("/api/analysis/compare", params={"first_id": first_id, "second_id": second_id})
    assert response.status_code == 200
    changes = response.json()["changes"]
    assert changes["last_price"]["difference"] == 1300
    assert changes["indicators"]["rsi"]["difference"] == 5


def test_compare_rejects_different_symbols(client):
    first_id = add_record(client, "XBTUSD", 65000, 1.0, 100, {}, "first")
    second_id = add_record(client, "ETHUSD", 3000, 1.0, 100, {}, "second")
    response = client.get("/api/analysis/compare", params={"first_id": first_id, "second_id": second_id})
    assert response.status_code == 422


def test_analysis_endpoint_saves_snapshot(client, monkeypatch):
    monkeypatch.setattr("app.main.explain_market_metrics", lambda **kwargs: "説明")
    response = client.post("/api/analysis", json={
        "symbol": "XBTUSD", "last_price": 65000, "change_pct": 1.2, "volume": 100,
        "indicators": {"rsi": 58, "atr": 450},
    })
    assert response.status_code == 200
    assert response.json()["id"] > 0
    history = client.get("/api/analysis/history").json()
    assert history["count"] == 1
    assert history["items"][0]["explanation"] == "説明"