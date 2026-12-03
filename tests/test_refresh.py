from datetime import date
import hashlib
import json

from chrome_ai.refresh_sources import refresh, source_specs


def test_refresh_records_snapshots_and_does_not_train(tmp_path):
    def fake_fetch(url):
        if "datagetter" in url:
            return b"Date Time,Prediction,Type\n2026-08-01 03:00,6.1,H\n"
        return b"<html>fixture</html>"
    manifest = refresh(date(2026, 8, 1), tmp_path, fetch=fake_fetch)
    assert not manifest["auto_retrain"]
    assert not manifest["auto_publish_predictions"]
    assert all(x["status"] == "downloaded_needs_review" for x in manifest["sources"].values())
    item = manifest["sources"]["wdfw_buoy10_index"]
    assert item["sha256"] == hashlib.sha256(b"<html>fixture</html>").hexdigest()
    assert (tmp_path / "manifest.json").exists()
    assert json.loads((tmp_path / "manifest.json").read_text())["review_required"]


def test_refresh_retains_errors_without_faking_observations(tmp_path):
    def fake_fetch(url):
        if "wdfw.wa.gov" in url:
            raise ConnectionError("fixture disconnected")
        if "datagetter" in url:
            return b"Date Time,Prediction,Type\n2026-08-01 03:00,6.1,H\n"
        return b"content"
    result = refresh(date(2026, 8, 1), tmp_path, fetch=fake_fetch)
    assert result["sources"]["wdfw_buoy10_index"]["status"] == "failed"
    assert "ConnectionError" in result["sources"]["wdfw_buoy10_index"]["error"]
    assert result["sources"]["odfw_creel_index"]["status"] == "downloaded_needs_review"


def test_source_urls_include_valid_tide_span():
    s = source_specs(date(2026, 8, 1))
    assert "begin_date=20260801" in s["astoria_tide_predictions"]["url"]
    assert "end_date=20260808" in s["astoria_tide_predictions"]["url"]
    assert "station=9439040" in s["astoria_tide_predictions"]["url"]


def test_download_uses_verified_native_trust_context(monkeypatch):
    import io
    import ssl
    from chrome_ai import refresh_sources

    def fake_urlopen(request, *, timeout, context):
        assert request.full_url == "https://example.com/source"
        assert timeout == 30.0
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True
        return io.BytesIO(b"real source data")

    monkeypatch.setattr(refresh_sources, "urlopen", fake_urlopen)
    assert refresh_sources.download_bytes("https://example.com/source") == b"real source data"
