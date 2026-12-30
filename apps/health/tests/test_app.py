"""The pages only read, escape what they show and name the query behind every table."""

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from health.app import PAGES, create_app


def fake(sql: str) -> tuple[list[str], list[tuple[object, ...]]]:
    return ["status", "note"], [("warn", "<script>x</script>"), ("ok", None)]


def test_no_route_accepts_a_write() -> None:
    app = create_app(fake)
    for route in app.routes:
        if isinstance(route, APIRoute):
            assert route.methods == {"GET"}
    client = TestClient(app)
    for path in PAGES:
        assert client.post(path).status_code == 405


def test_every_page_renders_escaped_with_its_queries() -> None:
    client = TestClient(create_app(fake))
    for path, (_, panels) in PAGES.items():
        body = client.get(path).text
        assert "<script>x" not in body
        assert body.count("<code>") == len(panels)


def test_every_query_is_a_select() -> None:
    for _, panels in PAGES.values():
        for panel in panels:
            assert panel.sql.lower().startswith("select")


def test_identity_is_served_locally_and_only_listed_files() -> None:
    client = TestClient(create_app(fake))
    body = client.get("/").text
    assert "//" not in body.replace("</", "")  # no absolute or protocol-relative URL
    assert client.get("/static/logo-dark.svg").headers["content-type"] == "image/svg+xml"
    for css in ("fonts.css", "health.css"):
        assert "http" not in client.get(f"/static/{css}").text
    assert client.get("/static/fonts/public-sans-latin-400-normal.woff2").status_code == 200
    assert client.get("/static/..%2Fapp.py").status_code == 404
