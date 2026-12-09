"""Test FastAPI cho n8n: khóa API, nhận diện vị trí, kiểm tra file, /feedback. KHÔNG gọi API OpenAI."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src import api, config, graph

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"
TOKEN = "test-token"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", TOKEN)
    monkeypatch.setattr(api, "INCOMING", tmp_path / "incoming")
    monkeypatch.setattr(graph, "RUNS_DIR", tmp_path / "runs")
    calls = []

    def fake_run(path, job_id, deps, cv_id=None, save=True):
        calls.append((Path(path).name, job_id, deps.model, cv_id))
        return {"cv_id": cv_id, "job_id": job_id, "status": "waiting_hr_decision", "steps": [], "seconds": 1.0,
                "result": {"decision": "review", "total": 60.0, "required_zero": [], "flagged_criteria": []},
                "feedback": {"email": None, "hr_summary": "tóm tắt"}, "saved_to": "x"}

    monkeypatch.setattr(graph, "run", fake_run)
    c = TestClient(api.app)
    c.calls = calls
    return c


def upload(client, name="cv_002_ba.pdf", position="Business Analyst (Intern)", token=TOKEN, **form):
    with open(SAMPLES / name, "rb") as f:
        return client.post("/screen", files={"file": (name, f.read())}, data={"position": position, **form},
                           headers={"X-API-Key": token} if token else {})


@pytest.mark.parametrize("text,job", [("Business Analyst (Intern)", "BA"), ("BA", "BA"), ("Data Analyst", "DA"),
                                      ("[Data Analyst] – Nguyễn Văn A", "DA"), ("Lead Data Analyst", None),
                                      ("Nhân viên kinh doanh", None), ("Database admin", None)])
def test_resolve_job_id(text, job):
    assert api.resolve_job_id(text) == job


def test_health_needs_no_token(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["rubrics"]["BA"] and r.json()["token_configured"]


@pytest.mark.parametrize("token,code", [(None, 401), ("sai", 401)])
def test_screen_requires_token(client, token, code):
    assert upload(client, token=token).status_code == code and client.calls == []


def test_screen_runs_graph_and_reuses_same_file_id(client):
    r1, r2 = upload(client), upload(client)
    assert r1.status_code == 200 and r1.json()["status"] == "waiting_hr_decision"
    assert r1.json()["cv_id"] == r2.json()["cv_id"] and r1.json()["cv_id"].startswith("cv_")
    assert client.calls[0][1] == "BA" and client.calls[0][2] == config.ASSESSOR_MODEL


def test_unknown_position_and_bad_file_rejected(client):
    assert upload(client, position="Lead Data Analyst").status_code == 422
    r = client.post("/screen", files={"file": ("cv.txt", b"hello")}, data={"position": "BA"},
                    headers={"X-API-Key": TOKEN})
    assert r.status_code == 415 and client.calls == []


def test_dry_run_does_not_run_graph(client, monkeypatch):
    monkeypatch.setattr(graph, "plan", lambda *a, **k: ["parse: ..."])
    r = upload(client, dry_run="true")
    assert r.status_code == 200 and r.json()["plan"] == ["parse: ..."] and client.calls == []


def test_feedback_after_hr_decision(client):
    rows = [{"criterion_id": "BA1", "name": "Phân tích nghiệp vụ và thu thập yêu cầu", "type": "required",
             "weight": 25, "score": 3,
             "assessment": {"levels": [{"level": n, "met": True, "quotes": [{"source": 1, "text": "Phỏng vấn 8 trưởng bộ phận"}],
                                        "missing": None} for n in (1, 2, 3)]}}]
    run = {"cv_id": "cv_abc", "job_id": "BA", "status": "waiting_hr_decision",
           "result": {"job_id": "BA", "decision": "review", "total": 60.0, "rubric_version": "t",
                      "required_zero": [], "flagged_criteria": [], "criteria": rows}}
    graph.RUNS_DIR.mkdir(parents=True)
    (graph.RUNS_DIR / "cv_abc__BA.json").write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
    r = client.post("/feedback", json={"cv_id": "cv_abc", "job_id": "BA", "outcome": "pass"},
                    headers={"X-API-Key": TOKEN})
    body = r.json()
    assert r.status_code == 200 and body["outcome"] == "pass" and "[thời gian phỏng vấn]" in body["email"]["body"]
    saved = json.loads((graph.RUNS_DIR / "cv_abc__BA.json").read_text(encoding="utf-8"))
    assert saved["hr_decision"] == "pass"
    missing = client.post("/feedback", json={"cv_id": "../etc", "job_id": "BA", "outcome": "pass"},
                          headers={"X-API-Key": TOKEN})
    assert missing.status_code == 404
