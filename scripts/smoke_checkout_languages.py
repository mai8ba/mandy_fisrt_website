"""Run with python -m scripts.smoke_checkout_languages (Playwright + Chromium)."""
import logging
import os
import secrets
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from playwright.sync_api import sync_playwright

import server


def check(browser, base, lang, password):
    prefix = server.i18n.url_prefix(lang)
    context = browser.new_context(viewport={"width": 390, "height": 844})
    page = context.new_page()
    page.set_default_timeout(6000)
    page.add_init_script("window.open = url => {window.contact = url}")
    page.on("pageerror", lambda error: print("Page error:", error))
    page.goto(base + prefix + "/")
    page.locator('[data-detail="sample"]').first.click()
    page.locator('[data-add="sample"]').click()
    page.locator('[data-view="cart"]').click()
    assert page.locator('[data-action="shipping-country"]').input_value() == "Europe"
    expected = "English Gloss" if not prefix else "Localized " + lang
    assert expected in page.locator(".cart-item").inner_text()
    with page.expect_response(lambda r: r.request.method == "POST") as response:
        page.locator("[data-create-order]").click()
    result = response.value
    assert result.url == base + "/api/orders" and result.ok, (result.url, result.status)
    data = result.json()
    assert data["country"] == "Europe" and data["shipping"] == 31.2
    order_no = data["orderNo"]
    page.wait_for_function("n => window.contact?.includes(n)", arg=order_no)
    url = base + "/api/orders/" + order_no + "/excel"
    assert context.request.get(url).status == 401
    assert context.request.post(base + "/api/login", data={
        "username": "tester", "password": password}).ok
    page.reload()
    page.locator('[data-view="admin"]').click()
    page.locator(".sales-report-table").wait_for()
    page.locator('[name="orderNo"]').fill(order_no)
    with page.expect_download() as download:
        page.locator("[data-order-download-form] button").click()
    assert download.value.url == url, download.value.url
    with download.value.path().open("rb") as stream:
        book = load_workbook(stream)
    sheet = book["Order"]
    assert [sheet[c].value for c in ("C4", "E4", "C5", "E5", "J7")] == [
        "Item Name", "Shade/Type", "English Gloss", "01", "Europe"]
    assert all(cell.font.name == "Arial" for row in sheet for cell in row if cell.value is not None)
    book.close()
    context.close()
    print(lang, "PASS: localized cart -> English POST -> English workbook")


def main():
    server.logger.setLevel(logging.WARNING)
    password = secrets.token_urlsafe()
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
        "ADMIN_USERNAME": "tester", "ADMIN_PASSWORD": password
    }), patch.object(server, "seed_products"), patch.object(server, "DB_PATH", Path(tmp) / "test.db"):
        server.init_db()
        db = server.connect()
        try:
            with db:
                server.upsert_product(db, dict(id="sample", sku="sample", brand="Test",
                    name="English Gloss", category="Lip", price=5.25, weight=.1, colors=["01"]))
                db.execute("""CREATE TABLE product_i18n(product_id TEXT, lang TEXT, name TEXT,
                    description TEXT, brand TEXT, category TEXT, colors_json TEXT)""")
                for lang in server.i18n.TRANSLATION_LANGS:
                    db.execute("INSERT INTO product_i18n(product_id, lang, name) VALUES ('sample', ?, ?)",
                               (lang, "Localized " + lang))
            with server.ThreadingHTTPServer(("127.0.0.1", 0), server.CatalogHandler) as httpd, sync_playwright() as pw:
                threading.Thread(target=httpd.serve_forever, daemon=True).start()
                browser = pw.chromium.launch()
                try:
                    for lang in server.i18n.LANG_CODES:
                        check(browser, f"http://127.0.0.1:{httpd.server_port}", lang, password)
                    assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == len(server.i18n.LANG_CODES)
                finally:
                    browser.close()
                    httpd.shutdown()
        finally:
            db.close()
            del server._local.conn
            # Release finished HTTP worker connections before Windows removes the temporary DB.
            import gc
            gc.collect()


if __name__ == "__main__":
    main()
