"""Publish smaller static catalog images without changing product records or uploads."""
import hashlib
import io
import json
import logging
import tempfile
from functools import lru_cache
from pathlib import Path


SIZES = {"full": (None, 90), "card": (768, 85), "thumb": (160, 80)}
PUBLIC_PREFIX = "/src/assets/uploads/_optimized/"


def asset_key(url):
    return "/" + str(url or "").strip().replace("\\", "/").removeprefix("./").lstrip("/")


@lru_cache(maxsize=2)
def _read_index(path, mtime):
    return json.loads(path.read_bytes())


def index(upload_dir):
    path = upload_dir / "_thumbs" / "variants.json"
    try:
        return _read_index(path, path.stat().st_mtime_ns)
    except (OSError, ValueError):
        return {}


def _publish(path, content, public=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
    try:
        temporary.write_bytes(content)
        if public:
            temporary.chmod(0o644)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _encode(source, target, token):
    from PIL import Image, ImageOps

    best_size = source.stat().st_size
    best_url = None
    variants = {}
    with Image.open(source) as original:
        # Phone MPO files contain a primary JPEG and auxiliary frames, not a timeline.
        animated = original.format != "MPO" and getattr(original, "is_animated", False)
        if (animated or original.mode == "CMYK"
                or original.width * original.height > 32_000_000):
            return {}
        image = ImageOps.exif_transpose(original)
        if image.mode not in ("RGB", "RGBA") or "transparency" in image.info:
            image = image.convert("RGBA")
        for kind, (edge, quality) in SIZES.items():
            view = image
            if edge and max(image.size) > edge:
                scale = edge / max(image.size)
                size = tuple(max(1, round(n * scale)) for n in image.size)
                view = image.resize(size, Image.Resampling.LANCZOS, reducing_gap=3)
            elif edge or original.format == "WEBP":
                # Don't recompress an existing full-size WebP or upscale small sources.
                if best_url:
                    variants[kind] = best_url
                continue
            buf = io.BytesIO()
            view.save(buf, "WEBP", quality=quality, method=4,
                      icc_profile=image.info.get("icc_profile") or b"")
            if buf.tell() < best_size:
                name = f"{token}-{kind}.webp"
                _publish(target / name, buf.getvalue(), public=True)
                best_size = buf.tell()
                best_url = PUBLIC_PREFIX + name
            if best_url:
                variants[kind] = best_url
    return variants


def optimize(urls, resolve, upload_dir):
    from PIL import features

    if not features.check("webp"):
        raise RuntimeError("Pillow requires WebP support")
    target = upload_dir / "_optimized"
    manifest = upload_dir / "_thumbs" / "variants.json"
    previous = index(upload_dir)
    entries = {}
    changed = failed = 0

    def save():
        _publish(manifest, json.dumps(entries, separators=(",", ":")).encode())

    pending = []
    for key in dict.fromkeys(map(asset_key, urls)):
        source = resolve(key)
        if not source:
            continue
        stat = source.stat()
        signature = f"v1|{SIZES}|{key}|{stat.st_mtime_ns}|{stat.st_size}"
        token = hashlib.sha256(signature.encode()).hexdigest()[:24]
        old = previous.get(key)
        if old and old["token"] == token and (old["urls"] or old.get("checked_mpo")) and all(
                (target / Path(url).name).is_file() for url in old["urls"].values()):
            entries[key] = old
        else:
            pending.append((key, source, token))
    for key, source, token in pending:
        try:
            variants = _encode(source, target, token)
        except Exception:
            logging.exception("Could not optimize %s", key)
            failed += 1
            continue
        entries[key] = {"token": token, "urls": variants}
        if not variants:
            entries[key]["checked_mpo"] = True
        changed += 1
        if changed % 20 == 0:
            save()
    if entries != previous:
        save()
    logging.info("Catalog images: indexed=%d processed=%d failed=%d", len(entries), changed, failed)
    return changed, failed


if __name__ == "__main__":
    import sqlite3
    from contextlib import closing
    import server

    with closing(sqlite3.connect(server.DB_PATH.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        products = [server.product_from_row(row) for row in db.execute(
            "SELECT * FROM products ORDER BY (published=1 AND archived_at=0) DESC, updated_at DESC")]
    # Publish storefront cards first, then galleries and archived inventory.
    urls = [p["image"] for p in products if p["published"] and not p["archived_at"]]
    urls.extend(url for p in products for url in p["images"])
    optimize(urls, server.local_image_path, server.UPLOAD_DIR)
