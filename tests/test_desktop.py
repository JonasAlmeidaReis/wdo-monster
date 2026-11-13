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
    identity = Mock()
    monkeypatch.setattr(desktop, "set_app_identity", identity)

    with pytest.raises(SystemExit) as exc:
        desktop.launch(SimpleNamespace(port=18765, api_token=SecretStr("test-token")))

    assert exc.value.code == 0
    assert popen.call_args.args[0] == [desktop.sys.executable, "-m", "wdo_monster", "backend"]
    assert (tmp_path / ".local" / "backend.log").exists()
    window.showMaximized.assert_called_once()
    window.showFullScreen.assert_not_called()
    identity.assert_called_once()
    app.setWindowIcon.assert_called_once_with(window.windowIcon.return_value)
    app.exec.assert_called_once()


def test_desktop_builds_all_screens(tmp_path):
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication
    from wdo_monster.desktop import Window

    app = QApplication.instance() or QApplication([])
    QFontDatabase.addApplicationFont("C:/Windows/Fonts/segoeui.ttf")
    window = Window(SimpleNamespace(port=18765, api_token=SecretStr("test-token")))
    assert window.tabs.count() == 6
    assert not hasattr(window, "holidays")
    assert not hasattr(window, "account_id")
    assert not window.windowIcon().isNull()
    assert {size.width() for size in window.windowIcon().availableSizes()} >= {16, 32, 48, 256}
    window.timer.stop()
    window.show()
    window.grab().save(str(tmp_path / "desktop.png"))
    window.close()
    app.quit()


@pytest.fixture
def desktop_window():
    from PySide6.QtWidgets import QApplication
    from wdo_monster.desktop import Window

    app = QApplication.instance() or QApplication([])
    window = Window(SimpleNamespace(port=18765, api_token=SecretStr("test-token")))
    window.timer.stop()
    window.animation.stop()
    window.network = Mock()
    yield window
    window.close()
    app.quit()


def test_retroactive_collection_remains_visible_with_analysis_error(desktop_window):
    from datetime import datetime
    from wdo_monster.models import SP

    window = desktop_window
    cursor = int(datetime(2026, 11, 12, 9, tzinfo=SP).timestamp() * 1000)
    target = int(datetime(2026, 11, 12, 15, tzinfo=SP).timestamp() * 1000)
    state = dict(connected=True, running=True, catching_up=True, positions=[],
                 error="Sem candles coletados para análise",
                 collection=dict(cursor_msc=cursor, target_msc=target, percent=50))
    window.show_state(state)
    assert not window.collection_progress.isHidden()
    assert window.collection_progress.value() == 50
    assert "12/11/2026 09:00:00" in window.collection_status.text()
    assert "12/11/2026 15:00:00" in window.collection_status.text()
    assert "Novas entradas aguardam" in window.collection_status.text()
    assert "aguardando coleta retroativa" in window.operation_status.text()
    window.show_state(dict(state, connected=False))
    assert "Coleta pausada" in window.collection_status.text()
    window.show_state(dict(state, catching_up=False, error="",
                           collection=dict(cursor_msc=target, target_msc=target, percent=100)))
    assert window.collection_progress.isHidden()
    assert "Coleta atualizada até 12/11/2026 15:00:00" in window.collection_status.text()
    assert window.operation_status.text() == "Operação: Operando"


def test_retroactive_collection_without_progress_uses_busy_indicator(desktop_window):
    desktop_window.show_state(dict(connected=True, running=True, catching_up=True, positions=[]))
    assert not desktop_window.collection_progress.isHidden()
    assert desktop_window.collection_progress.maximum() == 0
    assert "preparando recuperação" in desktop_window.collection_status.text()


def test_backtest_report_shows_metrics_trades_and_sorts_formatted_values(desktop_window):
    from PySide6.QtCore import Qt

    window = desktop_window
    trades = [dict(entry_time=f"2026-10-{day}T09:00:00-03:00",
                   exit_time=f"2026-10-{day}T09:05:00-03:00", side=side, volume="1",
                   entry="5000.5", exit="5010", stop="4990", target="5020",
                   profit=profit, reason=reason, segment=segment)
              for day, side, profit, reason, segment in [
                  (31, "buy", "1000", "target", "development"),
                  (30, "sell", "-20", "stop", "validation"),
                  (29, "buy", "0", "session_end", "boundary"),
              ]]
    result = dict(profit="980", final_capital="10980", max_drawdown="20", trades=trades,
                  win_rate=1 / 3, expectancy="326.67", exposure_seconds=900, tick_count=1000,
                  slippage_ticks="1", quality=dict(invalid_quotes=0, gaps_over_60s=1, rejected_volume=2),
                  segments={key: dict(trades=1, profit=profit) for key, profit in
                            [("development", "1000"), ("validation", "-20"), ("boundary", "0")]})
    window.show_report(dict(status="completed", result=result))
    assert window.bt_metrics["profit"].text() == "R$ 980,00"
    assert window.bt_metrics["win_rate"].text() == "33,3%"
    assert window.bt_metrics["trades"].text() == "3"
    assert window.bt_trades.item(0, 1).text() == "31/10/2026 09:00:00"
    assert window.bt_trades.item(0, 3).text() == "Compra"
    assert window.bt_trades.item(0, 5).text() == "5000,5"
    assert window.bt_trades.item(1, 10).text() == "Stop"
    assert window.bt_trades.item(0, 9).foreground().color().name() == "#86efac"
    assert window.bt_trades.item(1, 9).foreground().color().name() == "#fda4af"
    assert window.bt_segments.rowCount() == 3
    assert "Taxas e corretagem não consideradas" in window.bt_details.text()
    window.bt_trades.sortItems(9, Qt.SortOrder.AscendingOrder)
    assert [window.bt_trades.item(i, 0).text() for i in range(3)] == ["2", "3", "1"]
    window.show_report(dict(status="completed", result=result))
    assert window.bt_trades.item(0, 9).text() == "R$ -20,00"
    assert window.bt_trades.item(0, 9).foreground().color().name() == "#fda4af"
    window.bt_trades.sortItems(1, Qt.SortOrder.AscendingOrder)
    assert window.bt_trades.item(0, 0).text() == "3"
    window.show_report(dict(status="completed", result=dict(result, trades=[])))
    assert window.bt_trades.rowCount() == 0
    assert "Nenhuma operação" in window.bt_report.text()
    window.show_report(dict(status="failed", error="Sem dados suficientes"))
    assert "Sem dados suficientes" in window.bt_report.text()
    assert window.bt_metrics["profit"].text() == "—"
    assert window.bt_segments.rowCount() == 0
    assert window.bt_details.text() == ""


def network_reply(window, data, failed=False):
    import json
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtNetwork import QNetworkReply

    class Reply(QObject):
        finished = Signal()

        def readAll(self):
            return json.dumps(data).encode()

        def error(self):
            return (QNetworkReply.NetworkError.ContentAccessDenied if failed
                    else QNetworkReply.NetworkError.NoError)

        def errorString(self):
            return "Falha de rede"

    reply = Reply()
    window.network.sendCustomRequest.return_value = reply
    return reply


@pytest.fixture
def strategy_row():
    from wdo_monster.models import StrategyParams

    return dict(id=1, name="Teste", description="Descrição", version=1, status="pending", origin="manual",
                code="def on_bar(context, state, params):\n    return {'side': 'none'}",
                params=StrategyParams().model_dump(mode="json"))


@pytest.mark.parametrize("field", ["name", "description", "code", "timeframe", "risk", "daily", "stop_atr", "target_r"])
def test_save_requires_code_or_parameter_change_and_disables_on_revert(desktop_window, strategy_row, field):
    window = desktop_window
    assert not window.save_strategy_button.isEnabled()
    window.show_strategies([strategy_row])
    window.strategy_table.selectRow(0)
    assert not window.save_strategy_button.isEnabled()
    widget = getattr(window, field)
    if field == "code":
        original = widget.toPlainText()
        widget.setPlainText(original + "\n# alteração")
    elif field in ("name", "description"):
        original = widget.text()
        widget.setText(original + " alterado")
    elif field == "timeframe":
        original = widget.currentText()
        widget.setCurrentText("1")
    else:
        original = widget.value()
        widget.setValue(original + 1)
    assert window.save_strategy_button.isEnabled()
    if field == "code":
        widget.setPlainText(original)
    elif field in ("name", "description"):
        widget.setText(original)
    elif field == "timeframe":
        widget.setCurrentText(original)
    else:
        widget.setValue(original)
    assert not window.save_strategy_button.isEnabled()
    window.save_version()
    window.network.sendCustomRequest.assert_not_called()


def test_strategy_contract_quantity_is_only_configured_globally(desktop_window, strategy_row):
    window = desktop_window
    assert not hasattr(window, "contract_cap")
    assert window.global_cap.value() == 4
    window.show_strategies([dict(strategy_row, params={**strategy_row["params"], "max_contracts": 1})])
    window.strategy_table.selectRow(0)
    assert window.strategy_table.columnCount() == 6
    window.request = Mock()
    window.name.setText("Changed")
    window.save_version()
    assert "max_contracts" not in window.request.call_args.args[2]["params"]


@pytest.mark.parametrize("failed,edit_during_request", [(False, False), (False, True), (True, False)])
def test_save_button_tracks_submitted_changes(desktop_window, strategy_row, failed, edit_during_request):
    window = desktop_window
    window.refresh = Mock()
    window.show_strategies([strategy_row])
    window.strategy_table.selectRow(0)
    window.code.appendPlainText("# alteração")
    reply = network_reply(window, {"id": 2}, failed=failed)
    window.save_strategy_button.click()
    assert not window.save_strategy_button.isEnabled()
    if edit_during_request:
        window.code.appendPlainText("# alteração posterior ao envio")
        assert not window.save_strategy_button.isEnabled()
    reply.finished.emit()
    assert window.save_strategy_button.isEnabled() == (failed or edit_during_request)
    if not failed and not edit_during_request:
        window.save_version()
        window.network.sendCustomRequest.assert_called_once()


@pytest.mark.parametrize("status", ["pending", "approved", "rejected"])
def test_expert_review_buttons_follow_selection_and_status(desktop_window, strategy_row, status):
    window = desktop_window
    window.request = Mock()
    assert not window.approve_button.isEnabled()
    assert not window.reject_button.isEnabled()
    window.show_strategies([dict(strategy_row, status=status)])
    window.expert_table.selectRow(0)
    assert window.approve_button.isEnabled() == (status == "pending")
    assert window.reject_button.isEnabled() == (status == "pending")
    if status != "pending":
        window.review(True)
        window.review(False)
        window.request.assert_not_called()
    window.expert_table.clearSelection()
    assert not window.approve_button.isEnabled()
    assert not window.reject_button.isEnabled()


@pytest.mark.parametrize("approve", [True, False])
def test_review_blocks_both_buttons_during_request_and_after_success(desktop_window, strategy_row, approve):
    window = desktop_window
    window.refresh = Mock()
    window.show_strategies([strategy_row])
    window.expert_table.selectRow(0)
    reply = network_reply(window, {"ok": True})
    (window.approve_button if approve else window.reject_button).click()
    assert not window.approve_button.isEnabled()
    assert not window.reject_button.isEnabled()
    window.select_expert()
    assert not window.approve_button.isEnabled()
    reply.finished.emit()
    assert window.selected(window.expert_table)["status"] == ("approved" if approve else "rejected")
    assert not window.approve_button.isEnabled()
    assert not window.reject_button.isEnabled()


def test_polling_status_update_disables_expert_review(desktop_window, strategy_row):
    window = desktop_window
    window.show_strategies([strategy_row])
    window.expert_table.selectRow(0)
    assert window.approve_button.isEnabled()
    window.show_strategies([dict(strategy_row, status="approved")])
    assert not window.approve_button.isEnabled()
    assert not window.reject_button.isEnabled()


@pytest.mark.parametrize("table_name,button_name", [
    ("strategy_table", "strategy_backtest_button"),
    ("expert_table", "expert_backtest_button"),
])
def test_backtest_shortcuts_require_selection(desktop_window, strategy_row, table_name, button_name):
    window = desktop_window
    table = getattr(window, table_name)
    button = getattr(window, button_name)
    assert not button.isEnabled()
    window.show_strategies([strategy_row])
    assert not button.isEnabled()
    table.selectRow(0)
    assert button.isEnabled()
    button.click()
    assert window.tabs.currentIndex() == 2
    assert window.bt_strategy.currentData() == strategy_row["id"]
    table.clearSelection()
    assert not button.isEnabled()
    window.show_strategies([])
    assert not button.isEnabled()


def test_saving_does_not_mark_another_selected_strategy_as_changed(desktop_window, strategy_row):
    window = desktop_window
    window.refresh = Mock()
    window.show_strategies([strategy_row, dict(strategy_row, id=2, name="Outra estratégia")])
    window.strategy_table.selectRow(0)
    window.code.appendPlainText("# alteração")
    reply = network_reply(window, {"id": 3})
    window.save_strategy_button.click()
    window.strategy_table.selectRow(1)
    reply.finished.emit()
    assert window.loaded_strategy["id"] == 2
    assert not window.save_strategy_button.isEnabled()


@pytest.mark.parametrize("path", ["/backtests", "/collections", "/ai/expert", "/ai/switch"])
@pytest.mark.parametrize("status", ["completed", "failed"])
def test_job_button_stays_busy_until_job_finishes(desktop_window, path, status):
    from PySide6.QtWidgets import QPushButton

    window = desktop_window
    button = QPushButton("Executar")
    window.action_button = button
    reply = network_reply(window, {"id": "job-1"})
    window.request("POST", path)
    window.action_button = None
    assert not button.isEnabled()
    first_frame = button.text()
    window.animate_loading()
    assert button.text() != first_frame
    reply.finished.emit()
    assert not button.isEnabled()
    assert not window.progress.isHidden()
    poll_path = "/ai" if path.startswith("/ai/") else path
    reply = network_reply(window, [{"id": "job-1", "status": "running"}])
    window.request("GET", poll_path, quiet=True)
    reply.finished.emit()
    assert not button.isEnabled()
    reply = network_reply(window, [{"id": "job-1", "status": status, "error": "Falha na tarefa"}])
    window.request("GET", poll_path, quiet=True)
    reply.finished.emit()
    assert button.isEnabled()
    assert button.text() == "Executar"
    assert window.progress.isHidden()
    assert window.pending_requests == 0
    assert window.pending_jobs == {}
    assert window.feedback.property("tone") == ("error" if status == "failed" else "success")


@pytest.mark.parametrize("failed", [False, True])
def test_quiet_request_does_not_show_progress(desktop_window, failed):
    window = desktop_window
    callback = Mock()
    reply = network_reply(window, {}, failed=failed)
    window.request("GET", "/state", callback=callback, quiet=True)
    assert window.progress.isHidden()
    reply.finished.emit()
    assert window.progress.isHidden()
    assert window.pending_requests == 0
    if failed:
        assert window.notice.property("tone") == "error"
        callback.assert_not_called()
    else:
        callback.assert_called_once_with({})


@pytest.mark.parametrize("quiet_finishes_first", [False, True])
def test_polling_does_not_change_manual_request_progress(desktop_window, quiet_finishes_first):
    window = desktop_window
    manual_reply = network_reply(window, {})
    window.request("GET", "/symbols")
    quiet_reply = network_reply(window, {})
    window.request("GET", "/state", quiet=True)
    assert not window.progress.isHidden()
    first, last = (quiet_reply, manual_reply) if quiet_finishes_first else (manual_reply, quiet_reply)
    first.finished.emit()
    assert window.progress.isHidden() == (not quiet_finishes_first)
    last.finished.emit()
    assert window.progress.isHidden()
    assert window.pending_requests == 0


def test_request_failure_restores_button_and_preserves_error_on_state_refresh(desktop_window):
    from PySide6.QtWidgets import QPushButton

    window = desktop_window
    button = QPushButton("Salvar")
    window.action_button = button
    reply = network_reply(window, {"detail": [{"loc": ["body", "name"], "msg": "Campo obrigatório"}]}, failed=True)
    window.request("POST", "/strategies")
    window.action_button = None
    reply.finished.emit()
    assert button.isEnabled()
    assert button.text() == "Salvar"
    assert "body / name: Campo obrigatório" in window.feedback.text()
    window.show_state(dict(connected=False, running=False, catching_up=False, positions=[]))
    assert window.notice.property("tone") == "warning"
    assert window.feedback.property("tone") == "error"
    assert window.progress.isHidden()


@pytest.mark.parametrize("feedback", [False, True])
def test_notice_opens_complete_plain_text_in_dialog(desktop_window, feedback):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog, QPlainTextEdit

    window = desktop_window
    message = "Conecte uma conta demo.\n" + "Detalhes do erro <b>MT5 & conexão</b>. " * 30
    window.set_notice(message, "error", feedback=feedback)
    window.show()
    QApplication.processEvents()
    notice = window.feedback if feedback else window.notice
    assert notice.width() <= 620
    assert notice.height() == 40
    QTest.mouseClick(notice, Qt.MouseButton.LeftButton)
    dialog = next(dialog for dialog in window.findChildren(QDialog) if dialog.isVisible())
    contents = dialog.findChild(QPlainTextEdit)
    assert contents.isReadOnly()
    assert contents.toPlainText() == notice.text()
    assert message in contents.toPlainText()
    window.set_notice("Outra mensagem", "success", feedback=feedback)
    assert message in contents.toPlainText()
    QTest.keyClick(dialog, Qt.Key.Key_Escape)


def test_notice_elides_long_text_and_recovers_it_when_resized(monkeypatch, desktop_window):
    from wdo_monster import desktop

    notice = desktop_window.notice
    full_text = "Erro · " + "Conexão com o servidor indisponível. " * 4
    notice.setText(full_text)
    painter = Mock()
    monkeypatch.setattr(desktop, "QStylePainter", Mock(return_value=painter))
    notice.resize(220, 40)
    notice.paintEvent(None)
    preview = painter.drawControl.call_args.args[1].text
    assert preview.endswith("…")
    assert len(preview) < len(full_text)
    assert notice.text() == full_text
    notice.setText("Erro · Conecte uma conta demo.")
    notice.resize(620, 40)
    notice.paintEvent(None)
    assert painter.drawControl.call_args.args[1].text == notice.text()


@pytest.mark.parametrize("feedback", [False, True])
def test_notices_expire_and_only_new_actions_restart_identical_messages(monkeypatch, desktop_window, feedback):
    from PySide6.QtTest import QSignalSpy

    window = desktop_window
    monkeypatch.setattr(window.socket, "open", Mock())
    notice = window.feedback if feedback else window.notice
    assert notice.dismiss_timer.interval() == 4000
    assert notice.dismiss_timer.isSingleShot()
    notice.dismiss_timer.setInterval(1)
    expired = QSignalSpy(notice.dismiss_timer.timeout)
    window.set_notice("Mensagem temporária", "error", feedback=feedback)
    assert not notice.isHidden()
    assert notice.dismiss_timer.isActive()
    assert expired.wait(500)
    assert notice.isHidden()
    assert not notice.dismiss_timer.isActive()
    window.set_notice("Mensagem temporária", "error", feedback=feedback)
    assert notice.isHidden() == (not feedback)
    assert notice.dismiss_timer.isActive() == feedback
    window.set_notice("Uma nova mensagem", "error", feedback=feedback)
    assert not notice.isHidden()
    assert notice.dismiss_timer.isActive()


def test_state_polling_does_not_restart_notification_timer(monkeypatch, desktop_window):
    window = desktop_window
    timer = window.notice.dismiss_timer
    start = Mock(wraps=timer.start)
    monkeypatch.setattr(timer, "start", start)
    state = dict(connected=False, running=False, catching_up=False, positions=[])
    window.show_state(state)
    window.show_state(state)
    start.assert_called_once()
    window.show_state(dict(state, error="Uma falha diferente"))
    assert start.call_count == 2


def test_syntax_highlighting_and_multiline_strings(desktop_window):
    window = desktop_window
    window.code.setPlainText('def on_bar():\n    """Descrição\n    # ainda é string\n    """\n    return 42 # comentário')
    window.code_highlighter.rehighlight()
    document = window.code.document()
    assert document.firstBlock().layout().formats()[0].format.foreground().color().name() == "#c4b5fd"
    string_block = document.findBlockByNumber(2)
    assert string_block.userState() == 2
    assert string_block.layout().formats()[0].format.foreground().color().name() == "#86efac"
    assert document.findBlockByNumber(3).userState() == 0
    colors = {f.format.foreground().color().name() for f in document.lastBlock().layout().formats()}
    assert {"#c4b5fd", "#fdba74", "#929caf"} <= colors


def test_maximized_window_keeps_native_controls(desktop_window):
    from PySide6.QtCore import Qt

    window = desktop_window
    window.showMaximized()
    assert window.isMaximized()
    assert not window.isFullScreen()
    assert window.windowFlags() & Qt.WindowType.WindowMinMaxButtonsHint
    assert window.windowFlags() & Qt.WindowType.WindowCloseButtonHint
    window.showNormal()
    assert not window.isMaximized()


@pytest.mark.parametrize("result", [0, -2147024809])
def test_native_title_bar_uses_application_colors(monkeypatch, desktop_window, result):
    import ctypes
    from wdo_monster import desktop_style

    attributes = {}

    def set_attribute(handle, attribute, pointer, size):
        assert handle == 0x123456789
        assert size == 4
        attributes[attribute] = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint32)).contents.value
        return result

    native = Mock()
    native.DwmSetWindowAttribute = Mock(side_effect=set_attribute)
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=native), raising=False)
    monkeypatch.setattr(desktop_style.sys, "platform", "win32")
    monkeypatch.setattr(desktop_style, "QApplication", Mock(platformName=Mock(return_value="windows")))
    monkeypatch.setattr(desktop_window, "winId", lambda: 0x123456789)
    desktop_style.style_title_bar(desktop_window)
    assert attributes == {20: 1, 34: 0x141110, 35: 0x141110, 36: 0xF0EAE8}


def test_windows_app_identity_is_registered(monkeypatch):
    import ctypes
    from wdo_monster import desktop_style

    shell = Mock()
    monkeypatch.setattr(ctypes, "OleDLL", Mock(return_value=shell), raising=False)
    monkeypatch.setattr(desktop_style.sys, "platform", "win32")
    desktop_style.set_app_identity()
    assert shell.SetCurrentProcessExplicitAppUserModelID.call_args.args[0].value == "WDOMonster.Desktop"


@pytest.mark.parametrize("column, expected", [(0, [1, 2, 10]), (1, [10, 1, 2]), (2, [2, 10, 1])])
def test_tables_sort_each_column_without_mixing_rows(desktop_window, column, expected):
    from PySide6.QtCore import Qt

    window = desktop_window
    table = window.history
    rows = [[10, "Alfa", "2.5"], [2, "Zeta", "-12"], [1, "Beta", "10"]]
    window.fill_table(table, rows)
    assert table.isSortingEnabled()
    assert [int(table.item(i, 0).text()) for i in range(3)] == [10, 2, 1]
    for order, ids in [(Qt.SortOrder.AscendingOrder, expected),
                       (Qt.SortOrder.DescendingOrder, expected[::-1])]:
        table.sortItems(column, order)
        assert [int(table.item(i, 0).text()) for i in range(3)] == ids
        window.fill_table(table, rows)
        assert [int(table.item(i, 0).text()) for i in range(3)] == ids
        for i in range(3):
            actual = [table.item(i, j).text() for j in range(3)]
            source = next(row for row in rows if str(row[0]) == actual[0])
            assert actual == list(map(str, source))


def test_table_refresh_keeps_selected_row_and_does_not_trigger_actions(desktop_window):
    from PySide6.QtCore import Qt

    window = desktop_window
    table = window.history
    window.fill_table(table, [[10, "Alfa", "2.5"], [2, "Zeta", "-12"]])
    table.sortItems(0, Qt.SortOrder.AscendingOrder)
    table.setCurrentCell(1, 1)
    assert len(table.selectedIndexes()) == 3
    changed = Mock()
    table.itemSelectionChanged.connect(changed)
    window.fill_table(table, [[1, "Beta", "0"], [10, "Alfa atualizada", "3"], [2, "Zeta", "-12"]])
    assert table.item(table.currentRow(), 0).text() == "10"
    assert table.item(table.currentRow(), 1).text() == "Alfa atualizada"
    assert len(table.selectedIndexes()) == 3
    changed.assert_not_called()


def test_all_tables_toggle_row_selection_and_keep_it_cleared_on_refresh(desktop_window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QTableWidget

    window = desktop_window
    window.show()
    for table in window.findChildren(QTableWidget):
        for page in range(window.tabs.count()):
            if window.tabs.widget(page).isAncestorOf(table):
                window.tabs.setCurrentIndex(page)
                break
        rows = [[row + 1] + ["Teste"] * (table.columnCount() - 1) for row in range(2)]
        window.fill_table(table, rows)
        table.scrollToTop()
        QApplication.processEvents()
        for row, column, selected in [(0, 0, True), (0, 1, False), (1, 0, True), (0, 0, True), (0, 0, False)]:
            requests = window.network.sendCustomRequest.call_count
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton,
                            pos=table.visualItemRect(table.item(row, column)).center())
            assert table.selectionModel().hasSelection() == selected
            if selected:
                assert {index.row() for index in table.selectedIndexes()} == {row}
                assert len(table.selectedIndexes()) == table.columnCount()
            else:
                assert window.network.sendCustomRequest.call_count == requests
        window.fill_table(table, rows)
        assert not table.selectionModel().hasSelection()


def test_strategy_editor_requires_selection_and_locks_after_deselection(desktop_window, strategy_row):
    window = desktop_window
    inputs = (window.name, window.description, window.timeframe, window.risk, window.daily,
              window.stop_atr, window.target_r, window.code)
    assert all(not widget.isEnabled() for widget in inputs)
    window.show_strategies([strategy_row])
    window.strategy_table.selectRow(0)
    assert all(widget.isEnabled() for widget in inputs)
    window.risk.setValue(window.risk.value() + 0.1)
    assert window.save_strategy_button.isEnabled()
    window.strategy_table.clearSelection()
    assert all(not widget.isEnabled() for widget in inputs)
    assert not window.save_strategy_button.isEnabled()
    assert window.loaded_strategy is None
    window.save_version()
    window.network.sendCustomRequest.assert_not_called()
    window.show_strategies([dict(strategy_row, status="approved")])
    assert not window.strategy_table.selectionModel().hasSelection()
    assert all(not widget.isEnabled() for widget in inputs)
    window.strategy_table.selectRow(0)
    assert all(widget.isEnabled() for widget in inputs)
    window.show_strategies([])
    assert all(not widget.isEnabled() for widget in inputs)
    assert window.loaded_strategy is None


def test_double_click_column_boundary_fits_content_and_keeps_width_on_refresh(desktop_window):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    window = desktop_window
    table = window.history
    rows = [["Data e horário completos de um evento de operação", "Evento", "Detalhes"]]
    window.fill_table(table, rows)
    window.tabs.setCurrentIndex(5)
    window.show()
    QApplication.processEvents()
    header = table.horizontalHeader()
    header.resizeSection(0, 100)
    boundary = QPoint(header.sectionViewportPosition(0) + header.sectionSize(0) - 1, header.height() // 2)
    QTest.mouseDClick(header.viewport(), Qt.MouseButton.LeftButton, pos=boundary)
    assert table.columnWidth(0) > 100
    width = table.columnWidth(0)
    window.fill_table(table, rows)
    assert table.columnWidth(0) == width


@pytest.mark.parametrize("connected,running,blocked,tone", [
    (False, False, False, "warning"), (True, False, False, "warning"),
    (True, True, False, "success"), (True, False, True, "warning"),
])
def test_operation_indicators_show_state_and_risk(desktop_window, connected, running, blocked, tone):
    window = desktop_window
    window.show_state(dict(connected=connected, running=running, catching_up=False, positions=[],
                           account=dict(login=123, equity="10000"), day=dict(e0="9500", blocked=blocked)))
    assert window.operation_status.property("stateTone") == tone
    assert window.operation_status.text() == ("Operação: aguardando conexão" if not connected
                                             else "Operação: Operando" if running else "Operação: Entradas pausadas")
    assert window.operation_fields["mt5"].text() == f"Status MT5: {'Conectado' if connected else 'Desconectado'}"
    assert window.operation_fields["account"].text() == "Conta DEMO: 123"
    assert window.operation_fields["capital"].text() == "Capital inicial do dia: R$ 9.500,00"
    assert window.operation_fields["blocked"].property("stateTone") == ("error" if blocked else "success")


@pytest.mark.parametrize("capital, expected", [(None, "—"), ("30000", "R$ 30.000,00"),
                                               ("-1234.56", "R$ -1.234,56"), ("0", "R$ 0,00")])
def test_operation_capital_format(desktop_window, capital, expected):
    desktop_window.show_state(dict(connected=False, running=False, catching_up=False, positions=[],
                                   day=dict(e0=capital)))
    assert desktop_window.operation_fields["capital"].text() == f"Capital inicial do dia: {expected}"


def test_initial_setup_status_and_retry_are_visible(desktop_window):
    desktop_window.request = Mock()
    state = dict(connected=True, running=False, catching_up=False, positions=[])
    desktop_window.show_state(dict(state, initial_setup=dict(status="running", message="Etapa 2/5 — Coletando")))
    assert "Etapa 2/5" in desktop_window.setup_status.text()
    assert not desktop_window.setup_status.isHidden()
    assert desktop_window.setup_retry.isHidden()
    desktop_window.show_state(dict(state, initial_setup=dict(status="failed", message="Histórico indisponível")))
    assert not desktop_window.setup_status.isHidden()
    assert not desktop_window.setup_retry.isHidden()
    desktop_window.show_state(dict(state, initial_setup=dict(status="completed", message="Concluído")))
    assert desktop_window.setup_status.isHidden()
    assert desktop_window.setup_retry.isHidden()
    assert desktop_window.request.call_count == 2


def test_operation_activity_and_ai_costs_are_visible(desktop_window):
    window = desktop_window
    window.show_operations([dict(at="2026-11-04T15:55:01+00:00", exit_at="2026-11-04T16:40:00+00:00", strategy_id=2,
        strategy_name="Reversão", symbol="WDOZ26", status="Finalizada", side="1",
        volume="1", price="5517", exit_price="5503", profit="140", reason="Alvo", ticket="123"),
        dict(at="2026-11-04T16:40:00+00:00", exit_at=None, strategy_id=2, strategy_name="Reversão",
        symbol="WDOZ26", status="blocked", side="sell", volume=None, price=None,
        exit_price=None, profit=None, reason="Spread acima do limite", ticket="456")])
    assert window.operations.rowCount() == 2
    assert window.operations.item(0, 0).text() == "04/11/2026 12:55:01"
    assert window.operations.item(0, 1).text() == "04/11/2026 13:40:00"
    assert window.operations.item(0, 2).text() == "2 · Reversão"
    assert window.operations.item(0, 5).text() == "Venda"
    assert window.operations.item(0, 8).text() == "5503"
    assert window.operations.item(0, 9).text() == "R$ 140,00"
    assert window.operations.item(1, 4).text() == "Recusada pelo CORE"
    assert "Spread" in window.operations.item(1, 10).text()
    assert set(window.metrics) == {"equity", "symbol", "strategy", "positions"}
    window.show_analyses([dict(created_at="2026-11-04", kind="switch", status="completed",
        output={}, error=None, estimated_cost_usd="0.000132"),
        dict(created_at="2026-11-03", kind="expert", status="completed", output={}, error=None)])
    assert window.ai_table.item(0, 3).text() == "US$ 0.000132"
    assert window.ai_table.item(1, 3).text() == "Não disponível"


def test_technical_block_is_not_shown_as_manual_pause(desktop_window):
    desktop_window.show_state(dict(connected=True, running=True, catching_up=False, positions=[],
                                   blocked_reason="Envio incerto; aguardando reconciliação no MT5"))
    assert "Habilitado" in desktop_window.operation_status.text()
    assert "Envio incerto" in desktop_window.operation_status.text()
    assert "pausadas" not in desktop_window.operation_status.text()
    assert desktop_window.operation_status.property("stateTone") == "warning"


@pytest.mark.parametrize("equity, expected", [(1000000.0, "R$ 1.000.000,00"),
                                              ("1000000.00", "R$ 1.000.000,00"),
                                              ("-1234.56", "R$ -1.234,56"), (0, "R$ 0,00"), (None, "—")])
def test_equity_is_displayed_in_brl(desktop_window, equity, expected):
    desktop_window.show_state(dict(connected=True, running=False, catching_up=False, positions=[],
                                   account=dict(login=123, equity=equity)))
    assert desktop_window.metrics["equity"].text() == expected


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
        assert not hasattr(window, "account_id")
        assert window.connected_account == 456
        window.calendar_confirm.setChecked(True)
        window.save_settings()
        assert request.call_args.args[:2] == ("PUT", "/settings")
        assert request.call_args.args[2]["confirmed_account"] == 456
        # Polling must keep the detected account even before settings are saved.
        window.show_state(state)
        assert window.connected_account == 456
    finally:
        window.close()
        app.quit()


@pytest.mark.parametrize("saved_account", [None, 123])
def test_settings_preserve_api_holidays_and_require_an_identified_account(desktop_window, saved_account):
    from wdo_monster.models import Settings

    window = desktop_window
    window.request = Mock()
    settings = Settings(confirmed_account=saved_account, holidays=["2026-12-25"]).model_dump(mode="json")
    window.show_settings(settings)
    window.calendar_confirm.setChecked(True)
    window.save_settings()
    if saved_account is None:
        window.request.assert_not_called()
        assert "Conecte o MT5" in window.feedback.text()
    else:
        assert window.request.call_args.args[:2] == ("PUT", "/settings")
        payload = window.request.call_args.args[2]
        assert payload["confirmed_account"] == saved_account
        assert payload["holidays"] == ["2026-12-25"]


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
