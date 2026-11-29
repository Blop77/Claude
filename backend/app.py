"""AWS Lambda entry point for MedLens (API Gateway HTTP API, payload v2).

Routes
    POST /api/extract   {"image_base64": "..."}         -> OCR (Textract) + match
    POST /api/match     {"text": "..."} or {"items": []} -> match only
    POST /api/speak     {"text": "...", "lang": "hi"|"en"}  -> Polly MP3 (base64)
    GET  /api/kendras?pincode=411038                     -> nearest Kendras
    POST /api/share     {analysis}                       -> saves list, returns id
    GET  /api/share/{id}                                 -> saved list

The same handler runs locally through scripts/dev_server.py.
"""
from __future__ import annotations

import base64
import datetime as _dt
import json
import math
import os
import re
import secrets
import time
from collections import OrderedDict
from decimal import Decimal
from pathlib import Path

from explain import MedicineInfo
from matcher import Catalog, parse_lines

_DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent / "data"))
if not _DATA_DIR.exists():  # local dev: data/ lives at repo root
    _DATA_DIR = Path(__file__).resolve().parent.parent / "data"

INFO = MedicineInfo(json.loads((_DATA_DIR / "medicine_info.json").read_text()))
CATALOG = Catalog(json.loads((_DATA_DIR / "catalog.json").read_text()), INFO)
KENDRAS = json.loads((_DATA_DIR / "kendras.json").read_text())

SHARE_TABLE = os.environ.get("SHARE_TABLE")  # DynamoDB table; unset locally
# Textract and Polly are called in this region (Mumbai has both, incl. the
# neural Hindi voice), independent of the region the stack is deployed in.
AI_REGION = os.environ.get("AI_REGION", "ap-south-1")
SHARE_TTL_DAYS = 30
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # Textract sync limit for image bytes

_textract = None
_textract_off_until = 0.0  # set when the account can't use Textract, to skip doomed calls
_table = None
_polly = None

# Amazon Polly voices, tried in order (neural first, standard as fallback).
# Polly has no Marathi voice, so Marathi is text-only.
POLLY_VOICES = {
    "hi": [("Kajal", "hi-IN", "neural"), ("Aditi", "hi-IN", "standard")],
    "en": [("Kajal", "en-IN", "neural"), ("Aditi", "en-IN", "standard")],
}
MAX_SPEAK_CHARS = 1500
MAX_ITEMS = 40
MAX_UNITS = 999
SHARE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,16}$")
# Daily caps on the paid AI calls, so a script hammering the public URL can't
# burn through the account's Free Tier. Over the cap, /extract returns 503 and
# the app reads the photo on the phone instead; /speak says audio is busy.
DAILY_TEXTRACT_LIMIT = int(os.environ.get("DAILY_TEXTRACT_LIMIT", "300"))
DAILY_POLLY_LIMIT = int(os.environ.get("DAILY_POLLY_LIMIT", "500"))
# Image types Textract DetectDocumentText accepts, by their first bytes.
_IMAGE_MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"II*\x00", b"MM\x00*", b"%PDF")

# Labels for the spoken explanation (same words as frontend/i18n.js).
SPEECH_LABELS = {
    "en": {"uses": "What it's for", "how": "How to take it", "side_effects": "Common side effects",
           "warning": "Important", "slots": ("Morning", "Afternoon", "Night")},
    "hi": {"uses": "किसलिए है", "how": "कैसे लें", "side_effects": "आम दुष्प्रभाव",
           "warning": "ज़रूरी बात", "slots": ("सुबह", "दोपहर", "रात")},
}
_AUDIO_CACHE: "OrderedDict[tuple, dict]" = OrderedDict()  # (lang, text) -> response, per warm Lambda
_AUDIO_CACHE_MAX = 200


def _get_textract():
    global _textract
    if _textract is None:
        import boto3  # available in the Lambda runtime
        _textract = boto3.client("textract", region_name=AI_REGION)
    return _textract


def _get_polly():
    global _polly
    if _polly is None:
        import boto3
        _polly = boto3.client("polly", region_name=AI_REGION)
    return _polly


def _get_table():
    global _table
    if _table is None:
        import boto3
        _table = boto3.resource("dynamodb").Table(SHARE_TABLE)
    return _table


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------

def extract(body: dict) -> tuple[int, dict]:
    b64 = body.get("image_base64") or ""
    if not isinstance(b64, str):
        return 400, {"error": "Image could not be read. Please upload a JPG or PNG."}
    if "," in b64[:100]:  # strip data-URL prefix
        b64 = b64.split(",", 1)[1]
    try:
        image = base64.b64decode(b64, validate=True)
    except Exception:
        return 400, {"error": "Image could not be read. Please upload a JPG or PNG."}
    if not image:
        return 400, {"error": "No image received."}
    if len(image) > MAX_IMAGE_BYTES:
        return 413, {"error": "Image is larger than 5 MB. Please use a smaller photo."}
    if not image.startswith(_IMAGE_MAGIC):  # don't pay Textract for non-images
        return 400, {"error": "That file is not a JPG or PNG photo."}
    if os.environ.get("OCR_DISABLED") == "1":
        return 503, {"error": "Photo reading is not available in local mode. Type the medicines instead."}
    global _textract_off_until
    if time.time() < _textract_off_until:
        return 503, {"error": "Reading it on your phone instead.", "code": "TextractUnavailable"}
    if not _quota_ok("textract", DAILY_TEXTRACT_LIMIT):
        return 503, {"error": "Photo reading is busy today. Reading it on your phone instead.", "code": "DailyLimit"}
    try:
        resp = _get_textract().detect_document_text(Document={"Bytes": image})
    except Exception as exc:  # surface a readable message, log the detail
        print(f"textract error: {exc!r}")
        if _aws_code(exc) in ("SubscriptionRequiredException", "AccessDeniedException"):
            _textract_off_until = time.time() + 600  # account-level: retry in 10 min, not per photo
        return 502, {"error": "Could not read the prescription photo. Try a clearer photo or type the medicines.",
                     "code": _aws_code(exc)}
    lines = [b["Text"] for b in resp.get("Blocks", []) if b.get("BlockType") == "LINE"]
    text = "\n".join(lines)
    result = CATALOG.analyse(parse_lines(text))
    result["ocr_text"] = text
    # Only lines that matched a brand are worth showing; keep the rest for review.
    return 200, result


def match(body: dict) -> tuple[int, dict]:
    if body.get("items"):
        if not isinstance(body["items"], list):
            return 400, {"error": "items must be a list."}
        items = []
        for i in body["items"][:MAX_ITEMS]:
            if not isinstance(i, dict) or not isinstance(i.get("query"), str) or not i["query"].strip():
                continue
            units = _int_or_none(i.get("units"))
            items.append({"raw": str(i.get("raw") or i["query"])[:200], "query": i["query"][:120],
                          "units": _clamp(30 if units is None else units, 0, MAX_UNITS),
                          "schedule": _schedule(i.get("schedule")), "days": _clamp(_int_or_none(i.get("days")), 1, 365)})
    else:
        text = body.get("text")
        text = text[:5000] if isinstance(text, str) else ""
        items = parse_lines(text)[:MAX_ITEMS]
    if not items:
        return 400, {"error": "No medicines found. Write one medicine per line."}
    return 200, CATALOG.analyse(items)


def speech_text(lang: str, brand_name, salt_names, schedule) -> str | None:
    """Build the text Polly reads, from the catalogue and the reference file only.

    The API never reads arbitrary text aloud: a free text-to-speech endpoint on a
    public URL would be a Polly bill waiting to happen, and it keeps spoken medical
    text identical to what is on screen."""
    labels = SPEECH_LABELS[lang]
    brand = CATALOG.brand_by_name(brand_name) if isinstance(brand_name, str) else None
    if brand:
        salts, title = [s["name"] for s in brand["salts"]], brand["brand"]
    elif isinstance(salt_names, list) and salt_names and all(isinstance(n, str) for n in salt_names[:4]):
        salts = salt_names[:4]
        infos = [INFO.get(n) for n in salts]
        if not all(infos):
            return None
        title = " + ".join(i["name"].get(lang) or i["name"]["en"] for i in infos)
    else:
        return None
    parts = [title + "."]
    sched = _schedule(schedule)
    if sched:
        parts.append(", ".join(f"{labels['slots'][i]} {n}" for i, n in enumerate(sched) if n) + ".")
    for name in salts:
        info = INFO.get(name)
        if not info:
            continue
        pick = lambda k: info[k].get(lang) or info[k]["en"]  # noqa: E731
        parts += [f"{labels['uses']}: {pick('uses')}", f"{labels['how']}: {pick('how')}",
                  f"{labels['side_effects']}: {', '.join(pick('side_effects'))}.", f"{labels['warning']}: {pick('warning')}"]
    return " ".join(parts)[:MAX_SPEAK_CHARS]


def speak(body: dict) -> tuple[int, dict]:
    lang = body.get("lang")
    if not isinstance(lang, str) or lang not in POLLY_VOICES:
        return 400, {"error": "Audio is available in English and Hindi only."}
    text = speech_text(lang, body.get("brand"), body.get("salts"), body.get("schedule"))
    if not text:
        return 400, {"error": "Nothing to read aloud for this medicine."}
    cached = _AUDIO_CACHE.get((lang, text))
    if cached:
        _AUDIO_CACHE.move_to_end((lang, text))
        return 200, cached
    if os.environ.get("OCR_DISABLED") == "1":  # local mode: no AWS calls
        return 503, {"error": "Audio needs the AWS deployment."}
    if not _quota_ok("polly", DAILY_POLLY_LIMIT):
        return 503, {"error": "Audio is busy today. Please read the card instead.", "code": "DailyLimit"}
    last_code = None
    for voice, code, engine in POLLY_VOICES[lang]:
        try:
            resp = _get_polly().synthesize_speech(Text=text, VoiceId=voice, LanguageCode=code,
                                                  Engine=engine, OutputFormat="mp3")
            out = {"audio_base64": base64.b64encode(resp["AudioStream"].read()).decode(), "voice": voice}
            _AUDIO_CACHE[(lang, text)] = out
            if len(_AUDIO_CACHE) > _AUDIO_CACHE_MAX:
                _AUDIO_CACHE.popitem(last=False)
            return 200, out
        except Exception as exc:
            last_code = _aws_code(exc)
            print(f"polly error ({voice}/{engine}): {exc!r}")
    return 502, {"error": "Could not create audio right now.", "code": last_code}


def kendras(params: dict) -> tuple[int, dict]:
    pincode = (params.get("pincode") or "").strip()
    lat, lon = params.get("lat"), params.get("lon")
    rows = KENDRAS["kendras"]
    if lat and lon:
        try:
            la, lo = float(lat), float(lon)
        except ValueError:
            return 400, {"error": "Invalid location."}
        if not (math.isfinite(la) and math.isfinite(lo) and -90 <= la <= 90 and -180 <= lo <= 180):
            return 400, {"error": "Invalid location."}
        ranked = sorted(rows, key=lambda k: _km(la, lo, k["lat"], k["lon"]))
        out = [dict(k, distance_km=round(_km(la, lo, k["lat"], k["lon"]), 1)) for k in ranked[:3]]
    elif re.fullmatch(r"[1-9][0-9]{5}", pincode):
        # Same pincode first, then same 3-digit postal district prefix.
        same = [k for k in rows if k["pincode"] == pincode]
        near = [k for k in rows if k["pincode"][:3] == pincode[:3] and k not in same]
        out = (same + near)[:3]
    else:
        return 400, {"error": "Enter a 6-digit pincode or allow location access."}
    return 200, {"kendras": out, "is_sample_data": bool(KENDRAS["meta"].get("is_sample")),
                 "data_notice": KENDRAS["meta"].get("notice")}


def share_create(body: dict) -> tuple[int, dict]:
    if not SHARE_TABLE:
        return 503, {"error": "Sharing needs the AWS deployment (DynamoDB)."}
    items = body.get("items")
    if not isinstance(items, list) or not items:
        return 400, {"error": "Nothing to share."}
    # Store only what's needed to rebuild the list: no photo, no OCR text, no
    # prices or savings (the viewer re-matches against the catalogue, so a
    # shared link can't carry made-up numbers).
    slim = []
    for i in items[:MAX_ITEMS]:
        if not isinstance(i, dict):
            continue
        brand = i.get("brand") if isinstance(i.get("brand"), dict) else {}
        query = brand.get("brand") if isinstance(brand.get("brand"), str) else i.get("query")
        if not isinstance(query, str) or not query.strip():
            continue
        units = _int_or_none(i.get("units"))
        slim.append({"query": query[:120], "units": _clamp(0 if units is None else units, 0, MAX_UNITS)})
    if not slim:
        return 400, {"error": "Nothing to share."}
    share_id = secrets.token_urlsafe(9)
    record = {"id": share_id, "items": slim,
              "created": int(time.time()), "expires": int(time.time()) + SHARE_TTL_DAYS * 86400}
    _get_table().put_item(Item=record, ConditionExpression="attribute_not_exists(id)")
    return 200, {"id": share_id}


def share_get(share_id: str) -> tuple[int, dict]:
    if not SHARE_ID_RE.match(share_id):
        return 404, {"error": "This list has expired or does not exist."}
    if not SHARE_TABLE:
        return 503, {"error": "Sharing needs the AWS deployment (DynamoDB)."}
    item = _get_table().get_item(Key={"id": share_id}).get("Item")
    # TTL deletes lazily (up to a few days late), so check expiry ourselves.
    if not item or int(item.get("expires", 0)) < time.time():
        return 404, {"error": "This list has expired or does not exist."}
    return 200, {"items": json.loads(json.dumps(item.get("items", []), default=_decimal))}


# --------------------------------------------------------------------------
# Routing
# --------------------------------------------------------------------------

def route(method: str, path: str, body: dict, params: dict) -> tuple[int, dict]:
    path = path.rstrip("/")
    if method == "POST" and path == "/api/extract":
        return extract(body)
    if method == "POST" and path == "/api/match":
        return match(body)
    if method == "POST" and path == "/api/speak":
        return speak(body)
    if method == "GET" and path == "/api/kendras":
        return kendras(params)
    if method == "POST" and path == "/api/share":
        return share_create(body)
    if method == "GET" and path.startswith("/api/share/"):
        return share_get(path.rsplit("/", 1)[1])
    if method == "GET" and path == "/api/health":
        return 200, {"ok": True, "sample_data": CATALOG.meta.get("is_sample", False),
                     "medicines_explained": len(INFO.salts), "info_reviewed": bool(INFO.meta.get("reviewed")),
                     "brands": len(CATALOG.brands), "generics": len(CATALOG.generics)}
    return 404, {"error": "Not found"}


def lambda_handler(event, _context):
    http = event.get("requestContext", {}).get("http", {})
    method = http.get("method", "GET")
    path = event.get("rawPath", "/")
    raw = event.get("body") or ""
    if event.get("isBase64Encoded") and raw:
        raw = base64.b64decode(raw).decode("utf-8", "replace")
    try:
        body = json.loads(raw) if raw else {}
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        return _resp(400, {"error": "Request body must be a JSON object."})
    try:
        status, payload = route(method, path, body, event.get("queryStringParameters") or {})
    except Exception as exc:
        print(f"unhandled error: {exc!r}")
        status, payload = 500, {"error": "Something went wrong. Please try again."}
    return _resp(status, payload)


def _resp(status: int, payload: dict) -> dict:
    return {"statusCode": status,
            "headers": {"content-type": "application/json", "cache-control": "no-store",
                        "x-content-type-options": "nosniff"},
            "body": json.dumps(payload)}


def _km(la1, lo1, la2, lo2) -> float:
    p1, p2 = math.radians(la1), math.radians(la2)
    dp, dl = p2 - p1, math.radians(lo2 - lo1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def _aws_code(exc) -> str:
    """AWS error code only (e.g. 'AccessDeniedException') - no account details."""
    try:
        return exc.response["Error"]["Code"]
    except Exception:
        return type(exc).__name__


def _schedule(v):
    if isinstance(v, list) and len(v) == 3 and all(isinstance(x, int) and 0 <= x <= 2 for x in v):
        return v
    return None


def _int_or_none(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if math.isfinite(f) else None


def _clamp(v, lo, hi):
    return None if v is None else max(lo, min(hi, v))


def _quota_ok(kind: str, limit: int) -> bool:
    """Atomic per-day counter in the share table. True while under `limit`.
    Fails open (returns True) if DynamoDB itself errors, so a DynamoDB hiccup
    never breaks the demo; the API Gateway throttle still applies."""
    if not SHARE_TABLE:
        return True
    if limit <= 0:
        return False
    day = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
    try:
        _get_table().update_item(
            Key={"id": f"quota#{kind}#{day}"},
            UpdateExpression="ADD n :one SET expires = :exp",
            ConditionExpression="attribute_not_exists(n) OR n < :lim",
            ExpressionAttributeValues={":one": 1, ":lim": limit, ":exp": int(time.time()) + 3 * 86400})
        return True
    except Exception as exc:
        if _aws_code(exc) == "ConditionalCheckFailedException":
            print(f"daily {kind} limit reached ({limit})")
            return False
        print(f"quota check error: {exc!r}")
        return True


def _decimal(o):
    if isinstance(o, Decimal):
        return int(o) if o == o.to_integral_value() else float(o)
    raise TypeError
