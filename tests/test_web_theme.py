from fastapi.testclient import TestClient

from silent_download import web


def test_theme_css_served_with_light_and_dark_tokens():
    client = TestClient(web.create_app())
    resp = client.get("/theme.css")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/css")
    assert ":root" in resp.text and "html.dark" in resp.text


def test_page_links_theme_and_has_toggle():
    html = TestClient(web.create_app()).get("/").text
    assert '/theme.css' in html
    assert 'id="theme-toggle"' in html
    assert 'classList.toggle("dark"' in html
