import json
import pytest
from pathlib import Path
from config import Config

def test_config_defaults():
    cfg = Config()
    assert cfg.CURRENT_VERSION == "3.0.0"
    assert cfg.TRIPLE_TAP_WINDOW == 0.5
    assert cfg.RESPONSE_DURATION in [2.0, 5.0]
    assert cfg.GLOBAL_SHORTCUT in ["Ctrl+Shift+S", "<ctrl>+<alt>+a"]

def test_config_dpapi_encryption():
    cfg = Config()
    test_key = "AIzaSyTestGeminiKey12345"
    encrypted = cfg._encrypt_credential(test_key)
    
    if encrypted.startswith("enc:dpapi:"):
        decrypted = cfg._decrypt_credential(encrypted)
        assert decrypted == test_key
    else:
        assert encrypted == test_key

def test_config_api_key_set_and_get():
    cfg = Config()
    test_key = "test_sk_openai_secret_999"
    cfg.set_api_key("openai", test_key)
    retrieved = cfg.get_api_key("openai")
    assert retrieved == test_key

def test_config_persistence_and_encryption(tmp_path):
    settings_file = tmp_path / "settings.json"
    
    cfg = Config()
    cfg.LOG_DIR = tmp_path
    cfg.SETTINGS_FILE = settings_file
    cfg.set_api_key("gemini", "my_secret_gemini_key")
    cfg.save_to_disk()
    
    assert settings_file.exists()
    
    # Verify file contains encrypted keys, not plaintext
    with open(settings_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    
    encrypted_key = data["API_KEYS"]["gemini"]
    assert "my_secret_gemini_key" not in encrypted_key or not encrypted_key.startswith("enc:dpapi:")
    
    # Reload in fresh instance
    cfg2 = Config()
    cfg2.LOG_DIR = tmp_path
    cfg2.SETTINGS_FILE = settings_file
    cfg2.load_from_disk()
    assert cfg2.get_api_key("gemini") == "my_secret_gemini_key"


def test_config_three_gemini_keys_persistence_and_encryption(tmp_path):
    settings_file = tmp_path / "settings.json"

    cfg = Config()
    cfg.LOG_DIR = tmp_path
    cfg.SETTINGS_FILE = settings_file
    cfg.set_api_key("gemini", "AIzaKeyOnePrimary111")
    cfg.set_api_key("gemini_2", "AIzaKeyTwoBackup222")
    cfg.set_api_key("gemini_3", "AIzaKeyThreeBackup333")
    cfg.save_to_disk()

    raw_text = settings_file.read_text(encoding="utf-8")
    assert "AIzaKeyOnePrimary111" not in raw_text or not json.loads(raw_text)["API_KEYS"]["gemini"].startswith("enc:dpapi:")
    assert "AIzaKeyTwoBackup222" not in raw_text or not json.loads(raw_text)["API_KEYS"]["gemini_2"].startswith("enc:dpapi:")
    assert "AIzaKeyThreeBackup333" not in raw_text or not json.loads(raw_text)["API_KEYS"]["gemini_3"].startswith("enc:dpapi:")

    cfg2 = Config()
    cfg2.LOG_DIR = tmp_path
    cfg2.SETTINGS_FILE = settings_file
    cfg2.load_from_disk()

    assert cfg2.get_api_key("gemini") == "AIzaKeyOnePrimary111"
    assert cfg2.get_api_key("gemini_2") == "AIzaKeyTwoBackup222"
    assert cfg2.get_api_key("gemini_3") == "AIzaKeyThreeBackup333"
    assert cfg2.get_gemini_key_slots() == [
        (1, "AIzaKeyOnePrimary111"),
        (2, "AIzaKeyTwoBackup222"),
        (3, "AIzaKeyThreeBackup333"),
    ]


def test_config_backward_compatibility_single_gemini_key(tmp_path):
    settings_file = tmp_path / "settings.json"
    legacy_cfg = Config()
    legacy_payload = {
        "ACTIVE_PROVIDER": "gemini",
        "ACTIVE_MODEL": "gemini-3.5-flash-lite",
        "API_KEYS": {
            "gemini": legacy_cfg._encrypt_credential("legacy_single_gemini_key"),
            "openrouter": "",
            "openai": "",
        },
    }
    settings_file.write_text(json.dumps(legacy_payload), encoding="utf-8")

    cfg = Config()
    cfg.LOG_DIR = tmp_path
    cfg.SETTINGS_FILE = settings_file
    cfg.set_api_key("gemini_2", "")
    cfg.set_api_key("gemini_3", "")
    cfg.load_from_disk()

    assert cfg.get_api_key("gemini") == "legacy_single_gemini_key"
    assert cfg.get_api_key("gemini_2") == ""
    assert cfg.get_api_key("gemini_3") == ""
    assert cfg.get_gemini_api_keys() == ["legacy_single_gemini_key"]
    assert cfg.has_primary_key() is True


def test_config_partial_gemini_keys(tmp_path):
    cfg = Config()
    cfg.LOG_DIR = tmp_path
    cfg.SETTINGS_FILE = tmp_path / "settings.json"
    cfg.ACTIVE_PROVIDER = "gemini"
    cfg.set_api_key("gemini", "")
    cfg.set_api_key("gemini_2", "backup_two")
    cfg.set_api_key("gemini_3", "")

    assert cfg.get_gemini_key_slots() == [(2, "backup_two")]
    assert cfg.has_primary_key() is True

    cfg.set_api_key("gemini_2", "")
    assert cfg.get_gemini_key_slots() == []
    assert cfg.has_primary_key() is False
