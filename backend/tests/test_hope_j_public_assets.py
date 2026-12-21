"""Only fixed public assets can be cached under a matching bundle fingerprint."""
import re
from fastapi.testclient import TestClient
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings

def test_j_static_cache_isolated_from_business_data():
    with isolated_test_schema() as dsn, TestClient(create_hope_app(make_test_hope_settings(dsn))) as c:
        html = c.get("/h5/app")
        assert html.status_code == 200 and "no-store" in html.headers["cache-control"]
        prefix = re.search(r'/h5/static/v/[a-f0-9]{24}/', html.text).group(0)
        js = c.get(prefix + "app.js", headers={"Accept-Encoding":"gzip"})
        assert js.status_code == 200 and js.headers["content-encoding"] == "gzip"
        assert "immutable" in js.headers["cache-control"]
        raw = c.get(prefix + "app.js", headers={"Accept-Encoding":"gzip;q=0"})
        assert raw.content == js.content and "content-encoding" not in raw.headers
        assert c.get(prefix + "j/assets/body.woff2").headers["content-type"] == "font/woff2"
        assert c.get(prefix + "index.html").status_code == 404
        assert c.get(prefix + "ticket.png").status_code == 404
        assert c.get("/h5/static/v/unknown/app.js").status_code == 404
        assert "no-store" in c.get("/h5/static/app.js").headers["cache-control"]
        c.get("/h5?mock_openid=cache-test")
        for path in ("/api/hope/session", "/api/hope/wishes/mine","/api/hope/checkout/quote"):
            r=c.get(path)
            assert r.status_code == 200 and "no-store" in r.headers["cache-control"]


def test_daylight_stream_accepts_mobile_byte_probes_only_at_its_public_path():
    with isolated_test_schema() as dsn, TestClient(create_hope_app(make_test_hope_settings(dsn))) as c:
        html = c.get("/h5/app")
        prefix = re.search(r'/h5/static/v/[a-f0-9]{24}/', html.text).group(0)
        assert "media-src 'self'" in html.headers["content-security-policy"]
        assert "media-src" not in c.get("/h5/admin").headers["content-security-policy"]
        assert c.get(prefix+"j/assets/daylight.jpg").headers["content-type"] == "image/jpeg"
        assert c.get(prefix+"j/daylight.js").status_code == 200
        movie = "/h5/media/daylight.mp4"
        head = c.head(movie)
        assert head.status_code == 200 and head.headers["content-type"] == "video/mp4"
        assert head.headers["accept-ranges"] == "bytes"
        size = int(head.headers["content-length"])
        assert 0 < size < 6 * 1024 * 1024
        probe = c.get(movie, headers={"Range": "bytes=0-1"})
        assert probe.status_code == 206 and len(probe.content) == 2
        assert probe.headers["content-range"] == f"bytes 0-1/{size}"
        first = c.get(movie, headers={"Range": "bytes=0-65535"})
        assert b"ftyp" in first.content and b"moov" in first.content
        assert b"mp4a" in first.content and b"avc1" in first.content
        assert c.get(movie, headers={"Range": f"bytes={size}-"}).status_code == 416
        assert c.get("/h5/media/other.mp4").status_code == 404
        assert c.get(prefix+"j/assets/daylight.mp4").status_code == 404
