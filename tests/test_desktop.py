import os
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from pydantic import SecretStr

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
def test_launch_starts_backend_when_connection_fails(monkeypatch, tmp_path, error):
    from wdo_monster import desktop

    monkeypatch.chdir(tmp_path)
    get = Mock(side_effect=error("Backend unavailable"))
    monkeypatch.setattr(httpx, "get", get)
    popen = Mock()
    monkeypatch.setattr(desktop.subprocess, "Popen", popen)
    app = Mock()
    app.exec.return_value = 0
    monkeypatch.setattr(desktop, "QApplication", Mock(return_value=app))
    window = Mock()
    monkeypatch.setattr(desktop, "Window", Mock(return_value=window))

    with pytest.raises(SystemExit) as exc:
        desktop.launch(SimpleNamespace(port=18765, api_token=SecretStr("test-token")))

    assert exc.value.code == 0
    assert popen.call_args.args[0] == [desktop.sys.executable, "-m", "wdo_monster", "backend"]
    assert (tmp_path / ".local" / "backend.log").exists()
    window.show.assert_called_once()
    app.exec.assert_called_once()


def test_desktop_builds_all_screens(tmp_path):
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication
    from wdo_monster.desktop import Window

    app = QApplication.instance() or QApplication([])
    QFontDatabase.addApplicationFont("C:/Windows/Fonts/segoeui.ttf")
    window = Window(SimpleNamespace(port=18765, api_token=SecretStr("test-token")))
    assert window.tabs.count() == 6
    assert window.holidays.isReadOnly()
    window.timer.stop()
    window.show()
    window.grab().save(str(tmp_path / "desktop.png"))
    window.close()
    app.quit()


@pytest.mark.parametrize("saved_account", [None, 123])
@pytest.mark.parametrize("state_first", [False, True])
def test_settings_use_mt5_account_without_typing(monkeypatch, saved_account, state_first):
    from PySide6.QtWidgets import QApplication
    from wdo_monster.desktop import Window
    from wdo_monster.models import Settings

    app = QApplication.instance() or QApplication([])
    request = Mock()
    monkeypatch.setattr(Window, "request", request)
    window = Window(SimpleNamespace(port=18765, api_token=SecretStr("test-token")))
    window.timer.stop()
    settings = Settings(confirmed_account=saved_account).model_dump(mode="json")
    state = dict(
        connected=True, account=dict(login=456, equity=10000), running=False,
        catching_up=False, positions=[],
    )
    try:
        if state_first:
            window.show_state(state)
            window.show_settings(settings)
        else:
            window.show_settings(settings)
            window.show_state(state)
        assert window.account_id.isReadOnly()
        assert window.account_id.text() == "456"
        window.calendar_confirm.setChecked(True)
        window.save_settings()
        assert request.call_args.args[:2] == ("PUT", "/settings")
        assert request.call_args.args[2]["confirmed_account"] == 456
        # Polling must keep the detected account even before settings are saved.
        window.show_state(state)
        assert window.account_id.text() == "456"
    finally:
        window.close()
        app.quit()


@pytest.mark.parametrize("now_parts", [(2026, 10, 30, 18), (2027, 1, 1, 0)])
def test_discovered_contracts_include_current_year_expirations_for_history(monkeypatch, now_parts):
    from datetime import datetime, timedelta

    from PySide6.QtWidgets import QApplication
    from wdo_monster import desktop
    from wdo_monster.models import SP

    now = datetime(*now_parts, tzinfo=SP)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(desktop, "datetime", Clock)
    monkeypatch.setattr(desktop.Window, "request", Mock())
    app = QApplication.instance() or QApplication([])
    window = desktop.Window(SimpleNamespace(port=18765, api_token=SecretStr("test-token")))
    window.timer.stop()
    year_start = datetime(now.year, 1, 1, tzinfo=SP)
    rows = [
        dict(name=name, expiration_time=expiration.timestamp())
        for name, expiration in [
            ("old", year_start - timedelta(seconds=1)),
            ("year_start", year_start),
            ("expired_today", now),
            ("current", now + timedelta(days=30)),
            ("future_year", datetime(now.year + 1, 2, 1, tzinfo=SP)),
        ]
    ] + [dict(name="continuous", expiration_time=0)]
    try:
        window.show_contracts([dict(symbol="saved")])
        window.load_symbols(rows)
        assert [window.symbol.itemText(i) for i in range(window.symbol.count())] == [
            "current", "future_year",
        ]
        expected = ["current", "expired_today", "future_year", "saved", "year_start"]
        assert [window.bt_symbol.itemText(i) for i in range(window.bt_symbol.count())] == expected
        window.bt_symbol.setCurrentText("expired_today")
        window.show_contracts([dict(symbol="saved")])
        assert [window.bt_symbol.itemText(i) for i in range(window.bt_symbol.count())] == expected
        assert window.bt_symbol.currentText() == "expired_today"
        window.collect_history()
        assert window.request.call_args.args[:2] == ("POST", "/collections")
        assert window.request.call_args.args[2]["symbol"] == "expired_today"
    finally:
        window.close()
        app.quit()
