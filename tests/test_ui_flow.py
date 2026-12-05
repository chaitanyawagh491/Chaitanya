import os
import sys
import time
import requests
import subprocess
from pathlib import Path

# Ensure Tcl/Tk libraries are found across multiple sequential Tk instances on Windows
_tcl_base = Path(sys.base_prefix) / "tcl"
if (_tcl_base / "tcl8.6").exists():
    os.environ["TCL_LIBRARY"] = str(_tcl_base / "tcl8.6")
if (_tcl_base / "tk8.6").exists():
    os.environ["TK_LIBRARY"] = str(_tcl_base / "tk8.6")

import pytest
from config import config
from network.auth_client import KeyAuthHandler
from ui.window import ActivationWindow
from core.boot import BootSequence

def ensure_test_server():
    server_url = config.AUTH_SERVER_URL.rstrip('/')
    try:
        r = requests.get(f"{server_url}/api/ping", timeout=0.5)
        if r.status_code == 200:
            return
    except Exception:
        pass
    
    server_script = Path(__file__).parent.parent / "server" / "app.py"
    creationflags = 0x08000000 if sys.platform == "win32" else 0
    subprocess.Popen(
        [sys.executable, str(server_script)],
        cwd=str(server_script.parent.parent),
        creationflags=creationflags
    )
    for _ in range(25):
        try:
            r = requests.get(f"{server_url}/api/ping", timeout=0.5)
            if r.status_code == 200:
                break
        except Exception:
            pass
        time.sleep(0.1)

def test_activation_window_lifecycle_and_navigation(tmp_path):
    ensure_test_server()
    # Use real handler pointing to live server
    handler = KeyAuthHandler(
        name="PortalClient",
        owner_id="DevOwner",
        version=config.CURRENT_VERSION,
        data_dir=config.LOG_DIR
    )

    orig_settings_file = config.SETTINGS_FILE
    orig_log_dir = config.LOG_DIR
    orig_keys = dict(config.API_KEYS)
    orig_provider = config.ACTIVE_PROVIDER
    orig_model = config.ACTIVE_MODEL

    boot = BootSequence(config.CURRENT_VERSION)
    boot.begin("TestBoot")
    boot.ok("Ready")
    
    authorized_called = []
    
    app = ActivationWindow(
        handler=handler,
        on_authorized=lambda: authorized_called.append(True),
        on_start_engine=lambda: None,
        on_stop_engine=lambda: None,
        on_shortcut_changed=lambda s: None,
        on_logout=lambda: None,
    )
    
    try:
        # Verify app window initialized
        assert app.winfo_exists()
        assert app.title() == "Visual Analyzer"
        
        # Verify initial auth view shown
        assert app.is_authenticated is False
        
        # Test simulated login with admin credentials
        user_info = handler.login_username_password("admin", "admin123", remember=False)
        assert user_info.get("username") == "admin"
        assert user_info.get("role") == "admin"
        
        # Feed login to app window
        app._on_login_success({"user_data": user_info, "token": handler.session_token})
        assert app.is_authenticated is True
        assert app.is_admin is True
        assert len(authorized_called) == 1
        
        # Test navigation across all views
        for tab in ["dash", "sub", "pref", "notes", "diag", "admin"]:
            app._navigate_to(tab)
            assert app._current_tab == tab

        # Verify DiagnosticsView AI Pipeline Gemini 3-key health monitor widgets exist
        from ui.views.diag import DiagnosticsView
        diag_view = app._views["diag"]
        assert isinstance(diag_view, DiagnosticsView)
        assert set(diag_view._key_cards.keys()) == {1, 2, 3}
        assert diag_view._btn_test_all_keys.winfo_exists()
        assert diag_view._lbl_active_key.winfo_exists()
        assert diag_view._lbl_health_summary.winfo_exists()
        for slot in (1, 2, 3):
            assert diag_view._key_cards[slot]["btn"].winfo_exists()
            assert diag_view._key_cards[slot]["status"].winfo_exists()
            assert diag_view._key_cards[slot]["meta"].winfo_exists()

        # Verify PreferencesView has three separate masked Gemini API key fields + OpenAI/OpenRouter
        from ui.views.settings import PreferencesView
        pref_view = app._views["pref"]
        assert isinstance(pref_view, PreferencesView)
        assert pref_view._ent_gemini_key_1.cget("show") == "*" or pref_view._ent_gemini_key_1._pre_placeholder_arguments.get("show") == "*"
        assert pref_view._ent_gemini_key_2.cget("show") == "*" or pref_view._ent_gemini_key_2._pre_placeholder_arguments.get("show") == "*"
        assert pref_view._ent_gemini_key_3.cget("show") == "*" or pref_view._ent_gemini_key_3._pre_placeholder_arguments.get("show") == "*"
        assert pref_view._ent_openai_key.winfo_exists()
        assert pref_view._ent_openrouter_key.winfo_exists()

        # Verify saving & loading independent Gemini keys using isolated temp settings file
        config.LOG_DIR = tmp_path
        config.SETTINGS_FILE = tmp_path / "settings.json"
        pref_view._ent_gemini_key_1.delete(0, "end")
        pref_view._ent_gemini_key_1.insert(0, "ui_key_one")
        pref_view._ent_gemini_key_2.delete(0, "end")
        pref_view._ent_gemini_key_2.insert(0, "ui_key_two")
        pref_view._ent_gemini_key_3.delete(0, "end")
        pref_view._ent_gemini_key_3.insert(0, "ui_key_three")
        pref_view._save_preferences()
        assert config.get_api_key("gemini") == "ui_key_one"
        assert config.get_api_key("gemini_2") == "ui_key_two"
        assert config.get_api_key("gemini_3") == "ui_key_three"

        # Toggle show/hide on Gemini Key 1
        toggle_btn = pref_view._gemini_toggle_buttons[1]
        PreferencesView._toggle_key_visibility(pref_view._ent_gemini_key_1, toggle_btn)
        assert pref_view._ent_gemini_key_1.cget("show") == ""
        assert toggle_btn.cget("text") == "Hide"
        PreferencesView._toggle_key_visibility(pref_view._ent_gemini_key_1, toggle_btn)
        assert pref_view._ent_gemini_key_1.cget("show") == "*"
        assert toggle_btn.cget("text") == "Show"
            
        # Test logout flow
        app._logout()
        assert app.is_authenticated is False
        assert app.logged_in is False
        
    finally:
        config.SETTINGS_FILE = orig_settings_file
        config.LOG_DIR = orig_log_dir
        config.API_KEYS.clear()
        config.API_KEYS.update(orig_keys)
        config.ACTIVE_PROVIDER = orig_provider
        config.ACTIVE_MODEL = orig_model
        try:
            app.update_idletasks()
        except Exception:
            pass
        app.destroy()

def test_activation_window_seamless_local_entry():
    handler = KeyAuthHandler(
        name="PortalClient",
        owner_id="DevOwner",
        version=config.CURRENT_VERSION,
        data_dir=config.LOG_DIR
    )
    
    authorized_called = []
    
    app = ActivationWindow(
        handler=handler,
        on_authorized=lambda: authorized_called.append(True),
        on_start_engine=lambda: None,
        on_stop_engine=lambda: None,
        on_shortcut_changed=lambda s: None,
        on_logout=lambda: None,
    )
    
    try:
        # Simulate local session result directly
        local_res = handler.get_or_create_local_session()
        assert local_res["success"] is True
        
        app._on_login_success(local_res)
        assert app.is_authenticated is True
        assert app.logged_in is True
        assert app._current_tab == "dash"
        assert len(authorized_called) == 1
    finally:
        try:
            app.update_idletasks()
        except Exception:
            pass
        app.destroy()

