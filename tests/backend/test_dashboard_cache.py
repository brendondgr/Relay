"""The built dashboard's cache headers: a rebuild must reach the browser.

Without any, a browser reused a stale index.html after an update and ran the
previous build's code. The page is revalidated each load; hashed assets are
kept for good (their name changes with their content)."""

from fastapi.testclient import TestClient

from app.main import create_app


def test_page_revalidates_and_hashed_assets_are_immutable(cfg, oc_cfg, tmp_path):
    dist = tmp_path / "dist"
    (dist / "_astro").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>relay</title>")
    (dist / "_astro" / "App.abc123.js").write_text("console.log(1)")
    app = create_app(cfg.model_copy(update={"frontend_dist": dist}), oc_cfg)
    with TestClient(app) as c:
        page = c.get("/")
        assert page.status_code == 200 and page.headers["cache-control"] == "no-cache"
        again = c.get("/", headers={"if-none-match": page.headers["etag"]})
        assert again.status_code == 304  # unchanged: revalidation is cheap
        asset = c.get("/_astro/App.abc123.js")
        assert "immutable" in asset.headers["cache-control"]
