import io
import json
import urllib.error

import pytest

import eia


def payload():
    return {
        "response": {
            "total": "1",
            "data": [
                {
                    "series": "WCESTUS1",
                    "units": "MBBL",
                    "period": "2026-10-09",
                    "value": "420001.125",
                }
            ],
        }
    }


def test_query_is_bounded_and_selective():
    url = eia.query("petroleum", ["crude_stocks"], "2026-10-01", "2026-10-17")
    assert "WCESTUS1" in url and "api_key" not in url
    for names, start, end in [
        (["unknown"], "2026-01-01", "2026-02-01"),
        (["spr", "spr"], "2026-01-01", "2026-02-01"),
        (["spr"], "2026-02-01", "2026-01-01"),
        (["spr"], "2000-01-01", "2026-01-01"),
    ]:
        with pytest.raises(ValueError):
            eia.query("petroleum", names, start, end)


@pytest.mark.parametrize(
    "change", ["truncated", "units", "duplicate", "missing", "nan", "date", "series"]
)
def test_rejects_bad_source_data(change):
    data = payload()
    row = data["response"]["data"][0]
    if change == "truncated":
        data["response"]["total"] = "2"
    elif change == "duplicate":
        data["response"]["data"].append(dict(row))
        data["response"]["total"] = "2"
    else:
        field, value = {
            "units": ("units", "barrels"),
            "missing": ("value", None),
            "nan": ("value", "NaN"),
            "date": ("period", "2025-01-01"),
            "series": ("series", "WCSSTUS1"),
        }[change]
        row[field] = value
    with pytest.raises(ValueError):
        eia.normalize(data, "petroleum", ["crude_stocks"], "2026-10-01", "2026-10-17")


def test_receipts_cache_redaction_and_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(eia, "ROOT", tmp_path)
    monkeypatch.setenv("EIA_API_KEY", "test-secret")
    data = payload()
    data["request"] = {"api_key": "test-secret"}
    calls = []

    def request(req, timeout):
        calls.append(req.full_url)
        return io.BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(eia.urllib.request, "urlopen", request)
    args = ("petroleum", ["crude_stocks"], "2026-10-01", "2026-10-17")
    first = eia.fetch(*args)
    second = eia.fetch(*args)
    assert len(calls) == 1 and "api_key=test-secret" in calls[0]
    assert second["receipt"]["cached"] is True
    assert first["receipt"]["fetched_at"] == second["receipt"]["fetched_at"]
    assert first["rows"][0]["value"] == "420001.125"
    assert all(
        b"test-secret" not in f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()
    )

    def failure(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "test-secret", {}, None)

    monkeypatch.setattr(eia.urllib.request, "urlopen", failure)
    with pytest.raises(ValueError, match="EIA HTTP 403") as exc:
        eia.fetch(*args, refresh=True)
    assert "test-secret" not in str(exc.value)


def test_balances_preserve_sign_and_forecast_period():
    data = {
        "response": {
            "total": "1",
            "data": [
                {
                    "seriesId": "T3_STCHANGE_WORLD",
                    "unit": "million barrels per day",
                    "period": "2027-01",
                    "value": "-0.25",
                }
            ],
        }
    }
    rows = eia.normalize(
        data, "balances", ["inventory_withdrawals"], "2026-10", "2027-02"
    )
    assert rows[0]["value"] == "-0.25"
    with pytest.raises(ValueError, match="omitted"):
        eia.normalize(
            data,
            "balances",
            ["inventory_withdrawals", "production"],
            "2026-10",
            "2027-02",
        )


def test_invalid_response_not_cached_and_corruption_detected(tmp_path, monkeypatch):
    monkeypatch.setattr(eia, "ROOT", tmp_path)
    monkeypatch.setenv("EIA_API_KEY", "test-secret")
    data = payload()
    data["response"]["total"] = "2"
    monkeypatch.setattr(
        eia.urllib.request,
        "urlopen",
        lambda *a, **kw: io.BytesIO(json.dumps(data).encode()),
    )
    args = ("petroleum", ["crude_stocks"], "2026-10-01", "2026-10-17")
    with pytest.raises(ValueError, match="truncated"):
        eia.fetch(*args)
    assert not list((tmp_path / "cache" / "eia").iterdir())
    data["response"]["total"] = "1"
    result = eia.fetch(*args)
    from pathlib import Path

    Path(result["receipt"]["raw"]).write_text("corrupt")
    with pytest.raises(ValueError, match="hash mismatch"):
        eia.fetch(*args)
