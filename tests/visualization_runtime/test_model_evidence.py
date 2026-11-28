import copy

from visualization_runtime.model_evidence import dataset_rows, snapshot_preview
from visualization_runtime.review import numeric_summary, preview, temporal_summary


def test_many_dataset_statistics_are_lossless_and_every_dataset_is_visible():
    payload = {
        "datasets": [
            {
                "operation": "synthetic",
                "payload": {
                    "query": {"start": i * 50},
                    "data": {
                        "points": [
                            {
                                "timestamp": "2026-01-01T00:00:00Z",
                                "altitude_ft": i * 50 + j,
                                "missing": None,
                            }
                            for j in range(50)
                        ]
                    },
                },
            }
            for i in range(11)
        ]
    }
    original = copy.deepcopy(payload)
    for ordinary in (numeric_summary(payload), temporal_summary(payload)):
        compact = dataset_rows(ordinary)
        assert compact["encoding"] == "dataset_rows_v1"
        reconstructed = {}
        for field in compact["fields"]:
            for row in field["rows"]:
                reconstructed[f"dataset{row[0]}.{field['path']}"] = dict(
                    zip(field["columns"][1:], row[1:], strict=True)
                )
        assert reconstructed == ordinary
    short = snapshot_preview(payload, preview)
    assert len(short["datasets"]) == 11
    assert all(len(d["payload"]["data"]["points"]) == 1 for d in short["datasets"])
    assert payload == original


def test_duplicate_metadata_is_explicitly_referenced_only_in_preview():
    flight = {"callsign": "synthetic", "description": "metadata" * 40}
    payload = {
        "datasets": [
            {"payload": {"data": {"flight": flight, "points": [{"x": i}]}}} for i in range(3)
        ]
    }
    view = snapshot_preview(payload, preview)
    assert view["datasets"][0]["payload"]["data"]["flight"] == flight
    assert "dataset0" in view["datasets"][2]["payload"]["data"]["flight"]
    assert all(d["payload"]["data"]["flight"] == flight for d in payload["datasets"])
