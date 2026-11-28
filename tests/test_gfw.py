import hashlib
import json

import pytest

from gfw import fetch, presence_query, presence_summary


def response(rows):
    return {
        "total": 1,
        "nextOffset": None,
        "entries": [{"public-global-presence:v4.0": rows}],
    }


def test_presence_preserves_dates_and_unique_identity():
    rows = [
        {"date": day, "vesselId": "one", "hours": 12}
        for day in ["2026-10-12", "2026-10-14"]
    ]
    result = presence_summary(response(rows), "2026-10-12", "2026-10-15")
    assert result["dates"] == ["2026-10-12", "2026-10-14"]
    assert result["vessel_ids"] == ["one"]
    assert result["row_count"] == 2
    assert (
        presence_summary(response(None), "2026-10-12", "2026-10-15")["status"]
        == "no_returned_observations"
    )


@pytest.mark.parametrize(
    "rows",
    [
        [{"date": "2026-10-15", "vesselId": "one", "hours": 1}],
        [{"date": "2026-10-12", "vesselId": "one", "hours": 25}],
        [{"date": "2026-10-12", "vesselId": "one", "hours": 1}] * 2,
    ],
)
def test_rejects_invalid_presence(rows):
    with pytest.raises(ValueError):
        presence_summary(response(rows), "2026-10-12", "2026-10-15")


def test_bounds_and_pagination():
    with pytest.raises(ValueError):
        presence_query("juaymah", "2026-10-01", "2026-12-01")
    with pytest.raises(ValueError):
        presence_summary({**response([]), "nextOffset": 1}, "2026-10-12", "2026-10-15")
    params, body = presence_query("juaymah", "2026-10-12", "2026-10-15")
    assert params["group-by"] == "VESSEL_ID"
    assert body["geojson"]["coordinates"][0][0] == [50.005, 26.9]


def test_fetch_keeps_receipt_and_ambiguity(tmp_path):
    raw = tmp_path / "raw"
    raw.write_text(json.dumps({"total": 2, "entries": [{"id": "a"}, {"id": "b"}]}))

    class Client:
        def __init__(self):
            self.env = {"GFW_API_TOKEN": "secret"}
            self.receipts = [
                {
                    "sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
                    "fetched_at": "original",
                    "cached": True,
                }
            ]

        def http(self, url, **kwargs):
            assert kwargs["token"] == "secret"
            assert "secret" not in url
            return raw

    client = Client()
    result = fetch(client, "identity", imo="9949431")
    assert result["summary"]["result_count"] == 2
    assert result["receipt"]["fetched_at"] == "original"
    assert "secret" not in json.dumps(result)
    raw.write_text("{}")
    with pytest.raises(ValueError, match="hash mismatch"):
        fetch(client, "identity", imo="9949431")
