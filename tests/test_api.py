"""API-level tests: input validation, abuse/cost guards, sharing and audio.

AWS clients are replaced with small fakes, so these run offline with no keys.
"""
import base64
import io
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.environ.pop("OCR_DISABLED", None)

import app  # noqa: E402


class FakeError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeTable:
    def __init__(self):
        self.rows = {}

    def put_item(self, Item, ConditionExpression=None):
        if ConditionExpression and Item["id"] in self.rows:
            raise FakeError("ConditionalCheckFailedException")
        self.rows[Item["id"]] = json.loads(json.dumps(Item))

    def get_item(self, Key):
        row = self.rows.get(Key["id"])
        return {"Item": row} if row else {}

    def update_item(self, Key, ExpressionAttributeValues, **_):
        row = self.rows.setdefault(Key["id"], {"id": Key["id"]})
        if row.get("n", 0) >= ExpressionAttributeValues[":lim"]:
            raise FakeError("ConditionalCheckFailedException")
        row["n"] = row.get("n", 0) + 1


class FakePolly:
    def __init__(self):
        self.calls = []

    def synthesize_speech(self, **kw):
        self.calls.append(kw)
        return {"AudioStream": io.BytesIO(b"ID3fake")}


class FakeTextract:
    def __init__(self):
        self.calls = 0

    def detect_document_text(self, Document):
        self.calls += 1
        return {"Blocks": [{"BlockType": "LINE", "Text": "Tab. Glycomet 500 mg 1-0-1 x 30 days"}]}


def call(method, path, body=None, query=None, raw=None):
    event = {"rawPath": path, "requestContext": {"http": {"method": method}},
             "body": raw if raw is not None else (json.dumps(body) if body is not None else ""),
             "queryStringParameters": query}
    resp = app.lambda_handler(event, None)
    return resp["statusCode"], json.loads(resp["body"]), resp["headers"]


JPEG = base64.b64encode(b"\xff\xd8\xff\xe0" + b"0" * 100).decode()


class Base(unittest.TestCase):
    def setUp(self):
        self.table, self.polly, self.textract = FakeTable(), FakePolly(), FakeTextract()
        app.SHARE_TABLE = "test-table"
        app._table, app._polly, app._textract = self.table, self.polly, self.textract
        app._AUDIO_CACHE.clear()

    def tearDown(self):
        app.SHARE_TABLE = None
        app._table = app._polly = app._textract = None


class NoServerErrors(Base):
    """Malformed input must never cause a 500."""
    CASES = [
        ("POST", "/api/match", {"items": ["x"]}),
        ("POST", "/api/match", {"items": "glycomet"}),
        ("POST", "/api/match", {"items": {"a": 1}}),
        ("POST", "/api/match", {"items": [{"query": "glycomet", "units": "abc"}]}),
        ("POST", "/api/match", {"items": [{"query": ["a"]}]}),
        ("POST", "/api/match", {"text": ["a"]}),
        ("POST", "/api/extract", {"image_base64": 123}),
        ("POST", "/api/extract", {"image_base64": "not base64!!"}),
        ("POST", "/api/speak", {"lang": ["hi"]}),
        ("POST", "/api/speak", {"lang": "hi", "salts": [1, 2]}),
        ("POST", "/api/share", {"items": ["x"]}),
        ("POST", "/api/share", {"items": [{"query": 5}]}),
        ("GET", "/api/share/" + "a" * 3000, None),
        ("GET", "/api/share/quota%23textract", None),
    ]

    def test_cases(self):
        for method, path, body in self.CASES:
            with self.subTest(path=path, body=body):
                status, _, _ = call(method, path, body)
                self.assertLess(status, 500)

    def test_bad_coordinates(self):
        for q in ({"lat": "nan", "lon": "1"}, {"lat": "91", "lon": "1e400"}, {"lat": "x", "lon": "1"}):
            self.assertEqual(call("GET", "/api/kendras", query=q)[0], 400)

    def test_units_clamped(self):
        _, data, _ = call("POST", "/api/match", {"items": [{"query": "glycomet 500", "units": 1e308}]})
        self.assertEqual(data["items"][0]["units"], app.MAX_UNITS)

    def test_security_headers(self):
        _, _, headers = call("GET", "/api/health")
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["cache-control"], "no-store")


class Extract(Base):
    def test_reads_photo(self):
        status, data, _ = call("POST", "/api/extract", {"image_base64": "data:image/jpeg;base64," + JPEG})
        self.assertEqual(status, 200)
        self.assertEqual(data["items"][0]["brand"]["brand"], "Glycomet 500")

    def test_non_image_never_reaches_textract(self):
        b64 = base64.b64encode(b"<script>alert(1)</script>").decode()
        self.assertEqual(call("POST", "/api/extract", {"image_base64": b64})[0], 400)
        self.assertEqual(self.textract.calls, 0)

    def test_unsubscribed_textract_is_not_retried_per_photo(self):
        def denied(Document):
            self.textract.calls += 1
            raise FakeError("SubscriptionRequiredException")
        self.textract.detect_document_text = denied
        try:
            codes = [call("POST", "/api/extract", {"image_base64": JPEG})[0] for _ in range(3)]
        finally:
            app._textract_off_until = 0
        self.assertEqual(codes, [502, 503, 503])  # both make the browser use on-device OCR
        self.assertEqual(self.textract.calls, 1)

    def test_daily_limit_falls_back(self):
        app.DAILY_TEXTRACT_LIMIT, old = 2, app.DAILY_TEXTRACT_LIMIT
        try:
            codes = [call("POST", "/api/extract", {"image_base64": JPEG})[0] for _ in range(3)]
        finally:
            app.DAILY_TEXTRACT_LIMIT = old
        # 5xx makes the browser read the photo on the device instead.
        self.assertEqual(codes, [200, 200, 503])
        self.assertEqual(self.textract.calls, 2)


class Speak(Base):
    def test_free_text_is_not_read(self):
        status, _, _ = call("POST", "/api/speak", {"lang": "en", "text": "Anything an attacker wants"})
        self.assertEqual(status, 400)
        self.assertEqual(self.polly.calls, [])

    def test_brand_text_from_reference(self):
        status, data, _ = call("POST", "/api/speak", {"lang": "hi", "brand": "Glycomet 500", "schedule": [1, 0, 1]})
        self.assertEqual(status, 200)
        text = self.polly.calls[0]["Text"]
        self.assertTrue(text.startswith("Glycomet 500. सुबह 1, रात 1."))
        self.assertIn(app.INFO.get("metformin")["uses"]["hi"], text)

    def test_generic_named(self):
        status, _, _ = call("POST", "/api/speak", {"lang": "en", "salts": ["metformin"]})
        self.assertEqual(status, 200)
        self.assertTrue(self.polly.calls[0]["Text"].startswith("Metformin."))

    def test_unknown_brand_or_salt(self):
        self.assertEqual(call("POST", "/api/speak", {"lang": "en", "brand": "Not A Brand"})[0], 400)
        self.assertEqual(call("POST", "/api/speak", {"lang": "en", "salts": ["unobtainium"]})[0], 400)

    def test_cached_audio_costs_nothing(self):
        for _ in range(5):
            self.assertEqual(call("POST", "/api/speak", {"lang": "en", "brand": "Telma 40"})[0], 200)
        self.assertEqual(len(self.polly.calls), 1)

    def test_daily_limit(self):
        app.DAILY_POLLY_LIMIT, old = 1, app.DAILY_POLLY_LIMIT
        try:
            self.assertEqual(call("POST", "/api/speak", {"lang": "en", "brand": "Telma 40"})[0], 200)
            self.assertEqual(call("POST", "/api/speak", {"lang": "en", "brand": "Pan 40"})[0], 503)
            # Already-made audio still plays after the cap.
            self.assertEqual(call("POST", "/api/speak", {"lang": "en", "brand": "Telma 40"})[0], 200)
        finally:
            app.DAILY_POLLY_LIMIT = old


class Share(Base):
    def test_round_trip_keeps_only_names_and_counts(self):
        _, analysis, _ = call("POST", "/api/match", {"text": "Tab Telma 40 1-0-0 x 30 days"})
        analysis["items"][0]["monthly_saving"] = 999999  # tampered client data
        status, data, _ = call("POST", "/api/share", {"items": analysis["items"], "summary": {"x": "y" * 10**5}})
        self.assertEqual(status, 200)
        stored = self.table.rows[data["id"]]
        self.assertEqual(stored["items"], [{"query": "Telma 40", "units": 30}])
        self.assertNotIn("summary", stored)
        status, got, _ = call("GET", "/api/share/" + data["id"])
        self.assertEqual((status, got), (200, {"items": [{"query": "Telma 40", "units": 30}]}))

    def test_expired_list_hidden_before_ttl_sweep(self):
        self.table.rows["abcdefgh1234"] = {"id": "abcdefgh1234", "items": [], "expires": 1}
        self.assertEqual(call("GET", "/api/share/abcdefgh1234")[0], 404)

    def test_quota_rows_not_readable(self):
        call("POST", "/api/extract", {"image_base64": JPEG})
        self.assertTrue(any(k.startswith("quota#") for k in self.table.rows))
        for key in self.table.rows:
            self.assertEqual(call("GET", "/api/share/" + key)[0], 404)


if __name__ == "__main__":
    unittest.main()
