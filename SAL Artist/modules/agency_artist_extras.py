"""Hilfsfunktionen für Künstler-Website-Module, Foto-Galerie, Video-Parser und Shirtee-Shop-API."""
from decimal import Decimal, InvalidOperation
import http.client
from io import BytesIO
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, Request as OutboundRequest, build_opener

from PIL import Image, ImageOps, UnidentifiedImageError


WEBSITE_MODULES = (
    ("geschichte", "Meine Geschichte", "Biografie und Hintergrund des Künstlers.", True),
    ("musik", "Musik", "Veröffentlichungen, Releases und Musikplayer.", True),
    ("videos", "Videos", "Video-Kategorien mit SAL-Videos, YouTube und direktem Player.", True),
    ("fotos", "Fotos / Galerie", "Foto-Alben anlegen, Bilder hochladen und als Galerie anzeigen.", False),
    ("news", "Website-News", "Aktuelle Neuigkeiten und Ankündigungen.", True),
    ("shop", "Künstler-Shop", "Merchandise, eigene Artikel, Print-on-Demand und PayPal-Kasse.", True),
    ("kontakt", "Kontakt", "Booking- und Kontaktformular für Anfragen.", True),
)

SHOP_PROVIDER_MODULES = (
    ("shop_spreadconnect", "Spreadconnect (login.spreadconnect.app)", "Print-on-Demand über Spreadconnect verknüpfen (Artikel laden, importieren & Bestellungen senden).", True),
    ("shop_shirtee", "Shirtee (Print-on-Demand)", "Print-on-Demand-Anbindung für Shirtee (bei Nichtverwendung einfach deaktivieren).", False),
)

SPREADCONNECT_ENDPOINTS = (
    ("https://rest.spod.com", "Live Standard (rest.spod.com)"),
    ("https://api.spreadconnect.app", "Live App-API (api.spreadconnect.app)"),
    ("https://rest.spod-staging.com", "Staging / Test (rest.spod-staging.com)"),
    ("https://rest.spreadconnect-staging.app", "Staging App-API (rest.spreadconnect-staging.app)"),
)
ALLOWED_SPREADCONNECT_BASES = {url for url, _ in SPREADCONNECT_ENDPOINTS}

DEFAULT_ENABLED_MODULES = (
    tuple(key for key, _, _, enabled in WEBSITE_MODULES if enabled)
    + tuple(key for key, _, _, enabled in SHOP_PROVIDER_MODULES if enabled)
)
ALL_MODULE_KEYS = (
    tuple(key for key, _, _, _ in WEBSITE_MODULES)
    + tuple(key for key, _, _, _ in SHOP_PROVIDER_MODULES)
)

SAL_VIDEO_ID_RE = re.compile(r"^[a-f0-9]{32}$", re.IGNORECASE)
MAX_GALLERY_BYTES = 12 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def parse_enabled_modules(raw: str | None) -> tuple[str, ...]:
    if raw is None or not str(raw).strip():
        return ("startseite",) + DEFAULT_ENABLED_MODULES
    parts = [p.strip().lower() for p in str(raw).split(",") if p.strip()]
    valid = [p for p in parts if p in ALL_MODULE_KEYS]
    return ("startseite",) + tuple(dict.fromkeys(valid))


def prepare_gallery_photo(raw_bytes: bytes) -> bytes:
    if not raw_bytes:
        raise ValueError("Die hochgeladene Datei ist leer.")
    if len(raw_bytes) > MAX_GALLERY_BYTES:
        raise ValueError("Das Bild ist größer als 12 MB.")
    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGB")
            img.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
            out = BytesIO()
            img.save(out, format="WEBP", quality=84, method=4)
            return out.getvalue()
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Die Datei ist kein gültiges Bild (JPG, PNG, WebP oder GIF).") from exc


def extract_video_source(raw_value: str) -> dict[str, str]:
    """Erkennt SAL-Videos, YouTube, Vimeo oder direkte MP4/WebM-Quellen aus Link oder ID."""
    value = (raw_value or "").strip()
    if not value:
        return {"source_type": "", "sal_video_id": "", "source_url": "", "embed_url": ""}
    if SAL_VIDEO_ID_RE.fullmatch(value):
        vid = value.lower()
        return {"source_type": "sal_video", "sal_video_id": vid, "source_url": f"/SALVideos/watch/{vid}", "embed_url": ""}
    parts = urlsplit(value)
    path_segs = [seg for seg in parts.path.strip("/").split("/") if seg]
    # Check SAL Videos patterns: /watch/<32hex>, /SALVideos/watch/<32hex>, /shorts/<32hex>, /embed/<32hex>, /media/<32hex>
    for idx, seg in enumerate(path_segs):
        if seg.lower() in {"watch", "shorts", "embed", "media"} and idx + 1 < len(path_segs):
            cand = path_segs[idx + 1]
            if SAL_VIDEO_ID_RE.fullmatch(cand):
                vid = cand.lower()
                return {"source_type": "sal_video", "sal_video_id": vid, "source_url": value, "embed_url": ""}
    host = (parts.hostname or "").lower()
    if parts.scheme == "https" and host and parts.username is None and parts.password is None:
        youtube_id = ""
        if host in {"www.youtube.com", "youtube.com", "m.youtube.com"}:
            if path_segs == ["watch"]:
                youtube_id = parse_qs(parts.query).get("v", [""])[0]
            elif len(path_segs) >= 2 and path_segs[0] in {"shorts", "embed", "live"}:
                youtube_id = path_segs[1]
        elif host == "youtu.be" and len(path_segs) >= 1:
            youtube_id = path_segs[0]
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", youtube_id):
            return {
                "source_type": "youtube",
                "sal_video_id": "",
                "source_url": value,
                "embed_url": f"https://www.youtube-nocookie.com/embed/{youtube_id}",
            }
        if host in {"vimeo.com", "www.vimeo.com", "player.vimeo.com"} and path_segs and re.fullmatch(r"[0-9]{1,16}", path_segs[-1]):
            return {
                "source_type": "vimeo",
                "sal_video_id": "",
                "source_url": value,
                "embed_url": f"https://player.vimeo.com/video/{path_segs[-1]}",
            }
        if parts.path.lower().endswith((".mp4", ".webm", ".mov", ".m4v")):
            return {"source_type": "direct", "sal_video_id": "", "source_url": value, "embed_url": ""}
    return {"source_type": "", "sal_video_id": "", "source_url": "", "embed_url": ""}


def _parse_decimal(val, default="0.00") -> str:
    if val is None or val == "":
        return default
    try:
        d = Decimal(str(val).strip().replace(",", "."))
        if d < 0:
            return default
        return f"{d:.2f}"
    except (InvalidOperation, ValueError):
        return default


def _first_image_url(item: dict) -> str:
    for key in ("image_url", "mockup_url", "preview_url", "image", "thumbnail", "picture", "main_image"):
        val = item.get(key)
        if isinstance(val, str) and val.startswith("https://"):
            return val
        if isinstance(val, dict):
            for sub in ("url", "src", "href", "front"):
                sv = val.get(sub)
                if isinstance(sv, str) and sv.startswith("https://"):
                    return sv
    for key in ("images", "mockups", "pictures", "media"):
        arr = item.get(key)
        if isinstance(arr, list):
            for entry in arr:
                if isinstance(entry, str) and entry.startswith("https://"):
                    return entry
                if isinstance(entry, dict):
                    for sub in ("url", "src", "href", "image_url", "mockup_url"):
                        sv = entry.get(sub)
                        if isinstance(sv, str) and sv.startswith("https://"):
                            return sv
    variants = item.get("variants") or item.get("products") or item.get("articles") or []
    if isinstance(variants, list):
        for v in variants:
            if isinstance(v, dict):
                found = _first_image_url(v)
                if found:
                    return found
    return ""


def normalize_shirtee_products(payload) -> list[dict]:
    """Normalisiert verschiedene Shirtee-API-JSON-Antwortformate zu einer einheitlichen Produktliste."""
    raw_list = []
    if isinstance(payload, list):
        raw_list = payload
    elif isinstance(payload, dict):
        for key in ("data", "products", "items", "result", "results", "catalog", "records"):
            cand = payload.get(key)
            if isinstance(cand, list):
                raw_list = cand
                break
            if isinstance(cand, dict):
                for sub in ("products", "items", "data"):
                    if isinstance(cand.get(sub), list):
                        raw_list = cand[sub]
                        break
                if raw_list:
                    break
        if not raw_list and any(k in payload for k in ("main_sku", "sku", "product_name", "name")):
            raw_list = [payload]

    result = []
    seen_skus = set()
    for idx, entry in enumerate(raw_list):
        if not isinstance(entry, dict):
            continue
        sku = str(
            entry.get("main_sku")
            or entry.get("sku")
            or entry.get("product_sku")
            or entry.get("article_sku")
            or entry.get("id")
            or f"SHIRTEE-{idx + 1}"
        ).strip()[:128]
        if not sku or sku in seen_skus:
            continue
        seen_skus.add(sku)
        name = str(
            entry.get("product_name")
            or entry.get("name")
            or entry.get("title")
            or sku
        ).strip()[:180]
        description = str(
            entry.get("description")
            or entry.get("short_description")
            or entry.get("product_description")
            or ""
        ).strip()[:4000]
        price_val = None
        for pk in ("retail_price", "selling_price", "price", "sale_price", "base_price", "net_price", "gross_price"):
            if entry.get(pk) not in (None, "", 0, "0"):
                price_val = entry.get(pk)
                break
        variants = entry.get("variants") or entry.get("articles") or []
        if price_val is None and isinstance(variants, list):
            for v in variants:
                if isinstance(v, dict):
                    for pk in ("retail_price", "selling_price", "price", "base_price"):
                        if v.get(pk) not in (None, "", 0, "0"):
                            price_val = v.get(pk)
                            break
                if price_val is not None:
                    break
        price = _parse_decimal(price_val, "19.90")
        image_url = _first_image_url(entry)
        result.append({
            "sku": sku,
            "name": name,
            "description": description,
            "price": price,
            "image_url": image_url,
            "variants_count": len(variants) if isinstance(variants, list) else 0,
        })
    return result


def fetch_shirtee_products(api_key: str, *, limit: int = 100, offset: int = 0) -> tuple[list[dict], str]:
    """Ruft den Produktkatalog von Shirtee ab und liefert (produkte, hinweis)."""
    url = f"https://api.shirtee.cloud/apiOrder/products?Limit={int(limit)}&Offset={int(offset)}"
    req = OutboundRequest(url, headers={"X-API-Key": api_key, "Accept": "application/json", "User-Agent": "SAL-Agency/1.0"})
    try:
        with build_opener(_NoRedirect()).open(req, timeout=12) as response:
            data = response.read(2 * 1024 * 1024 + 1)
            content_type = response.headers.get("Content-Type", "unbekannt").split(";", 1)[0]
            if len(data) > 2 * 1024 * 1024:
                raise ValueError("Die Shirtee-Antwort ist größer als 2 MiB.")
            try:
                payload = json.loads(data)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"HTTP {response.status} mit Antworttyp {content_type}; erwartet wurde JSON.") from exc
    except HTTPError as exc:
        raise ValueError(
            f"Shirtee lehnte die Anfrage mit HTTP {exc.code} ab. Bitte API-Schlüssel, Berechtigung und IP-Freigabe prüfen."
        ) from exc
    except URLError as exc:
        raise ValueError("Shirtee ist vom Server aus nicht erreichbar (DNS/Firewall/HTTPS prüfen).") from exc
    except OSError as exc:
        raise ValueError(f"Verbindungsfehler zu Shirtee: {exc}") from exc

    if not isinstance(payload, (list, dict)):
        raise ValueError(f"Unerwartetes JSON-Format von Shirtee ({type(payload).__name__}).")
    products = normalize_shirtee_products(payload)
    if not products and isinstance(payload, dict):
        keys = ", ".join(list(payload.keys())[:8])
        return [], f"Verbindung erfolgreich, aber keine Produkte im JSON gefunden (Schlüssel: {keys or 'leer'})."
    return products, f"{len(products)} Produkt(e) von Shirtee geladen."


def _extract_sc_price(obj: dict) -> str | None:
    if not isinstance(obj, dict):
        return None
    for key in ("d2cPrice", "retailPrice", "sellingPrice", "price", "b2bPrice", "basePrice"):
        val = obj.get(key)
        if val is None or val == "":
            continue
        if isinstance(val, dict):
            amt = val.get("amount") if val.get("amount") is not None else val.get("value")
            if amt not in (None, ""):
                return _parse_decimal(amt, "0.00")
        else:
            parsed = _parse_decimal(val, "")
            if parsed:
                return parsed
    return None


def _clean_https_url(val: str) -> str:
    if not isinstance(val, str):
        return ""
    v = val.strip()
    if v.startswith("//"):
        return "https:" + v
    if v.startswith("http://"):
        return "https://" + v[7:]
    if v.startswith("https://"):
        return v
    return ""


def _extract_sc_image(obj: dict, _depth: int = 0) -> str:
    if not isinstance(obj, dict) or _depth > 6:
        return ""
    for key in ("imageUrl", "image_url", "mockupUrl", "previewUrl", "url", "src"):
        u = _clean_https_url(obj.get(key))
        if u:
            return u
    for arr_key in ("images", "mockups", "views", "configurations"):
        arr = obj.get(arr_key)
        if isinstance(arr, list):
            for entry in arr:
                u = _clean_https_url(entry) if isinstance(entry, str) else ""
                if u:
                    return u
                if isinstance(entry, dict):
                    found = _extract_sc_image(entry, _depth + 1)
                    if found:
                        return found
                    img_sub = entry.get("image")
                    if isinstance(img_sub, dict):
                        found = _extract_sc_image(img_sub, _depth + 1)
                        if found:
                            return found
    variants = obj.get("variants")
    if isinstance(variants, list):
        for v in variants:
            if isinstance(v, dict):
                found = _extract_sc_image(v, _depth + 1)
                if found:
                    return found
    return ""


def normalize_spreadconnect_articles(payload) -> list[dict]:
    """Normalisiert Spreadconnect/SPOD GET /articles Antworten in eine einheitliche Produktliste."""
    raw_list = []
    if isinstance(payload, list):
        raw_list = payload
    elif isinstance(payload, dict):
        for key in ("items", "articles", "data", "products", "results", "content"):
            cand = payload.get(key)
            if isinstance(cand, list):
                raw_list = cand
                break
            if isinstance(cand, dict):
                for sub in ("items", "articles", "products", "data"):
                    if isinstance(cand.get(sub), list):
                        raw_list = cand[sub]
                        break
                if raw_list:
                    break
        if not raw_list and isinstance(payload.get("_embedded"), dict):
            for sub in ("articles", "items", "products"):
                if isinstance(payload["_embedded"].get(sub), list):
                    raw_list = payload["_embedded"][sub]
                    break
        if not raw_list and any(k in payload for k in ("id", "articleId", "title", "variants")):
            raw_list = [payload]

    result = []
    seen = set()
    for idx, entry in enumerate(raw_list):
        if not isinstance(entry, dict):
            continue
        art_id = str(entry.get("id") or entry.get("articleId") or f"SC-{idx + 1}").strip()[:64]
        variants = entry.get("variants") if isinstance(entry.get("variants"), list) else []
        first_var = next((v for v in variants if isinstance(v, dict)), None)
        sku = str(
            (first_var.get("sku") if first_var else "")
            or entry.get("sku")
            or f"SC-{art_id}"
        ).strip()[:128]
        dedup_key = f"{art_id}:{sku}"
        if not dedup_key or dedup_key in seen:
            continue
        seen.add(dedup_key)
        name = str(entry.get("title") or entry.get("name") or f"Spreadconnect Artikel {art_id}").strip()[:180]
        desc = str(entry.get("description") or "").strip()[:3600]
        price = _extract_sc_price(entry)
        if not price and first_var:
            price = _extract_sc_price(first_var)
        if not price:
            for v in variants:
                if isinstance(v, dict):
                    price = _extract_sc_price(v)
                    if price:
                        break
        price = price or "24.90"
        image_url = _extract_sc_image(entry)
        sizes = []
        colors = []
        for v in variants:
            if isinstance(v, dict):
                s = str(v.get("sizeName") or v.get("size") or "").strip()
                c = str(v.get("appearanceName") or v.get("colorName") or v.get("color") or "").strip()
                if s and s not in sizes:
                    sizes.append(s)
                if c and c not in colors:
                    colors.append(c)
        summary_parts = []
        if colors:
            summary_parts.append("Farben: " + ", ".join(colors[:8]))
        if sizes:
            summary_parts.append("Größen: " + ", ".join(sizes[:10]))
        result.append({
            "article_id": art_id,
            "sku": sku,
            "name": name,
            "description": desc,
            "price": price,
            "image_url": image_url,
            "variants_count": len(variants),
            "variants_summary": " · ".join(summary_parts),
        })
    return result


def fetch_spreadconnect_articles(api_key: str, *, base_url: str = "https://rest.spod.com", limit: int = 50, offset: int = 0) -> tuple[list[dict], str]:
    """Ruft Artikel über die Spreadconnect (SPOD) REST API ab (sicheres limit<=50 + Fallback)."""
    base = (base_url or "https://rest.spod.com").strip().rstrip("/")
    if base not in ALLOWED_SPREADCONNECT_BASES:
        base = "https://rest.spod.com"
    safe_limit = max(1, min(int(limit), 50))
    candidates = [base]
    if base == "https://rest.spod.com":
        candidates.append("https://api.spreadconnect.app")
    elif base == "https://api.spreadconnect.app":
        candidates.append("https://rest.spod.com")

    last_err = None
    payload = None
    used_base = base
    for cand in candidates:
        urls = [
            f"{cand}/articles?limit={safe_limit}&offset={int(offset)}",
            f"{cand}/articles",
        ]
        for url in urls:
            req = OutboundRequest(
                url,
                headers={
                    "X-SPOD-ACCESS-TOKEN": api_key,
                    "Accept": "application/json",
                    "User-Agent": "SAL-Agency/1.0",
                },
            )
            try:
                with build_opener(_NoRedirect()).open(req, timeout=10) as response:
                    data = response.read(4 * 1024 * 1024 + 1)
                    if len(data) > 4 * 1024 * 1024:
                        raise ValueError("Die Spreadconnect-Antwort ist größer als 4 MiB.")
                    try:
                        payload = json.loads(data)
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        ct = response.headers.get("Content-Type", "unbekannt").split(";", 1)[0]
                        raise ValueError(f"HTTP {response.status} mit Antworttyp {ct}; erwartet wurde JSON.") from exc
                    used_base = cand
                    break
            except HTTPError as exc:
                if exc.code in {401, 403}:
                    raise ValueError(
                        f"Spreadconnect lehnte den API-Schlüssel ab (HTTP {exc.code}). Bitte prüfe den Token in login.spreadconnect.app unter Integrationen → Spreadconnect API."
                    ) from exc
                detail = ""
                try:
                    detail = exc.read(300).decode("utf-8", errors="ignore").strip()
                except Exception:
                    pass
                last_err = ValueError(f"Spreadconnect antwortete mit HTTP {exc.code} auf {url}" + (f": {detail}" if detail else "."))
                if exc.code == 400:
                    continue
                break
            except URLError:
                last_err = ValueError(f"Spreadconnect ({cand}) ist vom Server aus nicht erreichbar.")
                break
            except (OSError, http.client.HTTPException) as exc:
                last_err = ValueError(f"Verbindungsfehler zu Spreadconnect ({cand}): {exc}")
                break
        if payload is not None:
            break

    if payload is None:
        raise last_err or ValueError("Spreadconnect konnte nicht erreicht werden.")
    if not isinstance(payload, (list, dict)):
        raise ValueError(f"Unerwartetes JSON-Format von Spreadconnect ({type(payload).__name__}).")
    try:
        articles = normalize_spreadconnect_articles(payload)
    except Exception as exc:
        raise ValueError(f"Spreadconnect-Antwort konnte nicht verarbeitet werden ({type(exc).__name__}: {exc}).") from exc
    if not articles:
        keys = ", ".join(list(payload.keys())[:8]) if isinstance(payload, dict) else "leere Liste"
        return [], f"Verbindung zu {used_base} erfolgreich, aber keine Artikel gefunden (Antwort-Schlüssel: {keys or 'leer'})."
    return articles, f"{len(articles)} Artikel von Spreadconnect ({used_base}) geladen."


def create_spreadconnect_order(api_key: str, *, base_url: str, order_number: str, customer_name: str,
                               customer_email: str, shipping_address: str, order_items: list[dict],
                               customer_phone: str = "") -> dict:
    """Übermittelt eine Bestellung mit Spreadconnect-Artikeln an die Spreadconnect (SPOD) Orders API."""
    base = (base_url or "https://rest.spod.com").strip().rstrip("/")
    if base not in ALLOWED_SPREADCONNECT_BASES:
        base = "https://rest.spod.com"
    lines = [ln.strip() for ln in (shipping_address or "").splitlines() if ln.strip()]
    full_name = lines[0] if lines else (customer_name or "Kunde")
    parts = full_name.split(" ", 1)
    first_name = (parts[0] or "Kunde").strip()
    last_name = (parts[1] if len(parts) > 1 and parts[1].strip() else first_name).strip()
    street = (lines[1] if len(lines) > 1 else "").strip() or "Unbekannt 1"
    zip_city = (lines[2] if len(lines) > 2 else "").strip()
    zc_parts = zip_city.split(" ", 1)
    zip_code = (zc_parts[0] if zc_parts and zc_parts[0] else "00000").strip()
    city = (zc_parts[1] if len(zc_parts) > 1 and zc_parts[1].strip() else (zip_city or "Berlin")).strip()
    country_raw = (lines[3] if len(lines) > 3 else "DE").strip().upper()
    country_map = {
        "DEUTSCHLAND": "DE", "GERMANY": "DE",
        "ÖSTERREICH": "AT", "OESTERREICH": "AT", "AUSTRIA": "AT",
        "SCHWEIZ": "CH", "SWITZERLAND": "CH",
        "FRANKREICH": "FR", "FRANCE": "FR",
        "NIEDERLANDE": "NL", "NETHERLANDS": "NL",
        "BELGIEN": "BE", "BELGIUM": "BE",
        "ITALIEN": "IT", "ITALY": "IT",
        "SPANIEN": "ES", "SPAIN": "ES",
        "USA": "US", "UNITED STATES": "US",
        "UK": "GB", "UNITED KINGDOM": "GB",
    }
    country = country_map.get(country_raw, country_raw[:2] if len(country_raw) >= 2 and country_raw[:2].isalpha() else "DE")
    phone = re.sub(r"[^0-9+()\- ]", "", (customer_phone or "").strip())[:32] or "+49000000000"

    formatted_items = []
    for idx, it in enumerate(order_items, start=1):
        try:
            unit_dec = Decimal(str(it.get("unit_price", "24.90")).replace(",", ".")).quantize(Decimal("0.01"))
            if unit_dec < 0:
                unit_dec = Decimal("0.00")
        except (InvalidOperation, ValueError):
            unit_dec = Decimal("24.90")
        formatted_items.append({
            "sku": str(it["sku"]).strip(),
            "quantity": max(1, int(it.get("quantity", 1))),
            "externalOrderItemReference": f"{order_number}-{idx}"[:64],
            "customerPrice": {
                "amount": float(unit_dec),
                "currency": "EUR",
            },
        })

    def _build_payload(order_state: str) -> dict:
        return {
            "externalOrderReference": str(order_number)[:64],
            "externalOrderName": str(order_number)[:64],
            "state": order_state,
            "email": (customer_email or "").strip(),
            "phone": phone,
            "orderItems": formatted_items,
            "shipping": {
                "address": {
                    "firstName": first_name[:60],
                    "lastName": last_name[:60],
                    "street": street[:120],
                    "city": city[:80],
                    "zipCode": zip_code[:20],
                    "country": country,
                },
            },
        }

    def _post(order_state: str) -> dict:
        req = OutboundRequest(
            f"{base}/orders",
            data=json.dumps(_build_payload(order_state)).encode("utf-8"),
            method="POST",
            headers={
                "X-SPOD-ACCESS-TOKEN": api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "SAL-Agency/1.0",
            },
        )
        with build_opener(_NoRedirect()).open(req, timeout=15) as response:
            return json.loads(response.read(1_048_576))

    try:
        return _post("CONFIRMED")
    except HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(4096).decode("utf-8", errors="ignore").strip()
        except Exception:
            pass
        # Falls CONFIRMED wegen fehlender Standard-Zahlungsart/Shipping-Auswahl abgelehnt wird, als NEW versuchen
        if exc.code == 400 and ("state" in detail.lower() or "confirm" in detail.lower() or "shipping" in detail.lower()):
            try:
                return _post("NEW")
            except HTTPError as exc2:
                try:
                    detail2 = exc2.read(4096).decode("utf-8", errors="ignore").strip()
                    if detail2:
                        detail = detail2
                except Exception:
                    pass
                raise ValueError(f"Spreadconnect lehnte die Bestellung ab (HTTP {exc2.code}): {detail[:1400]}") from exc2
            except (URLError, OSError, http.client.HTTPException, json.JSONDecodeError) as exc2:
                raise ValueError(f"Bestellübermittlung an Spreadconnect fehlgeschlagen: {exc2}") from exc2
        raise ValueError(f"Spreadconnect lehnte die Bestellung ab (HTTP {exc.code}): {detail[:1400]}") from exc
    except (URLError, OSError, http.client.HTTPException, json.JSONDecodeError) as exc:
        raise ValueError(f"Bestellübermittlung an Spreadconnect fehlgeschlagen: {exc}") from exc
