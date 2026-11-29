from fastapi import FastAPI
from fastapi.testclient import TestClient

from service.release_maintenance import ReleaseMaintenanceMiddleware


def test_recovery_keeps_history_readable_and_blocks_business_and_honcho_writes(monkeypatch):
    app = FastAPI()
    writes = []

    @app.get("/history")
    def history():
        return {"new_events_preserved": True}

    @app.post("/runs")
    @app.delete("/memory")
    @app.get("/memory/context")
    def write():
        writes.append("unexpected")
        return {}

    app.add_middleware(ReleaseMaintenanceMiddleware)
    monkeypatch.setenv("SCAT_RELEASE_READ_ONLY", "1")
    with TestClient(app) as client:
        assert client.get("/history").json()["new_events_preserved"]
        for method, path in [("POST", "/runs"), ("DELETE", "/memory"), ("GET", "/memory/context")]:
            response = client.request(method, path)
            assert (
                response.status_code == 503 and response.json()["error_code"] == "release_read_only"
            )
        assert writes == []
        monkeypatch.setenv("SCAT_RELEASE_READ_ONLY", "0")
        assert client.post("/runs").status_code == 200
        assert writes == ["unexpected"]
