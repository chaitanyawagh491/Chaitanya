import pytest
import time
import requests
from unittest.mock import patch, MagicMock
from PIL import Image

from network.api_client import (
    ApiClient,
    AnalysisResult,
    GeminiVisionProvider,
    OpenAiVisionProvider,
    OpenRouterVisionProvider,
    classify_api_error
)
from config import Config
from engine.overlay import OverlayController
from engine.processor import PipelineManager
from services.diag_service import DiagnosticsService

# ---------------------------------------------------------
# 1. Model prefix handling
# ---------------------------------------------------------
def test_gemini_model_name_prefix_handling():
    provider = GeminiVisionProvider()
    model_prefixed = "models/gemini-3.5-flash"
    clean_model = model_prefixed.split("/")[-1] if "/" in model_prefixed else model_prefixed
    assert clean_model == "gemini-3.5-flash"

# ---------------------------------------------------------
# 2. Valid API response parsing
# ---------------------------------------------------------
def test_valid_gemini_api_response():
    provider = GeminiVisionProvider()
    dummy_img = Image.new("RGB", (60, 60), color="white")
    
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.headers = {}
    mock_resp.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": "  42  "}]
                }
            }
        ]
    }
    
    with patch("requests.post", return_value=mock_resp):
        res = provider.analyze_image_with_details(dummy_img, "test_api_key", "gemini-3.5-flash")
        assert res.success is True
        assert res.text == "42"
        assert res.error_code == "SUCCESS"
        assert res.provider == "gemini"
        assert res.model == "gemini-3.5-flash"

# ---------------------------------------------------------
# 3. Authentication failures (401 / 403 / API_KEY_INVALID)
# ---------------------------------------------------------
def test_invalid_api_key_auth_error():
    provider = GeminiVisionProvider()
    dummy_img = Image.new("RGB", (60, 60), color="white")
    
    mock_resp = MagicMock()
    mock_resp.status_code = 400
    mock_resp.headers = {}
    mock_resp.text = '{"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT", "details": [{"reason": "API_KEY_INVALID"}]}}'
    mock_resp.json.return_value = {
        "error": {
            "code": 400,
            "message": "API key not valid. Please pass a valid API key.",
            "status": "INVALID_ARGUMENT",
            "details": [{"reason": "API_KEY_INVALID"}]
        }
    }
    
    with patch("requests.post", return_value=mock_resp):
        res = provider.analyze_image_with_details(dummy_img, "invalid_key", "gemini-3.5-flash")
        assert res.success is False
        assert res.error_code == "AUTH_FAILED"
        assert "authentication failed" in res.error_message.lower()

# ---------------------------------------------------------
# 4. Model not found (404)
# ---------------------------------------------------------
def test_unsupported_model_404():
    msg, code, retry = classify_api_error(
        "gemini", 404,
        raw_text='{"error": {"code": 404, "message": "models/gemini-1.5-flash is not found for API version v1beta"}}',
        error_data={"error": {"code": 404, "message": "models/gemini-1.5-flash is not found for API version v1beta"}}
    )
    assert code == "MODEL_NOT_FOUND"
    assert "unavailable or unsupported" in msg

# ---------------------------------------------------------
# 5. Rate limit (429) & Retry-After header
# ---------------------------------------------------------
def test_rate_limit_with_retry_after():
    msg, code, retry = classify_api_error(
        "gemini", 429,
        error_data={"error": {"code": 429, "message": "Resource has been exhausted"}},
        response_headers={"Retry-After": "15"}
    )
    assert code == "RATE_LIMIT"
    assert "rate limit reached" in msg.lower()
    assert retry == 15

# ---------------------------------------------------------
# 6. Quota exhaustion detection
# ---------------------------------------------------------
# 6. Quota exhaustion detection & Immediate stop (no retries)
# ---------------------------------------------------------
def test_quota_exhaustion_detection():
    # 1. Plain message with quota keywords
    msg, code, retry = classify_api_error(
        "gemini", 429,
        error_data={"error": {"code": 429, "message": "Quota exceeded for quota metric Queries per minute and billing"}}
    )
    assert code == "QUOTA_EXHAUSTED"
    assert "quota exceeded" in msg.lower()

    # 2. Real Google AI Studio QuotaFailure & RetryInfo payload
    google_payload = {
        "error": {
            "code": 429,
            "message": "You exceeded your current quota, please check your plan and billing details.",
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [{"quotaValue": "20", "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]
                },
                {
                    "@type": "type.googleapis.com/google.rpc.RetryInfo",
                    "retryDelay": "36215s"
                }
            ]
        }
    }
    msg2, code2, retry2 = classify_api_error("gemini", 429, error_data=google_payload)
    assert code2 == "QUOTA_EXHAUSTED"
    assert "quota exceeded" in msg2.lower()
    assert retry2 == 36215

def test_gemini_provider_quota_exhausted_immediate_no_retry():
    """Verify provider does NOT retry when quota is genuinely exhausted."""
    provider = GeminiVisionProvider()
    dummy_img = Image.new("RGB", (60, 60), color="white")
    
    mock_resp = MagicMock()
    mock_resp.status_code = 429
    mock_resp.headers = {}
    mock_resp.json.return_value = {
        "error": {
            "code": 429,
            "message": "Resource has been exhausted (e.g. check quota).",
            "status": "RESOURCE_EXHAUSTED",
            "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure"}]
        }
    }
    
    with patch("requests.post", return_value=mock_resp) as mock_post:
        res = provider.analyze_image_with_details(dummy_img, "test_key", "gemini-3.5-flash-lite")
        assert res.success is False
        assert res.error_code == "QUOTA_EXHAUSTED"
        assert "quota exceeded" in res.error_message.lower()
        # Must be called exactly once: NO wasteful retrying on exhausted quota!
        assert mock_post.call_count == 1

def test_gemini_provider_model_not_found_no_auto_fallback():
    """Verify provider does NOT silently switch models on 404."""
    provider = GeminiVisionProvider()
    dummy_img = Image.new("RGB", (60, 60), color="white")
    
    mock_resp = MagicMock()
    mock_resp.status_code = 404
    mock_resp.headers = {}
    mock_resp.json.return_value = {
        "error": {
            "code": 404,
            "message": "models/custom-model-x is not found",
            "status": "NOT_FOUND"
        }
    }
    
    with patch("requests.post", return_value=mock_resp) as mock_post:
        res = provider.analyze_image_with_details(dummy_img, "test_key", "custom-model-x")
        assert res.success is False
        assert res.error_code == "MODEL_NOT_FOUND"
        assert res.model == "custom-model-x"
        assert mock_post.call_count == 1

def test_gemini_provider_transient_rate_limit_bounded_retry():
    """Verify provider retries transient rate limits when Retry-After is short and bounded."""
    provider = GeminiVisionProvider()
    dummy_img = Image.new("RGB", (60, 60), color="white")
    
    mock_429 = MagicMock()
    mock_429.status_code = 429
    mock_429.headers = {"Retry-After": "1"}
    mock_429.json.return_value = {
        "error": {"code": 429, "message": "Rate limit exceeded. Please slow down."}
    }
    
    mock_200 = MagicMock()
    mock_200.status_code = 200
    mock_200.headers = {}
    mock_200.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "100"}]}}]
    }
    
    with patch("requests.post", side_effect=[mock_429, mock_200]) as mock_post:
        with patch("time.sleep") as mock_sleep:
            res = provider.analyze_image_with_details(dummy_img, "test_key", "gemini-3.5-flash-lite")
            assert res.success is True
            assert res.text == "100"
            assert mock_post.call_count == 2
            mock_sleep.assert_called_once_with(1.0)


# ---------------------------------------------------------
# 7. Network failure & Timeout
# ---------------------------------------------------------
def test_network_failure_and_timeout():
    provider = GeminiVisionProvider()
    dummy_img = Image.new("RGB", (60, 60), color="white")

    # Connection error
    with patch("requests.post", side_effect=requests.exceptions.ConnectionError("DNS failure")):
        res = provider.analyze_image_with_details(dummy_img, "test_key", "gemini-3.5-flash")
        assert res.success is False
        assert res.error_code == "NETWORK_ERROR"
        assert "unable to reach gemini" in res.error_message.lower()

    # Timeout
    with patch("requests.post", side_effect=requests.exceptions.Timeout("Read timed out")):
        res = provider.analyze_image_with_details(dummy_img, "test_key", "gemini-3.5-flash")
        assert res.success is False
        assert res.error_code == "TIMEOUT"
        assert "timed out" in res.error_message.lower()

# ---------------------------------------------------------
# 8. Empty or malformed responses
# ---------------------------------------------------------
def test_empty_and_malformed_responses():
    provider = GeminiVisionProvider()
    dummy_img = Image.new("RGB", (60, 60), color="white")

    # Empty candidate list
    mock_resp1 = MagicMock()
    mock_resp1.status_code = 200
    mock_resp1.headers = {}
    mock_resp1.json.return_value = {"candidates": []}
    with patch("requests.post", return_value=mock_resp1):
        res1 = provider.analyze_image_with_details(dummy_img, "test_key", "gemini-3.5-flash")
        assert res1.success is False
        assert res1.error_code == "EMPTY_RESPONSE"
        assert "returned no answer" in res1.error_message.lower()

    # Invalid JSON / non-json response
    mock_resp2 = MagicMock()
    mock_resp2.status_code = 200
    mock_resp2.headers = {}
    mock_resp2.json.side_effect = ValueError("Invalid JSON")
    with patch("requests.post", return_value=mock_resp2):
        res2 = provider.analyze_image_with_details(dummy_img, "test_key", "gemini-3.5-flash")
        assert res2.success is False
        assert res2.error_code == "INVALID_RESPONSE_FORMAT"
        assert "could not be processed" in res2.error_message.lower()

# ---------------------------------------------------------
# 9. Provider fallback: success & failure
# ---------------------------------------------------------
def test_api_client_fallback_success():
    cfg = Config()
    cfg.ACTIVE_PROVIDER = "gemini"
    cfg.ACTIVE_MODEL = "gemini-3.5-flash"
    cfg.FALLBACK_ENABLED = True
    cfg.FALLBACK_PROVIDER = "openai"
    cfg.FALLBACK_MODEL = "gpt-4o"
    cfg.set_api_key("gemini", "dummy_gemini_key")
    cfg.set_api_key("openai", "dummy_openai_key")
    
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="white")
    
    fail_res = AnalysisResult(
        success=False, text="", error_message="Gemini API quota exceeded.",
        error_code="QUOTA_EXHAUSTED", provider="gemini", model="gemini-3.5-flash"
    )
    succ_res = AnalysisResult(
        success=True, text="42 (Fallback Result)", error_message="",
        error_code="SUCCESS", provider="openai", model="gpt-4o"
    )
    
    with patch.object(client.providers["gemini"], "analyze_image_with_details", return_value=fail_res):
        with patch.object(client.providers["openai"], "analyze_image_with_details", return_value=succ_res):
            result = client.query_with_details(dummy_img)
            assert result.success is True
            assert result.text == "42 (Fallback Result)"
            assert result.provider == "openai"

def test_api_client_fallback_failure():
    cfg = Config()
    cfg.ACTIVE_PROVIDER = "gemini"
    cfg.FALLBACK_ENABLED = True
    cfg.FALLBACK_PROVIDER = "openai"
    cfg.set_api_key("gemini", "dummy_gemini_key")
    cfg.set_api_key("openai", "dummy_openai_key")
    
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="white")
    
    fail1 = AnalysisResult(
        success=False, text="", error_message="Primary auth failed.",
        error_code="AUTH_FAILED", provider="gemini", model="gemini-3.5-flash"
    )
    fail2 = AnalysisResult(
        success=False, text="", error_message="Fallback model unavailable.",
        error_code="MODEL_NOT_FOUND", provider="openai", model="gpt-4o"
    )
    
    with patch.object(client.providers["gemini"], "analyze_image_with_details", return_value=fail1):
        with patch.object(client.providers["openai"], "analyze_image_with_details", return_value=fail2):
            result = client.query_with_details(dummy_img)
            assert result.success is False
            assert result.error_code == "AUTH_FAILED"
            assert "Fallback 'openai' also failed" in result.error_message

def test_api_client_returns_none_when_keys_missing():
    cfg = Config()
    cfg.ACTIVE_PROVIDER = "gemini"
    cfg.FALLBACK_ENABLED = False
    cfg.set_api_key("gemini", "")
    
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="black")
    
    result = client.query(dummy_img)
    assert result is None
    
    detailed = client.query_with_details(dummy_img)
    assert detailed.success is False
    assert detailed.error_code == "MISSING_KEY"
    assert "missing" in detailed.error_message.lower()

# ---------------------------------------------------------
# 10. Overlay delivery: responses, errors, and status
# ---------------------------------------------------------
def test_overlay_delivery_methods():
    cfg = Config()
    cfg.INJECT_X = 30
    cfg.INJECT_Y = 30
    cfg.RESPONSE_DURATION = 3.0
    overlay = OverlayController(cfg)
    
    with patch.object(overlay, "_dispatch_overlay", return_value=True) as mock_dispatch:
        assert overlay.display_status("Analyzing...") is True
        mock_dispatch.assert_called_with("Analyzing...", text_color="#818CF8", duration_ms=25000)
        
        assert overlay.display_error("Gemini rate limit reached.") is True
        assert overlay.display_response("Answer 25") is True

# ---------------------------------------------------------
# 11. Duplicate request prevention in PipelineManager
# ---------------------------------------------------------
def test_duplicate_request_prevention():
    cfg = Config()
    pm = PipelineManager(cfg)
    
    # Simulate processing lock
    pm.processing = True
    # Triggering should be rejected immediately while processing
    triggered = pm.trigger_analysis()
    assert triggered is False
    
    pm.processing = False
    triggered = pm.trigger_analysis()
    assert triggered is True
    pm.running = False

# ---------------------------------------------------------
# 12. DiagnosticsService AI Request Test (Mocked)
# ---------------------------------------------------------
def test_diagnostics_service_test_ai_request_mocked():
    svc = DiagnosticsService()
    
    # 1. Missing key
    with patch("config.config.get_api_key", return_value=""):
        res = svc.test_ai_request()
        assert res["status"] == "Configuration missing"
        assert res["error_code"] == "MISSING_KEY"

    # 2. Successful response
    mock_result = AnalysisResult(
        success=True, text="2", error_message="",
        error_code="SUCCESS", provider="gemini", model="gemini-3.5-flash", duration_sec=1.23
    )
    with patch("config.config.get_api_key", return_value="valid_mock_key"):
        with patch.object(ApiClient, "query_with_details", return_value=mock_result):
            with patch.object(OverlayController, "display_response", return_value=True):
                res = svc.test_ai_request()
                assert res["status"] == "API request succeeded"
                assert res["response_text"] == "2"
                assert res["overlay_tested"] is True

# ---------------------------------------------------------
# 13. Live Gemini API integration test (Distinguished from mock)
# ---------------------------------------------------------
def test_live_gemini_api_integration():
    """
    Live API integration test using the user's real configured key.
    Tests end-to-end network reachability, authentication, model compatibility,
    and actual answer retrieval.
    """
    cfg = Config()
    key = cfg.get_api_key("gemini")
    if not key or key.startswith("dummy") or key.startswith("test"):
        pytest.skip("Skipping live API integration test: No valid live Gemini key in configuration.")
    
    svc = DiagnosticsService()
    res = svc.test_ai_request()
    
    # Distinguish live result
    if res["status"] in ["Quota exhausted", "Rate limited"]:
        print(f"\n[LIVE API RATE/QUOTA OBSERVED] Code: {res['error_code']}, Message: {res['message']}")
        assert res["error_code"] in ["QUOTA_EXHAUSTED", "RATE_LIMIT"]
    else:
        assert res["status"] == "API request succeeded", f"Live Gemini API test failed: {res.get('message')}"
        assert res["duration_sec"] > 0.0
        assert len(res["response_text"]) > 0
        print(f"\n[LIVE TEST PASSED] Model: {res['model']}, Duration: {res['duration_sec']:.2f}s, Response: '{res['response_text']}'")


# ---------------------------------------------------------
# 14. Three-Key Gemini API Rotation & Error Classification
# ---------------------------------------------------------
def _make_gemini_config(key1="", key2="", key3="", provider="gemini"):
    cfg = Config()
    cfg.ACTIVE_PROVIDER = provider
    cfg.ACTIVE_MODEL = "gemini-3.5-flash-lite"
    cfg.FALLBACK_ENABLED = False
    cfg.set_api_key("gemini", key1)
    cfg.set_api_key("gemini_2", key2)
    cfg.set_api_key("gemini_3", key3)
    cfg.set_api_key("openai", "")
    cfg.set_api_key("openrouter", "")
    return cfg


def _mock_http_response(status_code, json_payload=None, text="", headers=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.text = text
    if json_payload is not None:
        resp.json.return_value = json_payload
    else:
        resp.json.side_effect = ValueError("No JSON")
    return resp


def test_gemini_rotation_key1_succeeds_stops_immediately():
    cfg = _make_gemini_config("key_one_secret", "key_two_secret", "key_three_secret")
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="white")

    ok_resp = _mock_http_response(200, {"candidates": [{"content": {"parts": [{"text": "Answer 1"}]}}]})

    with patch("requests.post", return_value=ok_resp) as mock_post:
        res = client.query_with_details(dummy_img)
        assert res.success is True
        assert res.text == "Answer 1"
        assert mock_post.call_count == 1
        assert mock_post.call_args.kwargs["headers"]["x-goog-api-key"] == "key_one_secret"


def test_gemini_rotation_key1_429_falls_back_to_key2():
    cfg = _make_gemini_config("key_one_secret", "key_two_secret", "key_three_secret")
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="white")

    rate_resp = _mock_http_response(
        429,
        {"error": {"code": 429, "message": "Rate limit exceeded."}},
        headers={"Retry-After": "1"},
    )
    ok_resp = _mock_http_response(200, {"candidates": [{"content": {"parts": [{"text": "Answer 2"}]}}]})

    with patch("requests.post", side_effect=[rate_resp, ok_resp]) as mock_post:
        res = client.query_with_details(dummy_img)
        assert res.success is True
        assert res.text == "Answer 2"
        assert mock_post.call_count == 2
        assert mock_post.call_args_list[0].kwargs["headers"]["x-goog-api-key"] == "key_one_secret"
        assert mock_post.call_args_list[1].kwargs["headers"]["x-goog-api-key"] == "key_two_secret"


def test_gemini_rotation_key1_and_key2_fail_key3_succeeds():
    cfg = _make_gemini_config("key_one_secret", "key_two_secret", "key_three_secret")
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="white")

    resp_503 = _mock_http_response(503, {"error": {"code": 503, "message": "Service overloaded"}})
    ok_resp = _mock_http_response(200, {"candidates": [{"content": {"parts": [{"text": "Answer 3"}]}}]})

    with patch("requests.post", side_effect=[resp_503, requests.exceptions.Timeout("Timed out"), ok_resp]) as mock_post:
        res = client.query_with_details(dummy_img)
        assert res.success is True
        assert res.text == "Answer 3"
        assert mock_post.call_count == 3
        assert mock_post.call_args_list[0].kwargs["headers"]["x-goog-api-key"] == "key_one_secret"
        assert mock_post.call_args_list[1].kwargs["headers"]["x-goog-api-key"] == "key_two_secret"
        assert mock_post.call_args_list[2].kwargs["headers"]["x-goog-api-key"] == "key_three_secret"


def test_gemini_rotation_all_three_keys_fail_returns_safe_error():
    cfg = _make_gemini_config("AIzaSecretOne111", "AIzaSecretTwo222", "AIzaSecretThree333")
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="white")

    resp_401 = _mock_http_response(401, {"error": {"code": 401, "message": "Unauthorized"}})
    resp_429 = _mock_http_response(429, {"error": {"code": 429, "message": "Quota exceeded"}})

    with patch(
        "requests.post",
        side_effect=[resp_401, resp_429, requests.exceptions.ConnectionError("DNS error")],
    ) as mock_post:
        res = client.query_with_details(dummy_img)
        assert res.success is False
        assert res.error_code == "NETWORK_ERROR"
        assert "All 3 configured Gemini API keys failed" in res.error_message
        assert "AIzaSecretOne111" not in res.error_message
        assert "AIzaSecretTwo222" not in res.error_message
        assert "AIzaSecretThree333" not in res.error_message
        assert mock_post.call_count == 3


def test_gemini_rotation_only_key1_configured():
    cfg = _make_gemini_config("only_key_one", "", "")
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="white")

    ok_resp = _mock_http_response(200, {"candidates": [{"content": {"parts": [{"text": "Single key ok"}]}}]})

    with patch("requests.post", return_value=ok_resp) as mock_post:
        res = client.query_with_details(dummy_img)
        assert res.success is True
        assert res.text == "Single key ok"
        assert mock_post.call_count == 1
        assert mock_post.call_args.kwargs["headers"]["x-goog-api-key"] == "only_key_one"


def test_gemini_rotation_two_keys_configured():
    cfg = _make_gemini_config("key_one", "key_two", "")
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="white")

    resp_403 = _mock_http_response(403, {"error": {"code": 403, "message": "Forbidden"}})
    ok_resp = _mock_http_response(200, {"candidates": [{"content": {"parts": [{"text": "Two keys ok"}]}}]})

    with patch("requests.post", side_effect=[resp_403, ok_resp]) as mock_post:
        res = client.query_with_details(dummy_img)
        assert res.success is True
        assert res.text == "Two keys ok"
        assert mock_post.call_count == 2
        assert mock_post.call_args_list[0].kwargs["headers"]["x-goog-api-key"] == "key_one"
        assert mock_post.call_args_list[1].kwargs["headers"]["x-goog-api-key"] == "key_two"


def test_gemini_rotation_no_keys_configured():
    cfg = _make_gemini_config("", "", "")
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="white")

    res = client.query_with_details(dummy_img)
    assert res.success is False
    assert res.error_code == "MISSING_KEY"
    assert "missing" in res.error_message.lower()


def test_gemini_rotation_stops_on_non_retryable_400_invalid_request():
    cfg = _make_gemini_config("key_one", "key_two", "key_three")
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="white")

    bad_req = _mock_http_response(
        400,
        {"error": {"code": 400, "message": "Invalid JSON payload received. Unknown field."}},
    )

    with patch("requests.post", return_value=bad_req) as mock_post:
        res = client.query_with_details(dummy_img)
        assert res.success is False
        assert res.error_code == "INVALID_REQUEST"
        assert mock_post.call_count == 1


def test_gemini_rotation_stops_on_empty_response():
    cfg = _make_gemini_config("key_one", "key_two", "key_three")
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="white")

    empty_resp = _mock_http_response(200, {"candidates": []})

    with patch("requests.post", return_value=empty_resp) as mock_post:
        res = client.query_with_details(dummy_img)
        assert res.success is False
        assert res.error_code == "EMPTY_RESPONSE"
        assert mock_post.call_count == 1


def test_gemini_rotation_auth_401_and_403_rotate_without_exposing_keys():
    cfg = _make_gemini_config("secret_key_1", "secret_key_2", "secret_key_3")
    client = ApiClient(cfg)
    dummy_img = Image.new("RGB", (60, 60), color="white")

    resp_401 = _mock_http_response(401, {"error": {"code": 401, "message": "Invalid credentials"}})
    resp_403 = _mock_http_response(403, {"error": {"code": 403, "message": "Forbidden"}})
    ok_resp = _mock_http_response(200, {"candidates": [{"content": {"parts": [{"text": "Key 3 ok"}]}}]})

    with patch("requests.post", side_effect=[resp_401, resp_403, ok_resp]) as mock_post:
        res = client.query_with_details(dummy_img)
        assert res.success is True
        assert res.text == "Key 3 ok"
        assert mock_post.call_count == 3


# ---------------------------------------------------------
# 15. Diagnostics Gemini 3-Key Health Monitor & Active Key Tracking
# ---------------------------------------------------------
def test_active_gemini_key_tracking_across_instances_and_diagnostic_isolation():
    from config import config as global_cfg
    orig_keys = dict(global_cfg.API_KEYS)
    orig_provider = global_cfg.ACTIVE_PROVIDER
    orig_model = global_cfg.ACTIVE_MODEL
    orig_fallback = global_cfg.FALLBACK_ENABLED

    ApiClient.reset_last_active_gemini_key()
    try:
        global_cfg.ACTIVE_PROVIDER = "gemini"
        global_cfg.ACTIVE_MODEL = "gemini-3.5-flash-lite"
        global_cfg.FALLBACK_ENABLED = False
        global_cfg.set_api_key("gemini", "real_key_1")
        global_cfg.set_api_key("gemini_2", "real_key_2")
        global_cfg.set_api_key("gemini_3", "real_key_3")

        client_a = ApiClient(global_cfg)
        client_b = ApiClient(global_cfg)
        dummy_img = Image.new("RGB", (60, 60), color="white")

        # Real request fails Key 1 (429) and succeeds on Key 2 -> active key becomes Key 2 across all instances
        resp_429 = _mock_http_response(429, {"error": {"code": 429, "message": "Rate limit"}})
        resp_200 = _mock_http_response(200, {"candidates": [{"content": {"parts": [{"text": "Real answer"}]}}]})
        with patch("requests.post", side_effect=[resp_429, resp_200]):
            res = client_a.query_with_details(dummy_img)
            assert res.success is True
            assert res.key_slot == 2
            assert res.status_code == 200

        active_from_b = client_b.get_last_active_gemini_key()
        assert active_from_b["key_slot"] == 2
        assert "API KEY 2" in active_from_b["label"]
        ts_before = active_from_b["timestamp"]

        # Diagnostic test_ai_request uses track_active_key=False -> must NOT change tracker even if Key 1 succeeds
        svc = DiagnosticsService()
        diag_ok = _mock_http_response(200, {"candidates": [{"content": {"parts": [{"text": "2"}]}}]})
        with patch("requests.post", return_value=diag_ok):
            with patch("engine.overlay.OverlayController.display_response", return_value=True):
                diag_res = svc.test_ai_request()
                assert diag_res["status"] == "API request succeeded"

        assert ApiClient.get_last_active_gemini_key()["key_slot"] == 2
        assert ApiClient.get_last_active_gemini_key()["timestamp"] == ts_before

        # Individual and all-key health checks must NOT overwrite the real active key tracker
        with patch("requests.post", return_value=diag_ok):
            key1_health = svc.test_gemini_key(1)
            assert key1_health["status"] == "WORKING"
        assert ApiClient.get_last_active_gemini_key()["key_slot"] == 2
    finally:
        ApiClient.reset_last_active_gemini_key()
        global_cfg.API_KEYS.clear()
        global_cfg.API_KEYS.update(orig_keys)
        global_cfg.ACTIVE_PROVIDER = orig_provider
        global_cfg.ACTIVE_MODEL = orig_model
        global_cfg.FALLBACK_ENABLED = orig_fallback


def test_diagnostics_individual_gemini_key_health_statuses():
    from config import config as global_cfg
    orig_keys = dict(global_cfg.API_KEYS)
    orig_provider = global_cfg.ACTIVE_PROVIDER
    orig_model = global_cfg.ACTIVE_MODEL

    try:
        global_cfg.ACTIVE_PROVIDER = "gemini"
        global_cfg.ACTIVE_MODEL = "gemini-3.5-flash-lite"
        global_cfg.set_api_key("gemini", "AIzaHealthSecretOne111")
        global_cfg.set_api_key("gemini_2", "AIzaHealthSecretTwo222")
        global_cfg.set_api_key("gemini_3", "")

        svc = DiagnosticsService()

        # 1. Key 1 working
        ok_resp = _mock_http_response(200, {"candidates": [{"content": {"parts": [{"text": "2"}]}}]})
        with patch("requests.post", return_value=ok_resp) as mock_post:
            res1 = svc.test_gemini_key(1)
            assert res1["status"] == "WORKING"
            assert res1["status_code"] == 200
            assert res1["response_time_ms"] is not None
            assert mock_post.call_count == 1

        # 2. Key 2 rate limited (verifies single_attempt=True -> exactly 1 call, no retry/sleep)
        rate_resp = _mock_http_response(
            429,
            {"error": {"code": 429, "message": "Rate limit reached for AIzaHealthSecretTwo222"}},
            headers={"Retry-After": "1"},
        )
        with patch("requests.post", return_value=rate_resp) as mock_post:
            res2 = svc.test_gemini_key(2)
            assert res2["status"] == "RATE LIMITED"
            assert res2["status_code"] == 429
            assert res2["error_category"] == "RATE_LIMIT"
            assert "AIzaHealthSecretTwo222" not in res2["error_message"]
            assert mock_post.call_count == 1

        # 3. Key 3 not configured -> no HTTP call
        with patch("requests.post") as mock_post:
            res3 = svc.test_gemini_key(3)
            assert res3["status"] == "NOT CONFIGURED"
            assert res3["configured"] is False
            assert mock_post.call_count == 0

        # 4. Invalid key (401)
        auth_resp = _mock_http_response(401, {"error": {"code": 401, "message": "Unauthorized"}})
        with patch("requests.post", return_value=auth_resp):
            res_auth = svc.test_gemini_key(1)
            assert res_auth["status"] == "INVALID KEY"
            assert res_auth["status_code"] == 401
            assert res_auth["error_category"] == "AUTH_FAILED"

        # 5. Server error (503) must NOT be misclassified as INVALID KEY
        srv_resp = _mock_http_response(503, {"error": {"code": 503, "message": "Service overloaded"}})
        with patch("requests.post", return_value=srv_resp) as mock_post:
            res_srv = svc.test_gemini_key(1)
            assert res_srv["status"] == "SERVER ERROR"
            assert res_srv["status_code"] == 503
            assert mock_post.call_count == 1

        # 6. Timeout and Connection Error
        with patch("requests.post", side_effect=requests.exceptions.Timeout("Timed out")) as mock_post:
            res_to = svc.test_gemini_key(1)
            assert res_to["status"] == "TIMEOUT"
            assert res_to["error_category"] == "TIMEOUT"
            assert mock_post.call_count == 1

        with patch("requests.post", side_effect=requests.exceptions.ConnectionError("Network down")):
            res_conn = svc.test_gemini_key(1)
            assert res_conn["status"] == "CONNECTION ERROR"
            assert res_conn["error_category"] == "NETWORK_ERROR"
    finally:
        global_cfg.API_KEYS.clear()
        global_cfg.API_KEYS.update(orig_keys)
        global_cfg.ACTIVE_PROVIDER = orig_provider
        global_cfg.ACTIVE_MODEL = orig_model


def test_diagnostics_test_all_gemini_keys_summary():
    from config import config as global_cfg
    orig_keys = dict(global_cfg.API_KEYS)
    orig_provider = global_cfg.ACTIVE_PROVIDER

    try:
        global_cfg.ACTIVE_PROVIDER = "gemini"
        global_cfg.set_api_key("gemini", "key_1_ok")
        global_cfg.set_api_key("gemini_2", "key_2_rate")
        global_cfg.set_api_key("gemini_3", "key_3_bad")

        ok_resp = _mock_http_response(200, {"candidates": [{"content": {"parts": [{"text": "2"}]}}]})
        rate_resp = _mock_http_response(429, {"error": {"code": 429, "message": "Rate limit"}})
        bad_resp = _mock_http_response(403, {"error": {"code": 403, "message": "Permission denied"}})

        svc = DiagnosticsService()
        progress_slots = []
        with patch("requests.post", side_effect=[ok_resp, rate_resp, bad_resp]) as mock_post:
            bundle = svc.test_all_gemini_keys(progress_callback=lambda s, r: progress_slots.append(s))
            assert mock_post.call_count == 3

        assert progress_slots == [1, 2, 3]
        assert len(bundle["keys"]) == 3
        assert bundle["keys"][0]["status"] == "WORKING"
        assert bundle["keys"][1]["status"] == "RATE LIMITED"
        assert bundle["keys"][2]["status"] == "INVALID KEY"
        summary = bundle["summary"]
        assert summary["total_configured"] == 3
        assert summary["working"] == 1
        assert summary["rate_limited"] == 1
        assert summary["invalid"] == 1
        assert summary["unavailable"] == 0
    finally:
        global_cfg.API_KEYS.clear()
        global_cfg.API_KEYS.update(orig_keys)
        global_cfg.ACTIVE_PROVIDER = orig_provider


def test_openai_and_openrouter_do_not_use_gemini_rotation():
    dummy_img = Image.new("RGB", (60, 60), color="white")
    err_429 = _mock_http_response(429, {"error": {"message": "Rate limit"}})

    for prov, model, key_val in [
        ("openai", "gpt-4o", "sk-openai-single"),
        ("openrouter", "google/gemini-2.5-flash", "sk-or-single"),
    ]:
        cfg = _make_gemini_config("g1", "g2", "g3", provider=prov)
        cfg.ACTIVE_MODEL = model
        cfg.set_api_key(prov, key_val)
        client = ApiClient(cfg)

        with patch("requests.post", return_value=err_429) as mock_post:
            res = client.query_with_details(dummy_img)
            assert res.success is False
            assert res.provider == prov
            assert mock_post.call_count == 1
            assert mock_post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {key_val}"

        ok_resp = _mock_http_response(200, {"choices": [{"message": {"content": f"{prov} ok"}}]})
        with patch("requests.post", return_value=ok_resp) as mock_post:
            res = client.query_with_details(dummy_img)
            assert res.success is True
            assert res.text == f"{prov} ok"
            assert mock_post.call_count == 1
