"""
Phase 2 Verification Suite: VSAI / Gemini API Authentication & Key Configuration.
Covers:
1. Valid Gemini API key (x-goog-api-key header, no URL key leak, encrypted storage, masking)
2. Invalid API key (400/403 -> invalid_key, never "Please login first")
3. Missing API key (missing_key)
4. Expired / revoked key (invalid_key)
5. Network failure (URLError / TimeoutError -> network_error)
6. Quota exhaustion (429 RESOURCE_EXHAUSTED -> quota_exhausted)
7. Unsupported model (404 / unavailable model -> unsupported_model)
8. VSAI OAuth authentication failure (401/403 with OAuth -> vsai_oauth_error) + generate_json OAuth header
9. Legacy plaintext key backward-compatibility + clear_api_key + error redaction
"""

import io
import json
import sqlite3
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

from vs_ai_engine import GeminiProvider


class _FakeHTTPResp:
    def __init__(self, payload: dict, status: int = 200):
        self._raw = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_err(code: int, message: str, status_str: str = "INVALID_ARGUMENT") -> urllib.error.HTTPError:
    body = json.dumps({"error": {"code": code, "message": message, "status": status_str}}).encode("utf-8")
    return urllib.error.HTTPError(
        url="https://generativelanguage.googleapis.com/v1beta/models",
        code=code,
        msg=message,
        hdrs={},
        fp=io.BytesIO(body),
    )


class TestVSAIGeminiAuth(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmpdir.name) / "test_vs_ai.db"
        with sqlite3.connect(self.db_path) as con:
            con.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
            con.commit()
        self.provider = GeminiProvider(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_valid_key_encrypts_at_rest_uses_header_and_masks(self):
        secret_key = "AIzaSyTestSecretKey_1234567890ABCDEF"
        self.provider.set_api_key(secret_key)

        with sqlite3.connect(self.db_path) as con:
            raw_stored = con.execute("SELECT value FROM settings WHERE key='gemini_api_key'").fetchone()[0]
        self.assertNotIn(secret_key, raw_stored)
        self.assertTrue(raw_stored.startswith(("enc:v1:", "enc:dpapi:")))
        self.assertEqual(self.provider.get_api_key(), secret_key)
        self.assertEqual(self.provider.mask_api_key(secret_key), "AIza...CDEF")

        captured_reqs = []

        def fake_urlopen(req, timeout=10):
            captured_reqs.append(req)
            return _FakeHTTPResp({
                "models": [
                    {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemini-flash-latest", "supportedGenerationMethods": ["generateContent"]},
                ]
            })

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = self.provider.validate_api_key()

        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "Ready")
        self.assertEqual(res["models_count"], 2)
        self.assertGreaterEqual(len(captured_reqs), 1)
        req = captured_reqs[0]
        self.assertNotIn("key=", req.full_url)
        hdrs = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(hdrs.get("x-goog-api-key"), secret_key)

    def test_missing_key_error(self):
        with patch.dict("os.environ", {"GEMINI_API_KEY": "", "VS_AI_KEY": ""}, clear=False):
            with patch.object(self.provider, "get_oauth_token", return_value=None):
                res = self.provider.validate_api_key()
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "missing_key")
        self.assertNotIn("login", res["error"].lower())

    def test_invalid_and_expired_revoked_keys(self):
        with patch("urllib.request.urlopen", side_effect=_http_err(400, "API key not valid. Please pass a valid API key.", "INVALID_ARGUMENT")):
            res_inv = self.provider.validate_api_key(api_key="AIzaSyInvalidKey1234567890")
        self.assertFalse(res_inv["ok"])
        self.assertEqual(res_inv["error_code"], "invalid_key")
        self.assertNotIn("login", res_inv["error"].lower())

        with patch("urllib.request.urlopen", side_effect=_http_err(403, "API key expired or has been revoked.", "PERMISSION_DENIED")):
            res_exp = self.provider.validate_api_key(api_key="AIzaSyRevokedKey1234567890")
        self.assertFalse(res_exp["ok"])
        self.assertEqual(res_exp["error_code"], "invalid_key")

    def test_quota_exhaustion_error(self):
        with patch("urllib.request.urlopen", side_effect=_http_err(429, "Resource has been exhausted (quota).", "RESOURCE_EXHAUSTED")):
            res = self.provider.validate_api_key(api_key="AIzaSyQuotaKey1234567890")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "quota_exhausted")

    def test_network_failure_and_error_redaction(self):
        leak_key = "AIzaSyLeakTestSecret9876543210XYZ"
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError(f"Connection failed for ?key={leak_key}")):
            res = self.provider.validate_api_key(api_key=leak_key)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "network_error")
        self.assertNotIn(leak_key, res["error"])

    def test_unsupported_model_error(self):
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResp({
            "models": [{"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]}]
        })):
            res = self.provider.validate_api_key(api_key="AIzaSyValid1234567890", model="gemini-nonexistent-99")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "unsupported_model")

        # Also test generate_json returning unsupported_model cleanly on 404 across models
        self.provider.set_api_key("AIzaSyValid1234567890")
        with patch("urllib.request.urlopen", side_effect=_http_err(404, "models/gemini-bad is not found", "NOT_FOUND")):
            g_res = self.provider.generate_json("hello")
        self.assertFalse(g_res["ok"])
        self.assertEqual(g_res["error_code"], "unsupported_model")

    def test_vsai_oauth_error_and_generate_json_bearer_header(self):
        with patch.object(self.provider, "get_api_key", return_value=None):
            with patch.object(self.provider, "get_oauth_token", return_value="oauth-tok-123"):
                with patch("urllib.request.urlopen", side_effect=_http_err(401, "Request had invalid authentication credentials.", "UNAUTHENTICATED")):
                    val_res = self.provider.validate_api_key()
                    self.assertFalse(val_res["ok"])
                    self.assertEqual(val_res["error_code"], "vsai_oauth_error")

                captured = []
                def fake_ok(req, timeout=35):
                    captured.append(req)
                    return _FakeHTTPResp({"candidates": [{"content": {"parts": [{"text": "{\"ok\": true}"}]}}]})

                with patch("urllib.request.urlopen", side_effect=fake_ok):
                    g_res = self.provider.generate_json("Extract JSON")
                self.assertTrue(g_res["ok"])
                hdrs = {k.lower(): v for k, v in captured[0].header_items()}
                self.assertEqual(hdrs.get("authorization"), "Bearer oauth-tok-123")

    def test_legacy_plaintext_key_and_clear(self):
        legacy = "AIzaSyLegacyPlaintextKey00001111"
        with sqlite3.connect(self.db_path) as con:
            con.execute("INSERT INTO settings(key, value) VALUES('gemini_api_key', ?)", (legacy,))
            con.commit()
        self.assertEqual(self.provider.get_api_key(), legacy)
        self.provider.clear_api_key()
        self.assertIsNone(self.provider.get_api_key())


if __name__ == "__main__":
    unittest.main()
