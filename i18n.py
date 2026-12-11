"""Internationalization support for the Luxe catalog.

Design notes:
- Language is stored in a thread-local context. The HTTP server is threaded,
  so each request has its own language without touching function signatures.
- English is the default and has NO url prefix. Other languages use /fr/, /de/,
  /it/, /es/, /zh/.
- Product translations live in the product_i18n table; missing translations
  fall back to the English source, so the site never renders empty content.
"""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

DEFAULT_LANG = "en"
LANGUAGES = {
    "en": {"label": "English", "native": "English"},
    "fr": {"label": "French", "native": "Français"},
    "de": {"label": "German", "native": "Deutsch"},
    "it": {"label": "Italian", "native": "Italiano"},
    "es": {"label": "Spanish", "native": "Español"},
    "zh": {"label": "Chinese", "native": "中文"},
}
LANG_CODES = tuple(LANGUAGES)
TRANSLATION_LANGS = tuple(code for code in LANG_CODES if code != DEFAULT_LANG)

_local = threading.local()
_UI: dict[str, dict[str, str]] = {}
_TERMS: dict[str, dict[str, str]] = {}


def load(root: Path | str) -> None:
    """Load UI strings and term dictionary from the i18n directory."""
    base = Path(root)
    for name, target in (("ui.json", _UI), ("terms.json", _TERMS)):
        path = base / name
        if not path.is_file():
            raise FileNotFoundError(f"i18n catalog missing: {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        target.clear()
        target.update(data)


def set_lang(lang: str | None) -> str:
    code = lang if lang in LANGUAGES else DEFAULT_LANG
    _local.lang = code
    return code


def get_lang() -> str:
    return getattr(_local, "lang", DEFAULT_LANG)


def t(key: str, **kwargs) -> str:
    """Translate a UI key for the current request language.

    Missing keys fall back to English, then to the key itself, so a partial
    translation can never break a page.
    """
    lang = get_lang()
    table = _UI.get(lang, {})
    value = table.get(key)
    if value is None:
        value = _UI.get(DEFAULT_LANG, {}).get(key, key)
    if kwargs:
        try:
            value = value.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            pass
    return value


def url_prefix(lang: str | None = None) -> str:
    code = lang or get_lang()
    return "" if code == DEFAULT_LANG else f"/{code}"


def localize_path(path: str, lang: str | None = None) -> str:
    """Add the language prefix to an absolute site path.

    Examples: "/" -> "/fr/", "/product/CT-01" -> "/de/product/CT-01"
    """
    if not path.startswith("/"):
        path = "/" + path
    prefix = url_prefix(lang)
    if not prefix:
        return path
    return prefix + path if path != "/" else prefix + "/"


def parse_prefix(path: str) -> tuple[str, str]:
    """Split a request path into (language, remaining path).

    "/fr/product/CT-01" -> ("fr", "/product/CT-01")
    "/product/CT-01"     -> ("en", "/product/CT-01")
    """
    parts = path.strip("/").split("/", 1)
    if parts and parts[0] in LANGUAGES and parts[0] != DEFAULT_LANG:
        rest = "/" + parts[1] if len(parts) > 1 else "/"
        return parts[0], rest
    return DEFAULT_LANG, path if path.startswith("/") else "/" + path


def build_hreflang(base_url: str, path: str) -> str:
    """Build <link rel=alternate hreflang=...> tags for a path (no lang prefix)."""
    tags = []
    for code in LANG_CODES:
        url = base_url.rstrip("/") + localize_path(path, code)
        tags.append(f'<link rel="alternate" hreflang="{code}" href="{html_escape(url)}">')
    xdefault = base_url.rstrip("/") + (path if path.startswith("/") else "/" + path)
    tags.append(f'<link rel="alternate" hreflang="x-default" href="{html_escape(xdefault)}">')
    return "\n".join(tags)


def html_escape(value: str) -> str:
    import html

    return html.escape(str(value), quote=True)


def language_switcher(current_path: str) -> str:
    """Render the top-right language selector.

    current_path must NOT include a language prefix. Switching rebuilds the
    same path under the selected language prefix.
    """
    current = get_lang()
    label_text = t("switcher.label")
    options = []
    for code, meta in LANGUAGES.items():
        target = localize_path(current_path, code)
        selected = " selected" if code == current else ""
        options.append(
            f'<option value="{html_escape(target)}"{selected}>{html_escape(meta["native"])}</option>'
        )
    return (
        '<div class="lang-switch">'
        f'<label class="lang-label" for="lang-select" aria-label="{html_escape(label_text)}">'
        '<svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true">'
        '<circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="1.6"/>'
        '<path d="M3 12h18M12 3c2.6 2.4 4 5.5 4 9s-1.4 6.6-4 9c-2.6-2.4-4-5.5-4-9s1.4-6.6 4-9z" '
        'fill="none" stroke="currentColor" stroke-width="1.4"/></svg>'
        f'<span>{html_escape(LANGUAGES[current]["native"])}</span></label>'
        f'<select id="lang-select" class="lang-select" data-i18n-switch aria-label="{html_escape(label_text)}">'
        + "".join(options)
        + "</select></div>"
    )


def source_hash(product: dict) -> str:
    """Hash the translatable source fields to detect new or edited products."""
    fields = (
        str(product.get("name") or ""),
        str(product.get("description") or ""),
        str(product.get("brand") or ""),
        str(product.get("category") or ""),
        str(product.get("colors_json") if "colors_json" in product else json.dumps(product.get("colors") or [], ensure_ascii=False)),
    )
    return hashlib.sha256("\x1f".join(fields).encode("utf-8")).hexdigest()[:16]


def translated_product(product: dict, row: dict | None) -> dict:
    """Overlay translated fields onto an English product dict.

    Fields not present in the translation row keep their English values.
    """
    if not row:
        return product
    result = dict(product)
    for field in ("name", "description", "brand", "category"):
        value = row.get(field)
        if value:
            result[field] = value
    colors_json = row.get("colors_json")
    if colors_json:
        try:
            result["colors"] = json.loads(colors_json)
        except (json.JSONDecodeError, TypeError):
            pass
    return result


def translation_for(conn, product_id: str, lang: str | None = None) -> dict | None:
    """Fetch a product translation row; None means fall back to English.

    Accepts an existing SQLite connection to reuse the caller's transaction.
    """
    if not conn or not product_id:
        return None
    code = lang or get_lang()
    if code == DEFAULT_LANG:
        return None
    try:
        row = conn.execute(
            "SELECT name, description, brand, category, colors_json "
            "FROM product_i18n WHERE product_id = ? AND lang = ?",
            (product_id, code),
        ).fetchone()
    except Exception:
        return None  # table not installed yet -> English fallback
    if not row:
        return None
    return dict(row)


def term(text: str) -> str:
    """Translate a fixed terminology phrase (brand/category/unit) if known."""
    table = _TERMS.get(get_lang(), {})
    return table.get(text, text)


def category_label(value: str) -> str:
    """Display label for a category whose stored value is English.

    Falls back to the raw value for categories with no entry yet, so a newly
    added category never renders as a raw translation key.
    """
    if not value or value == "All":
        return t("catalog.all_option")
    key = "category." + value
    table = _UI.get(get_lang(), _UI.get(DEFAULT_LANG, {}))
    return table.get(key, value)


def ui_for_client() -> dict[str, str]:
    """Full UI dictionary for the current language (injected into the page)."""
    return dict(_UI.get(get_lang(), _UI.get(DEFAULT_LANG, {})))
