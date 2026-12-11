#!/usr/bin/env python3
import base64
import hashlib
import hmac
import html
import io
import json
import logging
import math
import mimetypes
import os
import secrets
import sqlite3
import threading
import time
import re
from email import policy
from email.parser import BytesParser
import factory_orders
import i18n
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

try:
    from PIL import Image as _PILImage
except ImportError:
    _PILImage = None

logger = logging.getLogger("luxe_catalog")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)


ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("CATALOG_DB", ROOT / "catalog.sqlite3"))
UPLOAD_DIR = Path(os.environ.get("UPLOAD_DIR", ROOT / "src" / "assets" / "uploads"))
THUMB_DIR = UPLOAD_DIR / "_thumbs"
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "4173"))
SESSION_COOKIE = "luxe_admin_session"
SESSION_TTL_SECONDS = 60 * 60 * 12
LOGIN_MAX_FAILURES_PER_USER = 5
LOGIN_MAX_FAILURES_PER_IP = 20
LOGIN_FAILURE_WINDOW_SECONDS = 10 * 60
LOGIN_FAILURE_DELAY_SECONDS = 0.35
MAX_IMAGE_UPLOAD_BYTES = 35 * 1024 * 1024
MAX_IMAGE_BATCH_UPLOAD_BYTES = 220 * 1024 * 1024
MAX_JSON_BYTES = 10 * 1024 * 1024
TRUST_PROXY = os.environ.get("TRUST_PROXY", "0") == "1"
HTTPS_ENABLED = os.environ.get("HTTPS", "0") == "1"
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "https://bebeauty.top").rstrip("/")

i18n.load(ROOT / "i18n")

SEO_SITE_NAME = "BeBeauty Wholesale Catalog"
ASSET_VERSION = "20261211-checkout-en"
FACTORY_UPLOAD_LOCK = threading.Lock()
SEO_HOME_DESCRIPTION = (
    "Browse wholesale cosmetics and beauty products by brand, category, "
    "shade and price. Create an order number for supplier confirmation."
)
SEO_FAQ = [
    (
        "Are these products authentic?",
        "No. These are replica products and are not sold as authentic branded goods.",
    ),
    (
        "Can every product be scanned in the Sephora app?",
        "No. Sephora app scanning is not guaranteed for these products.",
    ),
    (
        "How does the order process work?",
        "Add products, shades and quantities to the cart, create an order number, "
        "then confirm availability and the Alibaba payment link through WhatsApp.",
    ),
    (
        "How long does delivery take?",
        "Goods are normally sent to the forwarder within three working days after "
        "payment. Forwarder delivery is usually 12 to 15 days.",
    ),
    (
        "What happens if goods are damaged during transportation?",
        "A replacement can be sent with the next order or the damaged item cost can "
        "be refunded after confirmation.",
    ),
]

_local = threading.local()


def connect():
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA cache_size=-64000")
        conn.execute("PRAGMA foreign_keys=ON")
        _local.conn = conn
    return conn


def now():
    return int(time.time())


def json_response(handler, status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store, max-age=0")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def text_response(handler, status, text, content_type, cache_control="public, max-age=3600"):
    body = text.encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Cache-Control", cache_control)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(body)


def binary_response(handler, status, data, content_type, filename=None):
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    if filename:
        handler.send_header("Content-Disposition", f'attachment; filename="{filename}"')
    handler.end_headers()
    handler.wfile.write(data)


def read_json(handler):
    return read_json_limited(handler, MAX_JSON_BYTES)


def read_json_limited(handler, max_bytes):
    length = int(handler.headers.get("Content-Length", "0"))
    if length > max_bytes:
        raise ValueError(f"File is too large. Maximum upload size is {max_bytes // 1024 // 1024}MB.")
    if not length:
        return {}
    raw = handler.rfile.read(length)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Request body must be a JSON object.")
    return data


def parse_multipart_upload(handler, max_bytes):
    content_type = handler.headers.get("Content-Type", "")
    match = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', content_type, re.I)
    if not match:
        raise ValueError("Multipart upload boundary is missing.")
    length = int(handler.headers.get("Content-Length", "0"))
    if length > max_bytes:
        raise ValueError(f"Upload is too large. Maximum batch size is {max_bytes // 1024 // 1024}MB.")
    raw = handler.rfile.read(length)
    boundary = ("--" + (match.group(1) or match.group(2)).strip()).encode("utf-8")
    files = []
    for part in raw.split(boundary):
        part = part.strip(b"\r\n")
        if not part or part == b"--":
            continue
        if part.endswith(b"--"):
            part = part[:-2].rstrip(b"\r\n")
        header_blob, separator, body = part.partition(b"\r\n\r\n")
        if not separator:
            continue
        headers = header_blob.decode("utf-8", errors="replace")
        disposition = next((line for line in headers.split("\r\n") if line.lower().startswith("content-disposition:")), "")
        if not disposition or "filename=" not in disposition:
            continue
        filename_match = re.search(r'filename="([^"]*)"|filename=([^;]+)', disposition)
        filename = (filename_match.group(1) or filename_match.group(2) if filename_match else "image").strip()
        if not filename:
            continue
        files.append({"filename": Path(filename).name, "data": body.rstrip(b"\r\n")})
    if not files:
        raise ValueError("No image files uploaded.")
    return files


def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return base64.b64encode(salt).decode(), base64.b64encode(digest).decode()


def verify_password(password, salt_b64, digest_b64):
    salt = base64.b64decode(salt_b64.encode())
    expected = base64.b64decode(digest_b64.encode())
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return hmac.compare_digest(actual, expected)


def client_ip(handler):
    if TRUST_PROXY:
        forwarded = handler.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        real_ip = handler.headers.get("X-Real-IP", "").strip()
        if forwarded or real_ip:
            return forwarded or real_ip
    return handler.client_address[0]


def login_key(username):
    return (str(username or "").strip().lower() or "__empty__")[:120]


def login_is_rate_limited(conn, ip, username):
    cutoff = now() - LOGIN_FAILURE_WINDOW_SECONDS
    conn.execute("DELETE FROM login_failures WHERE attempted_at < ?", (cutoff,))
    key = login_key(username)
    row = conn.execute(
        """
        SELECT
            SUM(CASE WHEN username = ? THEN 1 ELSE 0 END) AS pair_count,
            COUNT(*) AS ip_count
        FROM login_failures
        WHERE ip = ? AND attempted_at >= ?
        """,
        (key, ip, cutoff),
    ).fetchone()
    pair_count = int(row["pair_count"] or 0)
    ip_count = int(row["ip_count"] or 0)
    return pair_count >= LOGIN_MAX_FAILURES_PER_USER or ip_count >= LOGIN_MAX_FAILURES_PER_IP


def record_login_failure(conn, ip, username):
    conn.execute(
        "INSERT INTO login_failures (ip, username, attempted_at) VALUES (?, ?, ?)",
        (ip, login_key(username), now()),
    )


def clear_login_failures(conn, ip, username):
    conn.execute("DELETE FROM login_failures WHERE ip = ? AND username = ?", (ip, login_key(username)))


def conn_or_none():
    """Return the thread-local connection if one is open, else None."""
    return getattr(_local, "conn", None)


def product_from_row(row, *, translate=True):
    product = dict(row)
    if translate and i18n.get_lang() != i18n.DEFAULT_LANG:
        trans = i18n.translation_for(conn_or_none(), product.get("id"), i18n.get_lang())
        if trans:
            product = i18n.translated_product(product, trans)
    product["published"] = bool(product.get("published"))
    product["archived_at"] = int(product.get("archived_at") or 0)
    product["price"] = float(product.get("price") or 0)
    product["stock"] = int(product.get("stock") or 0)
    product["weight"] = float(product.get("weight") or 0)
    try:
        product["colors"] = json.loads(product.get("colors_json") or "[]")
    except json.JSONDecodeError:
        product["colors"] = []
    try:
        product["images"] = json.loads(product.get("images_json") or "[]")
    except json.JSONDecodeError:
        product["images"] = []
    if product.get("image") and product["image"] not in product["images"]:
        product["images"] = [product["image"], *product["images"]]
    product.pop("colors_json", None)
    product.pop("images_json", None)
    return product


def product_page_url(product_id):
    path = f"/product/{quote(str(product_id), safe='')}"
    return PUBLIC_BASE_URL + i18n.localize_path(path)


def absolute_media_url(value):
    value = str(value or "").strip().replace("\\", "/")
    if not value:
        return ""
    if value.startswith(("http://", "https://")):
        return value
    path = value.removeprefix("./").lstrip("/")
    return f"{PUBLIC_BASE_URL}/{quote(path, safe='/%:@?&=+$,;~.-_')}"


def media_src(value):
    url = absolute_media_url(value)
    path = url[len(PUBLIC_BASE_URL):] if url.startswith(PUBLIC_BASE_URL + '/') else url
    # Use a derived WebP twin when one exists for an uploaded image.
    # The original upload is never modified or removed.
    if path.startswith('/src/assets/uploads/') and path.lower().endswith(('.png', '.jpg', '.jpeg')):
        if (UPLOAD_DIR / (Path(path).stem + '.webp')).is_file():
            return path[:path.rfind('.')] + '.webp'
    return path


def seo_description(product):
    description = re.sub(r"\s+", " ", str(product.get("description") or "")).strip()
    identity = " ".join(
        part
        for part in [
            str(product.get("name") or "").strip(),
            f"{i18n.t('product.by')} {str(product.get('brand') or '').strip()}" if product.get("brand") else "",
        ]
        if part
    )
    suffix = i18n.t("seo.description_suffix")
    text = ". ".join(part.rstrip(".") for part in [identity, description, suffix] if part)
    return text[:157].rstrip(" ,.;") + "."


def lang_nav_and_meta(path):
    """Return (hreflang_tags, switcher_html) for the current request path."""
    prefix = i18n.url_prefix()
    bare = path[len(prefix):] if prefix and path.startswith(prefix) else path
    if not bare.startswith("/"):
        bare = "/" + bare
    return i18n.build_hreflang(PUBLIC_BASE_URL, bare), i18n.language_switcher(bare)


def seo_json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def build_product_page(product, related_products):
    name = str(product.get("name") or product.get("sku") or i18n.t("seo.product_fallback"))
    brand = str(product.get("brand") or i18n.t("seo.unbranded"))
    category = str(product.get("category") or i18n.t("seo.cosmetics"))
    sku = str(product.get("sku") or product.get("id") or "")
    description = seo_description(product)
    canonical = product_page_url(product.get("id") or sku)
    bare_path = f"/product/{quote(str(product.get('id') or sku), safe='')}"
    hreflang_tags, switcher = lang_nav_and_meta(bare_path)
    image = absolute_media_url(product.get("image"))
    images = [absolute_media_url(item) for item in product.get("images") or []]
    images = [item for item in dict.fromkeys([image, *images]) if item]
    title = i18n.t("product.wholesale_title", name=name) + " | " + i18n.t("title.suffix")
    price = f"{float(product.get('price') or 0):.2f}"

    product_schema = {
        "@context": "https://schema.org",
        "@type": "Product",
        "@id": canonical + "#product",
        "name": name,
        "productID": str(product.get("id") or sku),
        "category": category,
        "description": description,
        "url": canonical,
        "brand": {"@type": "Brand", "name": brand},
        "offers": {
            "@type": "Offer",
            "url": canonical,
            "priceCurrency": "USD",
            "price": price,
            "seller": {
                "@type": "Organization",
                "name": SEO_SITE_NAME,
                "url": PUBLIC_BASE_URL,
            },
        },
    }
    if images:
        product_schema["image"] = images
    breadcrumb_schema = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": 1,
                "name": i18n.t("product.breadcrumb_home"),
                "item": PUBLIC_BASE_URL + i18n.localize_path("/"),
            },
            {
                "@type": "ListItem",
                "position": 2,
                "name": brand,
                "item": collection_url('brand', brand),
            },
            {"@type": "ListItem", "position": 3, "name": name, "item": canonical},
        ],
    }
    if i18n.get_lang() == i18n.DEFAULT_LANG:
        faq_pairs = SEO_FAQ
    else:
        faq_pairs = [(i18n.t(f"faq.q{i}"), i18n.t(f"faq.a{i}")) for i in range(1, 6)]
    faq_schema = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": question,
                "acceptedAnswer": {"@type": "Answer", "text": answer},
            }
            for question, answer in faq_pairs
        ],
    }
    related_html = "".join(
        f'<li><a href="{html.escape(product_page_url(item["id"]), quote=True)}">'
        f'{html.escape(str(item["name"]))}</a> by {html.escape(str(item["brand"]))}</li>'
        for item in related_products
    )
    image_html = (
        f'<img src="{html.escape(media_src(image), quote=True)}" alt="{html.escape(name, quote=True)}" '
        'width="395" height="395" loading="eager" fetchpriority="high">'
        if image
        else ""
    )
    return f"""<!doctype html>
<html lang="{i18n.get_lang()}">
  <head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <base href="/">
    <title>{html.escape(title)}</title>
    <meta name="description" content="{html.escape(description, quote=True)}">
    <meta name="robots" content="index,follow,max-image-preview:large,max-snippet:-1">
    <link rel="canonical" href="{html.escape(canonical, quote=True)}">
    {hreflang_tags}
    <meta property="og:type" content="product">
    <meta property="og:site_name" content="{html.escape(SEO_SITE_NAME, quote=True)}">
    <meta property="og:title" content="{html.escape(title, quote=True)}">
    <meta property="og:description" content="{html.escape(description, quote=True)}">
    <meta property="og:url" content="{html.escape(canonical, quote=True)}">
    {f'<meta property="og:image" content="{html.escape(image, quote=True)}">' if image else ""}
    <meta name="twitter:card" content="summary_large_image">
    <link rel="stylesheet" href="/src/styles.css?v={ASSET_VERSION}">
    <script type="application/ld+json">{seo_json(product_schema)}</script>
    <script type="application/ld+json">{seo_json(breadcrumb_schema)}</script>
    <script type="application/ld+json">{seo_json(faq_schema)}</script>
    {_i18n_data_block()}
  </head>
  <body>
    <div id="app">
      <main class="detail seo-product">
        {switcher}
        <nav aria-label="Breadcrumb"><a href="{html.escape(i18n.localize_path('/'), quote=True)}">{html.escape(i18n.t('product.breadcrumb_home'))}</a> / <a href="{html.escape(collection_url('brand', brand), quote=True)}">{html.escape(brand)}</a></nav>
        <article class="detail-layout">
          <div class="gallery"><div class="product-image">{image_html}</div></div>
          <section>
            <p>{html.escape(brand)} · {html.escape(category)}</p>
            <h1>{html.escape(name)}</h1>
            <p class="price">${price}</p>
            <h2>{i18n.t('product.information')}</h2>
            <p>{html.escape(str(product.get("description") or description))}</p>
            <h2>{i18n.t('product.shade_options')}</h2>
            <ul>{''.join(f'<li>{html.escape(str(shade))}</li>' for shade in product.get('colors', []))}</ul>
            <p><a href="{html.escape(i18n.localize_path('/') + '#products', quote=True)}">{i18n.t('product.browse_catalog')}</a></p>
          </section>
        </article>
        {faq_html()}
        <section><h2>{i18n.t('product.related')}</h2><ul>{related_html}</ul></section>
      </main>
      {public_footer()}
    </div>
    <script src="/src/app.js?v={ASSET_VERSION}" defer></script>
  </body>
</html>
"""


def collection_url(field, value):
    return PUBLIC_BASE_URL + i18n.localize_path("/") + f"?{urlencode({field: value})}"


def faq_html():
    if i18n.get_lang() == i18n.DEFAULT_LANG:
        pairs = SEO_FAQ
    else:
        pairs = [(i18n.t(f"faq.q{i}"), i18n.t(f"faq.a{i}")) for i in range(1, 6)]
    return f'<section class="qa-panel"><h2>{i18n.t("faq.title")}</h2><div class="qa-list">' + ''.join(
        f'<details><summary>{html.escape(question)}</summary><p>{html.escape(answer)}</p></details>'
        for question, answer in pairs
    ) + '</div></section>'


def public_footer():
    base = i18n.localize_path("/")
    return ('<footer class="site-footer">'
            f'<a href="{base}">{i18n.t("footer.catalog")}</a>'
            f'<a href="{i18n.localize_path("/ordering")}">{i18n.t("footer.ordering")}</a>'
            f'<a href="/sitemap.xml">{i18n.t("footer.sitemap")}</a>'
            f'<span>{i18n.t("footer.note")}</span></footer>')


def _ui_for_client():
    """UI strings for the current language, for client-side rendering."""
    return i18n.ui_for_client()


def _i18n_data_block():
    """Dictionary handed to app.js as a JSON data block.

    A normal inline <script> would be blocked by the site CSP (script-src 'self',
    no 'unsafe-inline'). A type="application/json" block is never executed, so
    CSP does not apply and app.js can read it with JSON.parse.
    """
    payload = {
        "lang": i18n.get_lang(),
        "ui": _ui_for_client(),
        "languages": {code: meta["native"] for code, meta in i18n.LANGUAGES.items()},
    }
    # "</" must not appear inside the block or the parser would end it early.
    text = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    return f'<script type="application/json" id="i18n-data">{text}</script>'


def public_page(title, description, canonical, body, schema, *, indexable=True, app=True, path=None):
    robots = 'index,follow,max-image-preview:large,max-snippet:-1' if indexable else 'noindex,follow'
    script = f'<script src="/src/app.js?v={ASSET_VERSION}" defer></script>' if app else ''
    bare = path or "/"
    hreflang_tags, switcher = lang_nav_and_meta(bare)
    base = i18n.localize_path("/")
    return f'''<!doctype html>
<html lang="{i18n.get_lang()}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><meta name="description" content="{html.escape(description, quote=True)}">
<meta name="robots" content="{robots}"><link rel="canonical" href="{html.escape(canonical, quote=True)}">
{hreflang_tags}
<meta property="og:type" content="website"><meta property="og:site_name" content="{html.escape(i18n.t('seo.site_name'), quote=True)}">
<meta property="og:title" content="{html.escape(title, quote=True)}"><meta property="og:description" content="{html.escape(description, quote=True)}">
<meta property="og:url" content="{html.escape(canonical, quote=True)}"><meta name="twitter:card" content="summary">
<link rel="sitemap" type="application/xml" href="/sitemap.xml">
<link rel="stylesheet" href="/src/styles.css?v={ASSET_VERSION}">
{_i18n_data_block()}
<script type="application/ld+json">{seo_json(schema)}</script></head>
<body><div id="app"><div class="app"><header class="topbar"><a class="brand" href="{base}">{i18n.t('brand.name')}</a>
<nav class="nav"><a href="{base}">{i18n.t('nav.products')}</a><a href="{i18n.localize_path('/ordering')}">{i18n.t('nav.ordering')}</a><a href="{base}#cart">{i18n.t('nav.cart')}</a>{switcher}</nav></header>
{body}{public_footer()}</div></div>{script}</body></html>'''


def collection_identity(query):
    brand = query.get('brand', [''])[0]
    category = query.get('category', [''])[0]
    active = [(key, value) for key, value in [('brand', brand), ('category', category)] if value and value != 'All']
    indexable = len(active) <= 1 and not any(key not in ('brand', 'category') for key in query)
    if len(active) == 1 and indexable:
        key, value = active[0]
        return (i18n.t("catalog.collection_heading", value=value),
                i18n.t("seo.collection_description", value=value),
                collection_url(key, value), True)
    return (i18n.t("catalog.wholesale_beauty"), i18n.t("seo.home_description"),
            PUBLIC_BASE_URL + i18n.localize_path("/"), indexable)


def build_catalog_page(products, query):
    heading, description, canonical, indexable = collection_identity(query)
    visible = products
    for field in ('brand', 'category'):
        value = query.get(field, [''])[0]
        if value and value != 'All':
            visible = [item for item in visible if item.get(field) == value]
    search = query.get('q', [''])[0].strip().casefold()
    if search:
        visible = [item for item in visible if search in ' '.join(str(item.get(k) or '') for k in ('sku', 'brand', 'name', 'description')).casefold()]
    if query.get('new', [''])[0] == '1':
        visible = [item for item in visible if is_new_arrival(item)]
    cards = []
    for index, item in enumerate(visible):
        url = html.escape(product_page_url(item['id']), quote=True)
        name = html.escape(str(item['name']))
        image = absolute_media_url(item.get('image'))
        picture = (f'<img src="{html.escape(media_src(image), quote=True)}" alt="{html.escape(str(item["name"]), quote=True)}" '
                   f'width="395" height="395" loading="{"eager" if index < 5 else "lazy"}" decoding="async">') if image else ''
        tags = ''.join(f'<a class="tag" href="{html.escape(collection_url(key, item[key]), quote=True)}">{html.escape(i18n.category_label(item[key]) if key == "category" else str(item[key]))}</a>' for key in ('brand', 'category') if item.get(key))
        cards.append(f'<article class="card"><a class="product-image" href="{url}">{picture}</a><div class="card-body">'
                     f'<div class="meta">{tags}</div><h3><a class="product-title-link" href="{url}">{name}</a></h3>'
                     f'<p class="desc">{html.escape(str(item.get("description") or ""))}</p>'
                     f'<div class="price-row"><span class="price">${item["price"]:.2f}</span><a href="{url}">{i18n.t("catalog.view_product")}</a></div></div></article>')
    brands = sorted({p['brand'] for p in products if p.get('brand') and p['brand'] != 'All'}, key=str.casefold)
    categories = sorted({p['category'] for p in products if p.get('category') and p['category'] != 'All'}, key=str.casefold)
    rail = (f'<aside class="brand-rail" aria-label="{i18n.t("catalog.brands")}">'
            f'<div class="brand-rail-title">{i18n.t("catalog.brands")}</div>'
            f'<a href="{i18n.localize_path("/")}">{i18n.t("catalog.all")}</a>' + ''.join(
        f'<a href="{html.escape(collection_url("brand", value), quote=True)}">{html.escape(value)}</a>' for value in brands) + '</aside>')
    category_links = ''.join(f'<a href="{html.escape(collection_url("category", value), quote=True)}">{html.escape(i18n.category_label(value))}</a>' for value in categories)
    body = (rail + '<main class="content seo-catalog"><div class="section-title compact-title">'
            f'<div><h1>{html.escape(heading)}</h1><p>{i18n.t("catalog.matching_items", n=len(visible))}</p></div></div>'
            f'<div class="grid">{"".join(cards)}</div><nav class="collection-links" aria-label="{i18n.t("catalog.category")}">{category_links}</nav>'
            f'{faq_html()}</main>')
    schema = {'@context': 'https://schema.org', '@graph': [
        {'@type': 'Organization', '@id': PUBLIC_BASE_URL + '/#organization', 'name': SEO_SITE_NAME, 'alternateName': 'Luxe Trade Catalog', 'url': PUBLIC_BASE_URL + '/'},
        {'@type': 'WebSite', '@id': PUBLIC_BASE_URL + '/#website', 'name': SEO_SITE_NAME, 'url': PUBLIC_BASE_URL + '/', 'publisher': {'@id': PUBLIC_BASE_URL + '/#organization'}},
        {'@type': 'CollectionPage', 'name': heading, 'url': canonical, 'description': description, 'isPartOf': {'@id': PUBLIC_BASE_URL + '/#website'},
         'mainEntity': {'@type': 'ItemList', 'numberOfItems': len(visible), 'itemListElement': [
             {'@type': 'ListItem', 'position': i + 1, 'url': product_page_url(p['id']), 'name': p['name']} for i, p in enumerate(visible)]}}
    ]}
    return public_page(heading + ' | ' + i18n.t("title.suffix"), description, canonical, body, schema,
                       indexable=indexable, path=i18n.localize_path("/"))


def build_ordering_page():
    title = i18n.t("ordering.title") + ' | ' + i18n.t("title.suffix")
    description = i18n.t("ordering.description")
    body = (f'<main class="ordering-page"><nav aria-label="Breadcrumb">'
            f'<a href="{i18n.localize_path("/")}">{i18n.t("nav.products")}</a> / {i18n.t("nav.ordering")}</nav>'
            f'<h1>{i18n.t("ordering.h1")}</h1><h2>{i18n.t("ordering.h2_how")}</h2>'
            f'<ol><li>{i18n.t("ordering.step1")}</li><li>{i18n.t("ordering.step2")}</li>'
            f'<li>{i18n.t("ordering.step3")}</li><li>{i18n.t("ordering.step4")}</li></ol>'
            f'<h2>{i18n.t("ordering.h2_prices")}</h2><p>{i18n.t("ordering.prices_text")}</p>'
            f'<h2>{i18n.t("ordering.h2_documents")}</h2><p>{i18n.t("ordering.documents_text")}</p>')
    body += faq_html() + f'<p><a href="{i18n.localize_path("/")}">{i18n.t("ordering.browse")}</a></p></main>'
    schema = {'@context': 'https://schema.org', '@type': 'WebPage', 'name': title,
              'url': PUBLIC_BASE_URL + i18n.localize_path('/ordering'), 'description': description}
    return public_page(title, description, PUBLIC_BASE_URL + i18n.localize_path('/ordering'),
                       body, schema, app=False, path=i18n.localize_path('/ordering'))


def split_color_text(value):
    return [item.strip() for item in str(value or "").split("/") if item.strip()]


def product_shades(product):
    colors = product.get("colors") or []
    if isinstance(colors, str):
        colors = [colors]
    options = [shade for value in colors for shade in split_color_text(value)]
    if not options:
        match = re.search(r"colou?rs?\s*[:：]\s*(.*)", str(product.get("description") or ""), re.I)
        if match:
            raw = re.split(r"\s+(?:size|gross\s*weight|gross|net\s*(?:weight|wet|wight)|weight)\s*[:：]?",
                           match[1], maxsplit=1, flags=re.I)[0]
            options = split_color_text(raw)
    return list(dict.fromkeys(options)) or ["Default"]


def positive_number(value, label):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label} must be a finite number greater than zero.") from None
    if isinstance(value, bool) or not math.isfinite(number) or number <= 0:
        raise ValueError(f"{label} must be a finite number greater than zero.")
    return number


def validate_product_input(data):
    if "published" in data and not isinstance(data["published"], bool):
        raise ValueError("Published must be true or false.")
    for field, label in (("brand", "Brand"), ("name", "Item Name")):
        if not str(data.get(field) or "").strip():
            raise ValueError(f"{label} is required.")
    values = data.get("colors") if isinstance(data.get("colors"), list) else [data.get("colors")]
    if not any(split_color_text(value) for value in values):
        raise ValueError("Colors / shade options is required.")
    positive_number(data.get("price"), "Price (USD)")
    positive_number(data.get("weight"), "Weight (kg)")


def normalize_product(data):
    sku = str(data.get("sku") or data.get("id") or "").strip()
    product_id = str(data.get("id") or sku).strip()
    name = str(data.get("name") or "").strip()
    if not product_id or not sku or not name:
        raise ValueError("Product ID and Item Name are required.")
    colors = data.get("colors") or []
    if isinstance(colors, str):
        colors = split_color_text(colors)
    else:
        colors = [color for item in colors for color in split_color_text(item)]
    images = data.get("images") or []
    if isinstance(images, str):
        images = [item.strip() for item in images.split(",") if item.strip()]
    image = str(data.get("image") or "").strip()
    if image and image not in images:
        images = [image, *images]
    return {
        "id": product_id,
        "sku": sku,
        "brand": str(data.get("brand") or "UNBRANDED").strip(),
        "name": name,
        "category": str(data.get("category") or "Cosmetics").strip(),
        "price": float(data.get("price") or 0),
        "stock": int(float(data.get("stock") or 0)),
        "weight": float(data.get("weight") or 0),
        "description": str(data.get("description") or "").strip(),
        "colors_json": json.dumps(colors, ensure_ascii=False),
        "image": image or (images[0] if images else ""),
        "images_json": json.dumps(images, ensure_ascii=False),
        "published": 1 if data.get("published", True) else 0,
        "archived_at": int(float(data.get("archived_at") or 0)),
        "sort_order": int(float(data.get("sort_order") or 0)),
        "updated_at": now(),
    }


def unique_product_id(conn, preferred_id):
    base = str(preferred_id or "").strip()
    if not base:
        raise ValueError("SKU and Item Name are required.")
    if not conn.execute("SELECT 1 FROM products WHERE id = ?", (base,)).fetchone():
        return base
    suffix = 2
    while True:
        candidate = f"{base}--{suffix}"
        if not conn.execute("SELECT 1 FROM products WHERE id = ?", (candidate,)).fetchone():
            return candidate
        suffix += 1


def assign_unique_product_id(conn, data):
    sku = str(data.get("sku") or data.get("id") or "").strip()
    if not sku:
        sku = "product-" + secrets.token_hex(12)
    preferred = str(data.get("id") or sku).strip()
    data["id"] = unique_product_id(conn, preferred)
    if not data.get("sku"):
        data["sku"] = sku
    return data["id"]


def assign_unique_product_ids_batch(conn, products):
    existing = {row["id"] for row in conn.execute("SELECT id FROM products").fetchall()}
    used = set(existing)
    for product in products:
        sku = str(product.get("sku") or product.get("id") or "").strip()
        preferred = str(product.get("id") or sku).strip()
        if not preferred:
            raise ValueError("SKU and Item Name are required.")
        candidate = preferred
        suffix = 2
        while candidate in used:
            candidate = f"{preferred}--{suffix}"
            suffix += 1
        product["id"] = candidate
        if not product.get("sku"):
            product["sku"] = sku
        used.add(candidate)


def upsert_product(conn, data):
    product = normalize_product(data)
    existing = conn.execute("SELECT first_published_at FROM products WHERE id = ?", (product["id"],)).fetchone()
    product["first_published_at"] = (existing["first_published_at"] if existing else 0)
    if not product["first_published_at"] and product["published"] and not product["archived_at"]:
        product["first_published_at"] = now()
    conn.execute(
        """
        INSERT INTO products (
            id, sku, brand, name, category, price, stock, weight,
            description, colors_json, image, images_json, published, archived_at, sort_order, updated_at, first_published_at
        )
        VALUES (
            :id, :sku, :brand, :name, :category, :price, :stock, :weight,
            :description, :colors_json, :image, :images_json, :published, :archived_at, :sort_order, :updated_at, :first_published_at
        )
        ON CONFLICT(id) DO UPDATE SET
            sku = excluded.sku,
            brand = excluded.brand,
            name = excluded.name,
            category = excluded.category,
            price = excluded.price,
            stock = excluded.stock,
            weight = excluded.weight,
            description = excluded.description,
            colors_json = excluded.colors_json,
            image = excluded.image,
            images_json = excluded.images_json,
            published = excluded.published,
            archived_at = excluded.archived_at,
            sort_order = excluded.sort_order,
            updated_at = excluded.updated_at,
            first_published_at = excluded.first_published_at
        """,
        product,
    )
    # Queue translation work when translatable source fields change.
    # The daily worker looks for rows with an empty/mismatched source_hash.
    try:
        current_hash = i18n.source_hash(product)
        for code in i18n.TRANSLATION_LANGS:
            row = conn.execute(
                "SELECT source_hash FROM product_i18n WHERE product_id = ? AND lang = ?",
                (product["id"], code),
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO product_i18n (product_id, lang, name, description, source_hash, translated_at, origin) "
                    "VALUES (?, ?, '', '', '', 0, 'pending')",
                    (product["id"], code),
                )
            elif row["source_hash"] != current_hash:
                conn.execute(
                    "UPDATE product_i18n SET source_hash = '', origin = 'pending' WHERE product_id = ? AND lang = ?",
                    (product["id"], code),
                )
    except Exception:
        pass  # i18n table may not exist on older installs
    return product["id"]


def best_seller_ids(conn):
    rows = conn.execute("""
        SELECT p.id, SUM(CAST(json_extract(item.value, '$.qty') AS INTEGER)) AS quantity
        FROM orders o, json_each(CASE WHEN json_valid(o.items_json) THEN o.items_json ELSE '[]' END) item
        JOIN products p ON p.id = json_extract(item.value, '$.id')
        WHERE p.published = 1 AND p.archived_at = 0
          AND CAST(json_extract(item.value, '$.qty') AS INTEGER) > 0
        GROUP BY p.id ORDER BY quantity DESC, p.id ASC LIMIT 10
    """).fetchall()
    return {row["id"] for row in rows}


def is_new_arrival(product, current_time=None):
    """A public product is new when it was published or edited in 30 days."""
    if not product.get("published") or int(product.get("archived_at") or 0):
        return False
    current = int(now() if current_time is None else current_time)
    cutoff = current - 30 * 86400
    return any(
        cutoff <= int(product.get(field) or 0) <= current
        for field in ("first_published_at", "updated_at")
    )


def sales_report_rows(conn, limit=20, include_zero=False, sort_by_brand=False, *, published_only=False):
    """Return submitted-order demand totals for the requested catalog scope."""
    limit_sql = "" if limit is None else "LIMIT ?"
    params = () if limit is None else (max(1, min(10000, int(limit))),)
    join_sql = "LEFT JOIN" if include_zero else "JOIN"
    visibility_sql = "WHERE p.published = 1 AND p.archived_at = 0" if published_only else ""
    order_sql = (
        "ORDER BY p.brand COLLATE NOCASE ASC, p.name COLLATE NOCASE ASC, "
        "p.sku COLLATE NOCASE ASC, p.id ASC"
        if sort_by_brand
        else "ORDER BY units_sold DESC, revenue DESC, p.id ASC"
    )
    rows = conn.execute(
        f"""
        WITH order_lines AS (
            SELECT
                o.order_no,
                o.created_at,
                json_extract(item.value, '$.id') AS product_id,
                CAST(json_extract(item.value, '$.qty') AS INTEGER) AS qty,
                CAST(json_extract(item.value, '$.price') AS REAL) AS unit_price
            FROM orders o
            JOIN json_each(CASE WHEN json_valid(o.items_json) THEN o.items_json ELSE '[]' END) item
        )
        ,sales AS (
            SELECT
                product_id,
                SUM(qty) AS units_sold,
                COUNT(DISTINCT order_no) AS order_count,
                SUM(qty * CASE
                    WHEN order_lines.unit_price > 0 THEN order_lines.unit_price
                    ELSE p.price
                END) AS revenue,
                MAX(created_at) AS last_order_at
            FROM order_lines
            JOIN products p ON p.id = order_lines.product_id
            WHERE qty > 0
            GROUP BY product_id
        )
        SELECT
            p.id,
            p.sku,
            p.brand,
            p.name,
            p.image,
            p.price,
            p.colors_json,
            p.description,
            COALESCE(sales.units_sold, 0) AS units_sold,
            COALESCE(sales.order_count, 0) AS order_count,
            COALESCE(sales.revenue, 0) AS revenue,
            COALESCE(sales.last_order_at, 0) AS last_order_at,
            p.published,
            p.archived_at
        FROM products p
        {join_sql} sales ON sales.product_id = p.id
        {visibility_sql}
        GROUP BY p.id
        {order_sql}
        {limit_sql}
        """,
        params,
    ).fetchall()
    result = [
        {
            "id": row["id"],
            "sku": row["sku"],
            "brand": row["brand"],
            "name": row["name"],
            "image": row["image"],
            "price": round(float(row["price"] or 0), 2),
            "colors": json.loads(row["colors_json"] or "[]"),
            "description": row["description"],
            "units_sold": int(row["units_sold"] or 0),
            "order_count": int(row["order_count"] or 0),
            "revenue": round(float(row["revenue"] or 0), 2),
            "last_order_at": int(row["last_order_at"] or 0),
            "published": bool(row["published"]),
            "archived_at": int(row["archived_at"] or 0),
        }
        for row in rows
    ]
    ranked = sorted(result, key=lambda item: (-item["units_sold"], -item["revenue"], item["id"]))
    sales_rank = {item["id"]: rank for rank, item in enumerate(ranked, 1)}
    for item in result:
        item["sales_rank"] = sales_rank[item["id"]]
    return result


def seed_products(conn):
    count = conn.execute("SELECT COUNT(*) AS count FROM products").fetchone()["count"]
    if count:
        return
    catalog_path = ROOT / "src" / "data" / "catalog.json"
    if not catalog_path.exists():
        return
    products = json.loads(catalog_path.read_text(encoding="utf-8"))
    assign_unique_product_ids_batch(conn, products)
    for product in products:
        upsert_product(conn, product)


def write_static_catalog(products):
    catalog_path = ROOT / "src" / "data" / "catalog.json"
    js_path = ROOT / "src" / "data" / "catalog.js"
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    catalog_path.write_text(json.dumps(products, ensure_ascii=False, indent=2), encoding="utf-8")
    js_path.write_text(
        "window.CATALOG_PRODUCTS = " + json.dumps(products, ensure_ascii=False, indent=2) + ";\n",
        encoding="utf-8",
    )


def init_db():
    with connect() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS products (
                id TEXT PRIMARY KEY,
                sku TEXT NOT NULL,
                brand TEXT NOT NULL,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                price REAL NOT NULL DEFAULT 0,
                stock INTEGER NOT NULL DEFAULT 0,
                weight REAL NOT NULL DEFAULT 0,
                description TEXT NOT NULL DEFAULT '',
                colors_json TEXT NOT NULL DEFAULT '[]',
                image TEXT NOT NULL DEFAULT '',
                images_json TEXT NOT NULL DEFAULT '[]',
                published INTEGER NOT NULL DEFAULT 1,
                archived_at INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS admin_users (
                username TEXT PRIMARY KEY,
                password_salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS login_failures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ip TEXT NOT NULL,
                username TEXT NOT NULL,
                attempted_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS orders (
                order_no TEXT PRIMARY KEY,
                country TEXT NOT NULL,
                items_json TEXT NOT NULL,
                product_total REAL NOT NULL DEFAULT 0,
                total_weight REAL NOT NULL DEFAULT 0,
                shipping_weight REAL NOT NULL DEFAULT 0,
                shipping REAL NOT NULL DEFAULT 0,
                total REAL NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_login_failures_ip_time
                ON login_failures (ip, attempted_at);

            CREATE INDEX IF NOT EXISTS idx_login_failures_ip_user_time
                ON login_failures (ip, username, attempted_at);

            CREATE INDEX IF NOT EXISTS idx_products_public_list
                ON products (published, archived_at, sort_order, brand, name);

            CREATE INDEX IF NOT EXISTS idx_products_admin_list
                ON products (archived_at, sort_order, brand, name);

            CREATE INDEX IF NOT EXISTS idx_products_brand_category
                ON products (brand, category);

            CREATE INDEX IF NOT EXISTS idx_sessions_expires_at
                ON sessions (expires_at);

            CREATE INDEX IF NOT EXISTS idx_orders_created_at
                ON orders (created_at);
            """
        )

        username = os.environ.get("ADMIN_USERNAME", "admin")
        password = os.environ.get("ADMIN_PASSWORD")
        exists = conn.execute("SELECT 1 FROM admin_users WHERE username = ?", (username,)).fetchone()
        if not exists:
            if not password:
                raise RuntimeError("ADMIN_PASSWORD environment variable is required for initial setup.")
            salt, digest = hash_password(password)
            conn.execute(
                "INSERT INTO admin_users (username, password_salt, password_hash, updated_at) VALUES (?, ?, ?, ?)",
                (username, salt, digest, now()),
            )

        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            ("whatsapp", os.environ.get("WHATSAPP_NUMBER", "8613800000000")),
        )

        columns = {row["name"] for row in conn.execute("PRAGMA table_info(products)").fetchall()}
        if "first_published_at" not in columns:
            conn.execute("ALTER TABLE products ADD COLUMN first_published_at INTEGER NOT NULL DEFAULT 0")
            # Historical published dates are unknown; -1 prevents edits marking old stock as new.
            conn.execute("UPDATE products SET first_published_at = -1 WHERE published = 1 OR archived_at > 0")
        if "images_json" not in columns:
            conn.execute("ALTER TABLE products ADD COLUMN images_json TEXT NOT NULL DEFAULT '[]'")
        if "sort_order" not in columns:
            conn.execute("ALTER TABLE products ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")
        if "archived_at" not in columns:
            conn.execute("ALTER TABLE products ADD COLUMN archived_at INTEGER NOT NULL DEFAULT 0")
        order_columns = {row["name"] for row in conn.execute("PRAGMA table_info(orders)").fetchall()}
        if "shipping_weight" not in order_columns:
            conn.execute("ALTER TABLE orders ADD COLUMN shipping_weight REAL NOT NULL DEFAULT 0")
        seed_products(conn)
        conn.commit()


def parse_cookie(header):
    jar = cookies.SimpleCookie()
    if header:
        jar.load(header)
    return jar


def billable_shipping_weight(country, product_weight_kg):
    product_weight = max(0, float(product_weight_kg or 0))
    if country != "Europe" or product_weight <= 6:
        return product_weight
    return math.ceil((product_weight + 2 - 1e-12) * 2) / 2


def shipping_cost(country, billable_weight_kg):
    weight = max(0, float(billable_weight_kg or 0))
    if country == "United States":
        if weight <= 0.7:
            return 48.8
        if weight <= 1.2:
            return 65.4
        if weight <= 2:
            return 79.8
        if weight <= 3:
            return 84.2
        if weight <= 4:
            return 94.2
        if weight <= 5:
            return weight * 21.3
        if weight <= 15:
            return weight * 19.3
        return weight * 17.3

    if weight <= 0.7:
        return 31.2
    if weight <= 1.5:
        return 35.2
    if weight <= 2:
        return 43.8
    if weight <= 3:
        return 52.3
    if weight <= 4:
        return 61.8
    if weight <= 5:
        return 72.3
    if weight <= 6:
        return 81.4
    return weight * 10.8


def local_image_path(image_url):
    if not image_url or "://" in image_url:
        return None
    safe = Path(str(image_url).replace("\\", "/").lstrip("./").lstrip("/"))
    if ".." in safe.parts:
        return None
    if safe.parts[:3] == ("src", "assets", "uploads"):
        uploaded = UPLOAD_DIR / Path(*safe.parts[3:])
        if uploaded.exists() and uploaded.is_file():
            return uploaded
    path = ROOT / safe
    if path.exists() and path.is_file():
        return path
    return None


def thumbnail_path_for(image_url, size):
    source = local_image_path(image_url)
    if not source:
        return None
    try:
        mtime = int(source.stat().st_mtime)
    except OSError:
        return None
    key = hashlib.sha256(f"{image_url}|{size}|{mtime}".encode("utf-8")).hexdigest()[:24]
    return source, THUMB_DIR / f"{key}-{size}.jpg"


def make_thumbnail(image_url, size=160):
    result = thumbnail_path_for(image_url, size)
    if not result:
        return None
    source, thumb_path = result
    if thumb_path.exists():
        return thumb_path
    if _PILImage is None:
        return source
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with _PILImage.open(source) as image:
            image.thumbnail((size, size), _PILImage.Resampling.LANCZOS)
            if image.mode in {"RGBA", "LA", "P"}:
                image = image.convert("RGBA")
                background = _PILImage.new("RGB", image.size, (255, 255, 255))
                background.paste(image, mask=image.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")
            image.save(thumb_path, "JPEG", quality=72, optimize=True, progressive=True)
        return thumb_path
    except Exception:
        logger.warning("Thumbnail generation failed for %s", image_url, exc_info=True)
        return source


def safe_file_stem(value):
    keep = []
    for char in str(value or "image"):
        if char.isascii() and (char.isalnum() or char in {"-", "_", "."}):
            keep.append(char)
        else:
            keep.append("_")
    stem = "".join(keep).strip("._-")[:80]
    return stem or "image"


def image_extension(data, filename=""):
    lower = str(filename or "").lower()
    if data.startswith(b"\x89PNG"):
        return ".png"
    if data.startswith(b"\xff\xd8"):
        return ".jpg"
    if data.startswith(b"GIF"):
        return ".gif"
    if data.startswith(b"RIFF") and b"WEBP" in data[:16]:
        return ".webp"
    if lower.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
        return ".jpg" if lower.endswith(".jpeg") else Path(lower).suffix
    raise ValueError("Only PNG, JPG, GIF, and WEBP images are supported.")


def save_uploaded_images(files):
    if not isinstance(files, list) or not files:
        raise ValueError("No image files uploaded.")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    urls = []
    for item in files:
        filename = str(item.get("filename") or "image").strip()
        if item.get("data") is not None:
            raw = item["data"]
        else:
            content = str(item.get("contentBase64") or "")
            if not content:
                continue
            try:
                raw = base64.b64decode(content, validate=True)
            except Exception as exc:
                raise ValueError(f"{filename} is not a valid uploaded file.") from exc
        if len(raw) > MAX_IMAGE_UPLOAD_BYTES:
            raise ValueError(f"{filename} is too large. Maximum image size is {MAX_IMAGE_UPLOAD_BYTES // 1024 // 1024}MB.")
        ext = image_extension(raw, filename)
        stem = safe_file_stem(Path(filename).stem)
        file_name = f"{int(time.time())}-{secrets.token_hex(5)}-{stem}{ext}"
        target = UPLOAD_DIR / file_name
        target.write_bytes(raw)
        urls.append(f"./src/assets/uploads/{file_name}")
    if not urls:
        raise ValueError("No valid image files uploaded.")
    return urls


VALID_SHIPPING_COUNTRIES = {"Europe", "United States"}


def normalize_order_items(cart_items):
    if not isinstance(cart_items, list) or not cart_items:
        raise ValueError("Cart is empty.")
    requested = {}
    for item in cart_items:
        if not isinstance(item, dict):
            raise ValueError("Each cart item must be an object.")
        product_id = str(item.get("id") or "").strip()
        if not product_id:
            raise ValueError("Every cart item must have a product ID.")
        number = positive_number(item.get("qty", 1), "Quantity")
        if not number.is_integer() or number > 9007199254740991:
            raise ValueError("Quantity must be a positive whole number within the supported range.")
        qty = int(number)
        color = str(item.get("color") or "Default").strip() or "Default"
        key = (product_id, color)
        requested[key] = requested.get(key, 0) + qty
        if requested[key] > 9007199254740991:
            raise ValueError("Combined quantity exceeds the supported range.")
    if not requested:
        raise ValueError("Cart is empty.")
    return [{"id": product_id, "sku": product_id, "color": color, "qty": qty} for (product_id, color), qty in requested.items()]


def products_by_id(product_ids, conn=None):
    unique_ids = sorted({product_id for product_id in product_ids if product_id})
    if not unique_ids:
        return {}
    placeholders = ",".join("?" for _ in unique_ids)
    db = conn if conn is not None else connect()
    rows = db.execute(f"SELECT * FROM products WHERE id IN ({placeholders})", unique_ids).fetchall()
    # Order snapshots and their workbooks must use the source catalog, not UI translations.
    return {row["id"]: product_from_row(row, translate=False) for row in rows}


def validate_order_availability(items, product_map):
    unavailable = []
    for product_id in dict.fromkeys(item["id"] for item in items):
        product = product_map.get(product_id)
        if not product or not product.get("published", True) or product.get("archived_at"):
            unavailable.append(str((product or {}).get("name") or product_id))
    if unavailable:
        raise ValueError("These products are no longer available. Remove them from your cart: " + "; ".join(unavailable))


def prepare_order_data(cart_items, country, conn=None):
    country = str(country or "Europe").strip()
    if country not in VALID_SHIPPING_COUNTRIES:
        raise ValueError("Shipping country must be Europe or United States.")

    order_items = normalize_order_items(cart_items)
    product_map = products_by_id([item["id"] for item in order_items], conn=conn)
    validate_order_availability(order_items, product_map)
    lines = []
    product_total = 0
    total_weight = 0
    for item in order_items:
        product_id = item["id"]
        product = product_map.get(product_id)
        if not product:
            raise ValueError(f"Product not found: {product_id}")
        sku = product.get("sku") or item["sku"] or product_id
        qty = item["qty"]
        options = product_shades(product)
        if item["color"] not in options:
            if options == ["Default"] and item["color"].lower() == "default":
                item["color"] = "Default"
            else:
                raise ValueError(f"Shade/type is no longer available for {product.get('name') or product_id}: {item['color']}. Remove it and choose a current option.")
        unit_price = positive_number(product.get("price"), "Product price")
        unit_weight = positive_number(product.get("weight"), "Product weight")
        extended = unit_price * qty
        line_weight = unit_weight * qty
        product_total += extended
        total_weight += line_weight
        if not math.isfinite(product_total) or not math.isfinite(total_weight):
            raise ValueError("Order totals exceed the supported range.")
        lines.append(
            {
                "id": product.get("id") or product_id,
                "sku": sku,
                "brand": product.get("brand") or "",
                "name": product.get("name") or "",
                "color": item["color"],
                "qty": qty,
                "price": unit_price,
                "weight": unit_weight,
                "line_weight": line_weight,
                "extended": extended,
                "image": product.get("image") or "",
            }
        )

    shipping_weight = billable_shipping_weight(country, total_weight)
    shipping = round(shipping_cost(country, shipping_weight), 2)
    total = round(product_total + shipping, 2)
    return {
        "country": country,
        "items": lines,
        "product_total": round(product_total, 2),
        "total_weight": round(total_weight, 3),
        "shipping_weight": round(shipping_weight, 3),
        "shipping": shipping,
        "total": total,
    }


def generate_order_no():
    return "DL" + time.strftime("%Y%m%d%H%M%S", time.localtime()) + secrets.token_hex(2).upper()


def create_order_record(cart_items, country):
    created_at = now()
    with connect() as conn:
        # Read prices, shades, weights and availability in the same write transaction.
        conn.execute("BEGIN IMMEDIATE")
        order = prepare_order_data(cart_items, country, conn=conn)
        ids = [item["id"] for item in order["items"]]
        placeholders = ",".join("?" for _ in ids)
        current = conn.execute(
            f"SELECT id, name, published, archived_at FROM products WHERE id IN ({placeholders})", ids
        ).fetchall()
        validate_order_availability(order["items"], {row["id"]: dict(row) for row in current})
        for _ in range(5):
            order_no = generate_order_no()
            try:
                conn.execute(
                    """
                    INSERT INTO orders (
                        order_no, country, items_json, product_total, total_weight,
                        shipping_weight, shipping, total, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order_no,
                        order["country"],
                        json.dumps(order["items"], ensure_ascii=False),
                        order["product_total"],
                        order["total_weight"],
                        order["shipping_weight"],
                        order["shipping"],
                        order["total"],
                        created_at,
                    ),
                )
                conn.commit()
                order["order_no"] = order_no
                order["created_at"] = created_at
                return order
            except sqlite3.IntegrityError:
                continue
    raise ValueError("Unable to generate a unique order number. Please try again.")


def load_order_record(order_no):
    order_no = str(order_no or "").strip()
    if not order_no or any(char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-" for char in order_no):
        raise ValueError("Please enter a valid order number.")
    with connect() as conn:
        row = conn.execute("SELECT * FROM orders WHERE order_no = ?", (order_no,)).fetchone()
    if not row:
        raise ValueError(f"Order not found: {order_no}")
    order = dict(row)
    try:
        order["items"] = json.loads(order.pop("items_json") or "[]")
    except json.JSONDecodeError:
        order["items"] = []
    return order


def build_order_workbook_from_data(order):
    from copy import copy

    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Order"
    wb.calculation.fullCalcOnLoad = True
    wb.calculation.forceFullCalc = True
    wb.calculation.calcMode = "auto"
    default_font = Font(name="Arial", size=11, family=2)
    wb._fonts[0] = default_font
    wb._named_styles["Normal"].font = default_font
    if order.get("order_no"):
        ws.append(["Order No", order.get("order_no")])
        ws.append(["Created at", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(order.get("created_at") or now())))])
        ws.append([])

    headers = [
        "NO",
        "Brand",
        "Item Name",
        "Picture",
        "Shade/Type",
        "Unit Price",
        "QTY",
        "Product weight(kg)",
        "Extended price",
        "Informations",
        "Unit weight helper",
    ]
    ws.append(headers)
    header_row = ws.max_row
    header_fill = PatternFill("solid", fgColor="1F1A17")
    for cell in ws[header_row]:
        cell.fill = header_fill
        cell.font = Font(name="Arial", family=2, color="FFFFFF", bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    grouped_items = []
    grouped_index = {}
    for item in order.get("items") or []:
        unit_price = float(item.get("price") or 0)
        qty = max(1, int(float(item.get("qty") or 1)))
        extended = float(item.get("extended") or unit_price * qty)
        line_weight = float(item.get("line_weight") or float(item.get("weight") or 0) * qty)
        brand = str(item.get("brand") or "")
        name = str(item.get("name") or "")
        image_url = str(item.get("image") or "")
        shade = str(item.get("color") or "Default").strip() or "Default"
        # Distinct product IDs must never merge, even with identical display fields.
        key = (str(item.get("id") or ""), brand, name, round(unit_price, 6), image_url)
        group = grouped_index.get(key)
        if not group:
            group = {
                "brand": brand,
                "name": name,
                "image": image_url,
                "price": unit_price,
                "qty": 0,
                "line_weight": 0.0,
                "unit_weight": 0.0,
                "extended": 0.0,
                "shade_order": [],
                "shade_qty": {},
            }
            grouped_index[key] = group
            grouped_items.append(group)
        group["qty"] += qty
        group["line_weight"] += line_weight
        if qty:
            group["unit_weight"] = line_weight / qty
        group["extended"] += extended
        if shade not in group["shade_qty"]:
            group["shade_order"].append(shade)
            group["shade_qty"][shade] = 0
        group["shade_qty"][shade] += qty

    for index, item in enumerate(grouped_items, 1):
        shade_text = "\n".join(item["shade_order"])
        information_text = "\n".join(f"{shade} * {item['shade_qty'][shade]} PCS" for shade in item["shade_order"])
        row_number = ws.max_row + 1
        ws.append(
            [
                index,
                item["brand"],
                item["name"],
                "",
                shade_text,
                item["price"],
                item["qty"],
                f"=G{row_number}*K{row_number}",
                f"=F{row_number}*G{row_number}",
                information_text,
                round(item["line_weight"] / item["qty"], 6) if item["qty"] else 0,
            ]
        )
        min_row_height = 56
        text_height = max(len(item["shade_order"]), 1) * 15 + 18
        ws.row_dimensions[row_number].height = max(min_row_height, text_height)
        image_path = local_image_path(item["image"])
        if image_path:
            try:
                image = XLImage(str(image_path))
                target_width = 119
                if image.width:
                    image.height = int(image.height * (target_width / image.width))
                    image.width = target_width
                    ws.row_dimensions[row_number].height = max(min_row_height, image.height * 0.75 + 8, text_height)
                ws.add_image(image, f"D{row_number}")
            except Exception:
                pass

    item_end_row = ws.max_row
    formula_end_row = max(item_end_row, header_row + 500)
    ws.append([])
    summary_start = item_end_row + 2
    country_row = summary_start
    product_total_row = summary_start + 1
    shipping_weight_row = summary_start + 2
    shipping_cost_row = summary_start + 3
    detail_start_row = header_row + 1
    product_total_formula = f"=SUM(I{detail_start_row}:I{formula_end_row})"
    product_weight_formula = f"SUM(H{detail_start_row}:H{formula_end_row})"
    country_cell = f"J{country_row}"
    shipping_weight_cell = f"J{shipping_weight_row}"
    shipping_weight_formula = (
        f'=IF({country_cell}<>"Europe",{product_weight_formula},'
        f'IF({product_weight_formula}<=6,{product_weight_formula},'
        f'CEILING({product_weight_formula}+2,0.5)))'
    )
    shipping_cost_formula = (
        f'=IF({country_cell}="United States",'
        f'IF({shipping_weight_cell}<=0.7,48.8,IF({shipping_weight_cell}<=1.2,65.4,'
        f'IF({shipping_weight_cell}<=2,79.8,IF({shipping_weight_cell}<=3,84.2,'
        f'IF({shipping_weight_cell}<=4,94.2,IF({shipping_weight_cell}<=5,{shipping_weight_cell}*21.3,'
        f'IF({shipping_weight_cell}<=15,{shipping_weight_cell}*19.3,{shipping_weight_cell}*17.3))))))),'
        f'IF({shipping_weight_cell}<=0.7,31.2,IF({shipping_weight_cell}<=1.5,35.2,'
        f'IF({shipping_weight_cell}<=2,43.8,IF({shipping_weight_cell}<=3,52.3,'
        f'IF({shipping_weight_cell}<=4,61.8,IF({shipping_weight_cell}<=5,72.3,'
        f'IF({shipping_weight_cell}<=6,81.4,{shipping_weight_cell}*10.8))))))))'
    )
    summary_rows = [
        ("Shipping country", order.get("country") or "Europe"),
        ("Total product cost", product_total_formula),
        ("Shipping weight (kg)", shipping_weight_formula),
        ("SHIPPING COST", shipping_cost_formula),
        ("TOTAL", f"=J{product_total_row}+J{shipping_cost_row}"),
    ]
    for label, value in summary_rows:
        ws.append(["", "", "", "", "", "", "", "", label, value])

    widths = {
        "A": 8,
        "B": 18,
        "C": 46,
        "D": 12,
        "E": 18,
        "F": 12,
        "G": 10,
        "H": 18,
        "I": 16,
        "J": 24,
        "K": 14,
    }
    for column, width in widths.items():
        ws.column_dimensions[column].width = width
    for row in ws.iter_rows(min_row=header_row + 1, max_row=ws.max_row):
        for cell in row:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
    for row in range(header_row + 1, item_end_row + 1):
        ws[f"F{row}"].number_format = "$0.00"
        ws[f"H{row}"].number_format = "0.000"
        ws[f"I{row}"].number_format = "$0.00"
        ws[f"K{row}"].number_format = "0.000000"
    ws.column_dimensions["K"].hidden = True
    for row in range(summary_start, ws.max_row + 1):
        ws[f"I{row}"].font = Font(name="Arial", family=2, bold=True)
        ws[f"J{row}"].font = Font(name="Arial", family=2, bold=True)
        if ws[f"I{row}"].value in {"Total product cost", "SHIPPING COST", "TOTAL"}:
            ws[f"J{row}"].number_format = "$0.00"
        if ws[f"I{row}"].value == "Shipping weight (kg)":
            ws[f"J{row}"].number_format = "0.000"
    for row in ws.iter_rows():
        for cell in row:
            font = copy(cell.font)
            font.name = "Arial"
            font.family = 2
            font.scheme = None
            font.charset = None
            cell.font = font
    ws.freeze_panes = f"A{header_row + 1}"

    output = io.BytesIO()
    wb.save(output)
    return output.getvalue()


def build_order_workbook(cart_items, country):
    return build_order_workbook_from_data(prepare_order_data(cart_items, country))


def build_sales_report_workbook(rows):
    from copy import copy

    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Published Products"
    default_font = Font(name="Arial", size=11, family=2)
    wb._fonts[0] = default_font
    wb._named_styles["Normal"].font = default_font

    ws.merge_cells("A1:K1")
    ws["A1"] = "Published Products Sales Statistics"
    ws["A1"].font = Font(name="Arial", family=2, size=16, bold=True)
    ws["A2"] = "Published products, sorted by Brand A-Z. Sort Units Sold to find the top 20."
    ws["A2"].font = Font(name="Arial", family=2, italic=True, color="6B5E55")
    ws["A3"] = "Generated at"
    ws["B3"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now()))
    ws["A3"].font = Font(name="Arial", family=2, bold=True)
    ws.merge_cells("A4:K4")
    ws["A4"] = "Order details: enter one Shade/Type and quantity per line, e.g. 01 * 5 PCS. Leave unordered items blank."

    headers = [
        "Sales Rank",
        "Brand",
        "Item Name",
        "Picture",
        "Shade/Type",
        "Price (USD)",
        "Status",
        "Order Count",
        "Sales Revenue (USD)",
        "Order details",
        "Units Sold",
    ]
    header_row = 5
    for column, value in enumerate(headers, 1):
        cell = ws.cell(header_row, column, value)
        cell.fill = PatternFill("solid", fgColor="1F1A17")
        cell.font = Font(name="Arial", family=2, color="FFFFFF", bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for position, item in enumerate(rows, 1):
        row_number = header_row + position
        status = "Archived" if item["archived_at"] else ("Published" if item["published"] else "Draft")
        ws.append(
            [
                item.get("sales_rank", position),
                item["brand"],
                item["name"],
                "",
                "\n".join(product_shades(item)),
                item["price"],
                status,
                item["order_count"],
                item["revenue"],
                "",
                item["units_sold"],
            ]
        )
        for column in (2, 3, 5):
            ws.cell(row_number, column).data_type = "s"
        ws.cell(row_number, 5).number_format = "@"
        ws.cell(row_number, 10).number_format = "@"
        ws.cell(row_number, 10).fill = PatternFill("solid", fgColor="EAF3FF")
        shade_lines = ws.cell(row_number, 5).value.count("\n") + 1
        ws.row_dimensions[row_number].height = min(409, max(76, shade_lines * 14 + 8))
        image_path = make_thumbnail(item["image"], 96)
        if image_path:
            try:
                image = XLImage(str(image_path))
                scale = min(1, 96 / image.width, 96 / image.height)
                image.width = max(1, round(image.width * scale))
                image.height = max(1, round(image.height * scale))
                ws.row_dimensions[row_number].height = max(ws.row_dimensions[row_number].height, image.height * 0.75 + 8)
                ws.add_image(image, f"D{row_number}")
            except Exception:
                pass

    data_end_row = max(header_row + 1, header_row + len(rows))
    totals_row = header_row + len(rows) + 2
    ws.cell(totals_row, 8, "Published products total")
    ws.cell(totals_row, 8).font = Font(name="Arial", family=2, bold=True)
    ws.cell(totals_row, 9, f"=SUM(I{header_row + 1}:I{data_end_row})")
    ws.cell(totals_row, 9).number_format = "$0.00"
    ws.cell(totals_row, 9).font = Font(name="Arial", family=2, bold=True)
    ws.cell(totals_row, 11, f"=SUM(K{header_row + 1}:K{data_end_row})")
    ws.cell(totals_row, 11).font = Font(name="Arial", family=2, bold=True)

    widths = {
        "A": 12,
        "B": 18,
        "C": 52,
        "D": 14,
        "E": 36,
        "F": 14,
        "G": 12,
        "H": 14,
        "I": 20,
        "J": 30,
        "K": 14,
    }
    for column, width in widths.items():
        ws.column_dimensions[column].width = width
    for row in ws.iter_rows(min_row=header_row, max_row=ws.max_row, min_col=1, max_col=11):
        for cell in row:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            font = copy(cell.font)
            font.name = "Arial"
            font.family = 2
            font.scheme = None
            font.charset = None
            cell.font = font
    for row in range(header_row + 1, header_row + len(rows) + 1):
        ws[f"F{row}"].number_format = "$0.00"
        ws[f"H{row}"].number_format = "#,##0"
        ws[f"I{row}"].number_format = "$0.00"
        ws[f"K{row}"].number_format = "#,##0"
    ws.freeze_panes = "A6"
    ws.auto_filter.ref = f"A{header_row}:K{header_row + max(len(rows), 1)}"
    wb.calculation.fullCalcOnLoad = True
    wb.calculation.forceFullCalc = True
    wb.calculation.calcMode = "auto"

    output = io.BytesIO()
    wb.save(output)
    return output.getvalue()


class CatalogHandler(BaseHTTPRequestHandler):
    server_version = "LuxeCatalog/1.0"
    timeout = 120
    rbufsize = -1

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if urlparse(self.path).path.startswith("/api/"):
            self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' https://cdn.sheetjs.com; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self'",
        )
        super().end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        # Language prefix: /fr/, /de/, /it/, /es/, /zh/. No prefix = English.
        lang, bare_path = i18n.parse_prefix(parsed.path)
        # A localized page may link to an English-only report or order download.
        i18n.set_lang(i18n.DEFAULT_LANG if bare_path.endswith("/excel") else lang)
        if lang != i18n.DEFAULT_LANG:
            self.path = bare_path + (("?" + parsed.query) if parsed.query else "")
            parsed = urlparse(self.path)
        if parsed.path == "/":
            return self.handle_catalog_page(parse_qs(parsed.query, keep_blank_values=True))
        if parsed.path in ("/index.html", "/ordering/"):
            self.send_response(301)
            self.send_header("Location", "/" if parsed.path == "/index.html" else "/ordering")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if parsed.path == "/ordering":
            return text_response(self, 200, build_ordering_page(), "text/html; charset=utf-8", "no-cache")
        if parsed.path == "/robots.txt":
            return self.handle_robots()
        if parsed.path == "/sitemap.xml":
            return self.handle_sitemap()
        if parsed.path == "/llms.txt":
            return self.handle_llms()
        if parsed.path == "/indexnow-key.txt":
            key_file = Path('/var/lib/luxe-search/indexnow.key')
            if not key_file.is_file():
                return self.send_error(404)
            key = key_file.read_text().strip()
            if not re.fullmatch(r'[a-f0-9]{32,128}', key):
                return self.send_error(404)
            return text_response(self, 200, key, 'text/plain; charset=utf-8')
        if parsed.path.startswith("/product/"):
            product_id = unquote(parsed.path.removeprefix("/product/")).rstrip("/")
            return self.handle_product_page(product_id)
        if parsed.path == "/api/products":
            return self.handle_products(parse_qs(parsed.query))
        if parsed.path == "/api/me":
            return self.handle_me()
        if parsed.path == "/api/settings":
            return self.handle_settings_get()
        if parsed.path == "/api/admin/sales-report":
            return self.require_admin(self.handle_sales_report)
        if parsed.path == "/api/admin/sales-report/excel":
            return self.require_admin(self.handle_sales_report_download)
        if parsed.path == "/api/thumb":
            return self.handle_thumbnail(parse_qs(parsed.query))
        if parsed.path.startswith("/api/orders/") and parsed.path.endswith("/excel"):
            parts = parsed.path.strip("/").split("/")
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "orders" and parts[3] == "excel":
                return self.require_admin(lambda: self.handle_order_download(parts[2]))
        if parsed.path.startswith("/api/"):
            return json_response(self, 404, {"error": "Not found"})
        return self.serve_static(parsed.path)

    def do_HEAD(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html", "/ordering", "/ordering/", "/robots.txt", "/sitemap.xml", "/llms.txt") or path.startswith("/product/"):
            return self.do_GET()
        self.send_response(405)
        self.send_header("Allow", "GET")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        parsed = urlparse(self.path)
        i18n.set_lang(i18n.DEFAULT_LANG)
        # Already-open storefronts post to /fr/api/orders etc. Dispatch once,
        # without a redirect, and never alias login or other admin mutations.
        _, bare_path = i18n.parse_prefix(parsed.path)
        if bare_path == "/api/orders":
            self.path = "/api/orders"
            return self.handle_order_create()
        if parsed.path == "/api/admin/factory-orders/validate":
            return self.require_admin(self.handle_factory_validate)
        if parsed.path == "/api/admin/factory-orders/merge":
            return self.require_admin(self.handle_factory_merge)
        if parsed.path.startswith("/api/products/") and parsed.path.endswith("/restore"):
            product_id = unquote(parsed.path[len("/api/products/"):-len("/restore")])
            return self.require_admin(lambda: self.handle_product_restore(product_id))
        if parsed.path == "/api/login":
            return self.handle_login()
        if parsed.path == "/api/logout":
            return self.handle_logout()
        if parsed.path == "/api/orders/excel":
            return self.handle_order_excel()
        if parsed.path == "/api/products":
            return self.require_admin(self.handle_product_create)
        if parsed.path == "/api/uploads/images":
            return self.require_admin(self.handle_image_upload)
        return json_response(self, 404, {"error": "Not found"})

    def do_PUT(self):
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/products/"):
            product_id = unquote(parsed.path.removeprefix("/api/products/"))
            return self.require_admin(lambda: self.handle_product_update(product_id))
        if parsed.path == "/api/settings":
            return self.require_admin(self.handle_settings_put)
        return json_response(self, 404, {"error": "Not found"})

    def do_DELETE(self):
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/products/"):
            product_id = unquote(parsed.path.removeprefix("/api/products/"))
            return self.require_admin(lambda: self.handle_product_delete(product_id))
        return json_response(self, 404, {"error": "Not found"})

    def current_user(self):
        if hasattr(self, "_cached_user"):
            return self._cached_user
        jar = parse_cookie(self.headers.get("Cookie"))
        morsel = jar.get(SESSION_COOKIE)
        user = None
        if morsel:
            token = morsel.value
            with connect() as conn:
                row = conn.execute("SELECT username, expires_at FROM sessions WHERE token = ?", (token,)).fetchone()
                if row and row["expires_at"] >= now():
                    user = row["username"]
                elif row:
                    conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                    conn.commit()
        self._cached_user = user
        return user

    def require_admin(self, action):
        if not self.current_user():
            return json_response(self, 401, {"error": "Authentication required"})
        return action()

    def handle_me(self):
        username = self.current_user()
        return json_response(self, 200, {"authenticated": bool(username), "username": username})

    def handle_login(self):
        try:
            data = read_json_limited(self, 4096)
        except Exception:
            return json_response(self, 400, {"error": "Invalid JSON"})
        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        ip = client_ip(self)
        with connect() as conn:
            if login_is_rate_limited(conn, ip, username):
                conn.commit()
                return json_response(self, 429, {"error": "Too many failed login attempts. Please try again later."})
            row = conn.execute("SELECT * FROM admin_users WHERE username = ?", (username,)).fetchone()
            if not row or not verify_password(password, row["password_salt"], row["password_hash"]):
                record_login_failure(conn, ip, username)
                conn.commit()
                time.sleep(LOGIN_FAILURE_DELAY_SECONDS)
                return json_response(self, 401, {"error": "Username or password is incorrect."})
            token = secrets.token_urlsafe(32)
            expires_at = now() + SESSION_TTL_SECONDS
            conn.execute("INSERT INTO sessions (token, username, expires_at) VALUES (?, ?, ?)", (token, username, expires_at))
            clear_login_failures(conn, ip, username)
            conn.commit()
        body = json.dumps({"ok": True, "username": username}).encode("utf-8")
        cookie_flags = f"HttpOnly; SameSite=Lax; Path=/; Max-Age={SESSION_TTL_SECONDS}"
        if HTTPS_ENABLED:
            cookie_flags += "; Secure"
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Set-Cookie", f"{SESSION_COOKIE}={token}; {cookie_flags}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_logout(self):
        jar = parse_cookie(self.headers.get("Cookie"))
        token = jar.get(SESSION_COOKIE).value if jar.get(SESSION_COOKIE) else ""
        with connect() as conn:
            if token:
                conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                conn.commit()
        body = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Set-Cookie", f"{SESSION_COOKIE}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_robots(self):
        content = (
            "User-agent: *\n"
            "Allow: /\n"
            "Disallow: /api/\n"
            f"Sitemap: {PUBLIC_BASE_URL}/sitemap.xml\n"
        )
        return text_response(self, 200, content, "text/plain; charset=utf-8")

    def handle_sitemap(self):
        saved_lang = i18n.get_lang()
        i18n.set_lang(i18n.DEFAULT_LANG)
        try:
            with connect() as conn:
                rows = conn.execute(
                    """
                    SELECT id, name, image, images_json, brand, category, updated_at
                    FROM products
                    WHERE published = 1 AND archived_at = 0
                    ORDER BY updated_at DESC, id
                    """
                ).fetchall()

            def alt_links(path):
                parts = []
                for code in i18n.LANG_CODES:
                    url = PUBLIC_BASE_URL + i18n.localize_path(path, code)
                    parts.append(f'<xhtml:link rel="alternate" hreflang="{code}" href="{html.escape(url, quote=True)}"/>')
                return "".join(parts)

            entries = []
            for code in i18n.LANG_CODES:
                url = PUBLIC_BASE_URL + i18n.localize_path("/", code)
                entries.append(f"  <url><loc>{html.escape(url, quote=True)}</loc>{alt_links('/')}"
                               "<changefreq>daily</changefreq><priority>1.0</priority></url>")
            for code in i18n.LANG_CODES:
                url = PUBLIC_BASE_URL + i18n.localize_path("/ordering", code)
                entries.append(f"  <url><loc>{html.escape(url, quote=True)}</loc>{alt_links('/ordering')}</url>")
            for field in ('brand', 'category'):
                values = sorted({row[field] for row in rows if row[field] and row[field] != 'All'})
                for value in values:
                    changed = max(int(row['updated_at'] or 0) for row in rows if row[field] == value)
                    lastmod = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(changed)) if changed else ''
                    path = f"/?{urlencode({field: value})}"
                    for code in i18n.LANG_CODES:
                        url = PUBLIC_BASE_URL + i18n.localize_path("/", code) + f"?{urlencode({field: value})}"
                        entries.append(f'<url><loc>{html.escape(url, quote=True)}</loc>'
                                       f'{alt_links(path)}'
                                       f'{(f"<lastmod>{lastmod}</lastmod>" if lastmod else "")}</url>')
            for row in rows:
                updated_at = int(row["updated_at"] or 0)
                lastmod = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(updated_at)) if updated_at else ""
                product = product_from_row(row, translate=False)
                images = list(dict.fromkeys(filter(None, (absolute_media_url(value) for value in product['images']))))
                path = f"/product/{quote(str(row['id']), safe='')}"
                for code in i18n.LANG_CODES:
                    url = PUBLIC_BASE_URL + i18n.localize_path(path, code)
                    parts = [
                        "  <url>",
                        f"<loc>{html.escape(url, quote=True)}</loc>",
                        alt_links(path),
                        f"<lastmod>{lastmod}</lastmod>" if lastmod else "",
                        "<changefreq>weekly</changefreq><priority>0.8</priority>",
                    ]
                    for image in images[:1000]:
                        parts.extend(["<image:image>", f"<image:loc>{html.escape(image)}</image:loc>", "</image:image>"])
                    parts.append("</url>")
                    entries.append("".join(parts))
            sitemap = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
                'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1" '
                'xmlns:xhtml="http://www.w3.org/1999/xhtml">\n'
                + "\n".join(entries)
                + "\n</urlset>\n"
            )
            return text_response(self, 200, sitemap, "application/xml; charset=utf-8", "no-cache")
        finally:
            i18n.set_lang(saved_lang)

    def handle_llms(self):
        with connect() as conn:
            product_count = conn.execute(
                "SELECT COUNT(*) FROM products WHERE published = 1 AND archived_at = 0"
            ).fetchone()[0]
            brands = conn.execute(
                """
                SELECT brand, COUNT(*) AS count
                FROM products
                WHERE published = 1 AND archived_at = 0 AND brand <> ''
                GROUP BY brand
                ORDER BY count DESC, brand
                LIMIT 30
                """
            ).fetchall()
            categories = conn.execute(
                """
                SELECT category, COUNT(*) AS count
                FROM products
                WHERE published = 1 AND archived_at = 0 AND category <> ''
                GROUP BY category
                ORDER BY count DESC, category
                """
            ).fetchall()
        brand_text = ", ".join(f"[{row['brand']}]({collection_url('brand', row['brand'])}) ({row['count']})" for row in brands)
        category_text = ", ".join(f"[{row['category']}]({collection_url('category', row['category'])}) ({row['count']})" for row in categories)
        content = f"""# {SEO_SITE_NAME}

> A B2B wholesale cosmetics catalog for browsing products, choosing shades and quantities, and creating an order number for supplier confirmation.

## Canonical website

- [Product catalog]({PUBLIC_BASE_URL}/)
- [Ordering, payment and delivery]({PUBLIC_BASE_URL}/ordering)
- [Product and collection sitemap]({PUBLIC_BASE_URL}/sitemap.xml)
- Published products: {product_count}

## Catalog

- Major brands: {brand_text}
- Categories: {category_text}
- Product pages include brand, category, USD price, shade choices, product information and images.

## Ordering

1. Add products, shades and quantities to the cart.
2. Select Europe or United States for shipping.
3. Create an order number.
4. Send the order number through WhatsApp for availability confirmation.
5. The supplier provides an Alibaba payment link after details are agreed.

## Important product information

- Availability is confirmed manually after an order number is created.
- Sephora app scanning is not guaranteed.
- Products are replica products and are not sold as authentic branded goods.
- Goods are normally sent to the forwarder within three working days after payment.
- Forwarder delivery is usually 12 to 15 days.

## Contact workflow

Use the cart on {PUBLIC_BASE_URL}/ to create an order number, then continue the supplier conversation through the WhatsApp action provided by the website.
"""
        return text_response(self, 200, content, "text/plain; charset=utf-8")

    def handle_catalog_page(self, query):
        with connect() as conn:
            rows = conn.execute('SELECT * FROM products WHERE published = 1 AND archived_at = 0 ORDER BY sort_order ASC, brand, name').fetchall()
        products = [product_from_row(row) for row in rows]
        for field in ('brand', 'category'):
            value = query.get(field, [''])[0]
            if value and value != 'All' and not any(p[field] == value for p in products):
                return self.send_error(404, 'Collection not found')
        return text_response(self, 200, build_catalog_page(products, query), 'text/html; charset=utf-8', 'no-cache')

    def handle_product_page(self, product_id):
        if not product_id:
            return self.send_error(404)
        with connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM products
                WHERE id = ? AND published = 1 AND archived_at = 0
                """,
                (product_id,),
            ).fetchone()
            if not row:
                return self.send_error(404)
            product = product_from_row(row)
            related_rows = conn.execute(
                """
                SELECT * FROM products
                WHERE id <> ? AND published = 1 AND archived_at = 0
                    AND (brand = ? OR category = ?)
                ORDER BY CASE WHEN brand = ? THEN 0 ELSE 1 END,
                         sort_order ASC, name ASC
                LIMIT 8
                """,
                (product_id, product["brand"], product["category"], product["brand"]),
            ).fetchall()
        page = build_product_page(product, [product_from_row(item) for item in related_rows])
        return text_response(
            self,
            200,
            page,
            "text/html; charset=utf-8",
            cache_control="no-cache",
        )

    def handle_products(self, query):
        admin = bool(self.current_user())
        include_drafts = query.get("include_drafts", ["0"])[0] == "1" and admin
        include_archived = query.get("include_archived", ["0"])[0] == "1" and admin
        where = "" if include_archived else ("WHERE archived_at = 0" if include_drafts else "WHERE published = 1 AND archived_at = 0")
        with connect() as conn:
            rows = conn.execute(f"SELECT * FROM products {where} ORDER BY sort_order ASC, brand, name").fetchall()
            best_sellers = best_seller_ids(conn)
        current_time = now()
        # Admin editing views need source text; public API serves localized text.
        editing_view = include_drafts or include_archived
        products = [product_from_row(row, translate=not editing_view) for row in rows]
        for product in products:
            product["is_new_arrival"] = is_new_arrival(product, current_time)
            product["is_best_seller"] = product["id"] in best_sellers
        return json_response(self, 200, {"products": products, "lang": i18n.get_lang(), "ui": i18n.ui_for_client()})

    def handle_product_create(self):
        try:
            data = read_json(self)
            validate_product_input(data)
            with connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                assign_unique_product_id(conn, data)
                product_id = upsert_product(conn, data)
                conn.commit()
            return json_response(self, 200, {"ok": True, "id": product_id})
        except ValueError as exc:
            return json_response(self, 400, {"error": str(exc)})

    def handle_product_update(self, product_id):
        try:
            data = read_json(self)
            validate_product_input(data)
            data["id"] = product_id
            with connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute("SELECT archived_at, sku FROM products WHERE id = ?", (product_id,)).fetchone()
                if not existing:
                    return json_response(self, 404, {"error": "Product not found"})
                # Editing an archive preserves its state; only explicit restore publishes it.
                data["sku"] = existing["sku"]
                data["archived_at"] = existing["archived_at"]
                if existing["archived_at"]:
                    data["published"] = False
                upsert_product(conn, data)
                conn.commit()
            return json_response(self, 200, {"ok": True, "id": product_id})
        except ValueError as exc:
            return json_response(self, 400, {"error": str(exc)})

    def handle_factory_validate(self):
        if not FACTORY_UPLOAD_LOCK.acquire(blocking=False):
            return json_response(self, 409, {"error": "Another order batch is being checked. Please try again shortly."})
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0 or length > factory_orders.MAX_BATCH_BYTES:
                return json_response(self, 413, {"error": "Select order files with a combined size under 180 MB."})
            content_type = self.headers.get('Content-Type', '')
            if not content_type.lower().startswith('multipart/form-data') or '\r' in content_type or '\n' in content_type:
                raise ValueError('Upload the customer Excel files using the file selector.')
            # MIME parsing preserves binary XLSX bytes, including trailing CR/LF bytes.
            message = BytesParser(policy=policy.default).parsebytes(
                ('Content-Type: ' + content_type + '\r\nMIME-Version: 1.0\r\n\r\n').encode() + self.rfile.read(length))
            if not message.is_multipart():
                raise ValueError('Cannot read the uploaded file batch. Please select the files again.')
            files = [{'filename': Path(part.get_filename().replace('\\', '/')).name,
                      'data': part.get_payload(decode=True) or b''}
                     for part in message.iter_parts() if part.get_filename() is not None]
            if not files or len(files) > factory_orders.MAX_FILES:
                raise ValueError('Select between 1 and 20 customer order Excel files.')
            reports, errors, lines = factory_orders.validate_factory_files(files)
            if errors:
                return json_response(self, 422, {'ok': False, 'files': reports, 'errors': errors})
            token, rows = factory_orders.store_factory_batch(self.current_user(), reports, lines)
            return json_response(self, 200, {'ok': True, 'batch_token': token, 'files': reports,
                'errors': [], 'summary': {'files': len(files), 'source_rows': sum(r['item_rows'] for r in reports),
                    'factory_rows': rows, 'quantity': sum(r['quantity'] for r in reports)}})
        except ValueError as exc:
            return json_response(self, 400, {'error': str(exc)})
        except Exception:
            logger.exception('Factory order validation failed')
            return json_response(self, 500, {'error': 'Unable to check the batch. Please try again.'})
        finally:
            FACTORY_UPLOAD_LOCK.release()

    def handle_factory_merge(self):
        try:
            data = read_json_limited(self, 4096)
            workbook = factory_orders.build_factory_workbook(data.get('batch_token', ''), self.current_user())
            return binary_response(self, 200, workbook,
                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                'factory-order-' + time.strftime('%Y%m%d-%H%M%S') + '.xlsx')
        except ValueError as exc:
            return json_response(self, 400, {'error': str(exc)})
        except Exception:
            logger.exception('Factory order workbook generation failed')
            return json_response(self, 500, {'error': 'Unable to generate the factory order. Please upload and validate again.'})

    def handle_product_restore(self, product_id):
        timestamp = now()
        with connect() as conn:
            cursor = conn.execute(
                """UPDATE products SET archived_at = 0, published = 1, updated_at = ?,
                   first_published_at = CASE WHEN first_published_at = 0 THEN ? ELSE first_published_at END
                   WHERE id = ? AND archived_at > 0""",
                (timestamp, timestamp, product_id),
            )
            if not cursor.rowcount:
                existing = conn.execute("SELECT published FROM products WHERE id = ?", (product_id,)).fetchone()
                if not existing:
                    return json_response(self, 404, {"error": "Product not found"})
                if not existing["published"]:
                    return json_response(self, 409, {"error": "This product is a draft. Publish it from the editor."})
            conn.commit()
        return json_response(self, 200, {"ok": True, "id": product_id, "published": True})

    def handle_product_delete(self, product_id):
        with connect() as conn:
            cursor = conn.execute(
                "UPDATE products SET archived_at = ?, published = 0, updated_at = ? WHERE id = ?",
                (now(), now(), product_id),
            )
            conn.commit()
        if cursor.rowcount == 0:
            return json_response(self, 404, {"error": "Product not found"})
        return json_response(self, 200, {"ok": True, "archived": True})

    def handle_image_upload(self):
        try:
            content_type = self.headers.get("Content-Type", "")
            if content_type.lower().startswith("multipart/form-data"):
                files = parse_multipart_upload(self, MAX_IMAGE_BATCH_UPLOAD_BYTES)
            else:
                data = read_json_limited(self, MAX_IMAGE_BATCH_UPLOAD_BYTES * 2)
                files = data.get("files") or []
            urls = save_uploaded_images(files)
            return json_response(self, 200, {"ok": True, "urls": urls})
        except ValueError as exc:
            return json_response(self, 400, {"error": str(exc)})
        except Exception:
            logger.exception("Image upload failed")
            return json_response(self, 500, {"error": "Image upload failed. Please try again."})

    def handle_settings_get(self):
        with connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return json_response(self, 200, {"settings": {row["key"]: row["value"] for row in rows}})

    def handle_settings_put(self):
        data = read_json(self)
        whatsapp = str(data.get("whatsapp") or "").strip()
        with connect() as conn:
            conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", ("whatsapp", whatsapp))
            conn.commit()
        return json_response(self, 200, {"ok": True})

    def handle_sales_report(self):
        with connect() as conn:
            rows = sales_report_rows(conn, 20)
        return json_response(
            self,
            200,
            {
                "rows": rows,
                "total_units": sum(row["units_sold"] for row in rows),
                "total_revenue": round(sum(row["revenue"] for row in rows), 2),
                "generated_at": now(),
            },
        )

    def handle_sales_report_download(self):
        try:
            with connect() as conn:
                rows = sales_report_rows(conn, None, include_zero=True, sort_by_brand=True, published_only=True)
            workbook_data = build_sales_report_workbook(rows)
            filename = f"sales-report-published-products-{time.strftime('%Y%m%d', time.localtime())}.xlsx"
            return binary_response(
                self,
                200,
                workbook_data,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                filename,
            )
        except Exception:
            logger.exception("Sales report Excel download failed")
            return json_response(self, 500, {"error": "Unable to create sales report Excel. Please try again."})

    def handle_thumbnail(self, query):
        src = query.get("src", [""])[0]
        try:
            size = max(48, min(320, int(query.get("size", ["160"])[0] or 160)))
        except ValueError:
            size = 160
        thumb_path = make_thumbnail(src, size)
        if not thumb_path or not thumb_path.exists():
            return self.send_error(404)
        content_type = mimetypes.guess_type(thumb_path.name)[0] or "image/jpeg"
        file_size = thumb_path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        self.send_header("Content-Length", str(file_size))
        self.end_headers()
        with thumb_path.open("rb") as f:
            while chunk := f.read(65536):
                self.wfile.write(chunk)

    def handle_order_create(self):
        try:
            data = read_json(self)
            items = data.get("items") or []
            if not isinstance(items, list) or not items:
                raise ValueError("Cart is empty.")
            order = create_order_record(items, data.get("country") or "Europe")
            return json_response(
                self,
                200,
                {
                    "ok": True,
                    "orderNo": order["order_no"],
                    "country": order["country"],
                    "productTotal": order["product_total"],
                    "shippingWeight": order["shipping_weight"],
                    "shipping": order["shipping"],
                    "total": order["total"],
                },
            )
        except ValueError as exc:
            return json_response(self, 400, {"error": str(exc)})
        except Exception:
            logger.exception("Order creation failed")
            return json_response(self, 500, {"error": "Unable to create order. Please try again."})

    def handle_order_download(self, order_no):
        try:
            order = load_order_record(order_no)
            workbook_data = build_order_workbook_from_data(order)
            filename = f"order-{order['order_no']}.xlsx"
            return binary_response(
                self,
                200,
                workbook_data,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                filename,
            )
        except ValueError as exc:
            return json_response(self, 404, {"error": str(exc)})
        except Exception:
            logger.exception("Order Excel download failed")
            return json_response(self, 500, {"error": "Unable to download order Excel. Please try again."})

    def handle_order_excel(self):
        try:
            data = read_json(self)
            items = data.get("items") or []
            country = str(data.get("country") or "Europe").strip()
            if country not in VALID_SHIPPING_COUNTRIES:
                raise ValueError("Shipping country must be Europe or United States.")
            if not isinstance(items, list) or not items:
                raise ValueError("Cart is empty.")
            workbook_data = build_order_workbook(items, country)
            filename = f"order-{int(time.time())}.xlsx"
            return binary_response(
                self,
                200,
                workbook_data,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                filename,
            )
        except ValueError as exc:
            return json_response(self, 400, {"error": str(exc)})
        except Exception:
            logger.exception("Order Excel generation failed")
            return json_response(self, 500, {"error": "Unable to create order Excel. Please try again."})

    def serve_static(self, url_path):
        if url_path == "/":
            url_path = "/index.html"
        safe = Path(url_path.lstrip("/"))
        if ".." in safe.parts:
            return self.send_error(403)
        blocked_suffixes = {".py", ".sqlite3", ".db", ".zip", ".xlsx", ".xlsm", ".env", ".service", ".md", ".toml", ".sh", ".sqlite3-wal", ".sqlite3-shm"}
        blocked_dirs = {"scripts", "__pycache__", "deployment", "backups", "tests"}
        if safe.suffix.lower() in blocked_suffixes or any(part in blocked_dirs or part.startswith(".") for part in safe.parts):
            return self.send_error(403)
        path = ROOT / safe
        if safe.parts[:3] == ("src", "assets", "uploads"):
            upload_path = UPLOAD_DIR / Path(*safe.parts[3:])
            if upload_path.exists() and upload_path.is_file():
                path = upload_path
        if not path.exists() or path.is_dir():
            return self.send_error(404)
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        try:
            stat = path.stat()
        except OSError:
            return self.send_error(404)
        etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(stat.st_size))
        self.send_header("ETag", etag)
        if path.suffix.lower() in {".html", ".js", ".css", ".json"}:
            self.send_header("Cache-Control", "no-store, max-age=0")
        elif content_type.startswith("image/"):
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        self.end_headers()
        with path.open("rb") as f:
            while chunk := f.read(65536):
                self.wfile.write(chunk)

    def log_message(self, fmt, *args):
        logger.info("%s %s", self.address_string(), fmt % args)


if __name__ == "__main__":
    init_db()
    httpd = ThreadingHTTPServer((HOST, PORT), CatalogHandler)
    httpd.daemon_threads = True
    logger.info("Luxe catalog server running on http://%s:%s", HOST, PORT)
    logger.info("SQLite database: %s", DB_PATH)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Server shutting down")
        httpd.shutdown()
