"""The test hook end to end on one real claim (CLM001), files served from fixtures."""
from pathlib import Path

from fastapi.testclient import TestClient

import app.pipeline as pipeline
from app.jobs import run_one
from app.main import app

FIX = Path(__file__).parent / "fixtures" / "CLM001"


def test_eval_hook_contract(monkeypatch):
    monkeypatch.setattr(pipeline, "download", lambda url: ((FIX / url.rsplit("/", 1)[-1]).read_bytes(), url.rsplit("/", 1)[-1]))
    files = ["scan_01.pdf", "IMG_5569.jpg", "scan_03.pdf", "IMG_4265.jpg", "scan_05.pdf"]
    with TestClient(app) as tc:
        r = tc.post("/api/eval/claims", json={"claim_id": "CLM001", "policy_number": "STH2400074",
                                              "files": [f"https://files.example/{f}" for f in files], "network": True})
        assert r.status_code == 200
        url = r.json()["status_url"]
        assert url.endswith("/api/eval/claims/CLM001")
        assert tc.get(url).json()["status"] == "queued"
        while run_one():
            pass
        body = tc.get(url).json()
    assert body["status"] == "ready"
    res = body["result"]
    assert res["decision"] == "approve" and res["payable_amount"] == 51300
    assert res["fields"] == {"patient_name": "Geeta Menon", "admission_date": "2026-11-21", "discharge_date": "2026-11-27",
                             "diagnosis": "Dengue fever", "total_billed": 51950}
    assert res["fraud_flags"] == []
