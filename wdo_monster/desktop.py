import json
import subprocess
import sys
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from PySide6.QtCore import QDateTime, QEvent, QItemSelectionModel, QSize, QTimer, QUrl, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPalette
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWebSockets import QWebSocket
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QStyleOptionButton,
    QStylePainter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .models import SP
from .desktop_style import STYLE, PythonHighlighter, set_app_identity, style_title_bar


def brl(value):
    return "R$ " + format(Decimal(str(value)), ",.2f").translate(str.maketrans(",.", ".,")) if value is not None else "—"


class NoticeButton(QPushButton):
    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setMaximumWidth(620)
        self.setFixedHeight(40)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Clique para abrir a mensagem completa")
        self.setAccessibleDescription("Abrir a mensagem completa em uma janela")
        self.clicked.connect(self.show_details)
        self.dismiss_timer = QTimer(self)
        self.dismiss_timer.setSingleShot(True)
        self.dismiss_timer.setInterval(4000)
        self.dismiss_timer.timeout.connect(self.hide)

    def sizeHint(self):
        return QSize(620, 40)

    def minimumSizeHint(self):
        return QSize(0, 40)

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        contents = self.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, self)
        option.text = self.fontMetrics().elidedText(
            " ".join(self.text().split()), Qt.TextElideMode.ElideRight, contents.width()
        ).replace("&", "&&")
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)

    def show_details(self):
        dialog = QDialog(self.window())
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle("Detalhes da mensagem")
        dialog.resize(660, 340)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(16)
        heading = QLabel("Mensagem completa")
        heading.setObjectName("sectionTitle")
        layout.addWidget(heading)
        message = QPlainTextEdit(self.text())
        message.setReadOnly(True)
        layout.addWidget(message)
        close = QPushButton("Fechar")
        close.setDefault(True)
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
        style_title_bar(dialog)
        dialog.open()


class Table(QTableWidget):
    def selectionCommand(self, index, event=None):
        if (event is not None and event.type() == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.LeftButton
                and self.selectionModel().isRowSelected(index.row(), index.parent())):
            return QItemSelectionModel.SelectionFlag.Deselect | QItemSelectionModel.SelectionFlag.Rows
        return super().selectionCommand(index, event)


class TableItem(QTableWidgetItem):
    def sort_key(self):
        value = self.data(Qt.ItemDataRole.UserRole)
        if value is not None:
            return 0, value
        try:
            number = Decimal(self.text())
            if number.is_finite():
                return 0, number
        except InvalidOperation:
            pass
        return 1, self.text().casefold()

    def __lt__(self, other):
        return self.sort_key() < other.sort_key()


class Window(QMainWindow):
    def __init__(self, env):
        super().__init__()
        self.env = env
        self.base = f"http://127.0.0.1:{env.port}"
        self.token = env.api_token.get_secret_value()
        self.network = QNetworkAccessManager(self)
        self.strategies, self.results, self.settings = [], [], {}
        self.discovered_symbols, self.stored_contracts = [], []
        self.connected_account = None
        self.loaded_strategy = None
        self.action_button = None
        self.busy_buttons = {}
        self.pending_jobs = {}
        self.pending_requests = 0
        self.animation_frame = 0
        self.setWindowTitle("WDO Monster · Conta demo")
        self.setWindowIcon(QIcon(str(Path(__file__).parent / "assets" / "wdo-monster.ico")))
        palette = QPalette()
        for role, color in {"Window": "#101114", "WindowText": "#e8eaf0", "Base": "#121419",
                            "AlternateBase": "#20232b", "Text": "#e8eaf0", "Button": "#252832",
                            "ButtonText": "#e8eaf0", "Highlight": "#66551a", "HighlightedText": "#ffffff",
                            "ToolTipBase": "#262932", "ToolTipText": "#fafafa", "PlaceholderText": "#a6adbc",
                            "Link": "#facc15"}.items():
            palette.setColor(getattr(QPalette.ColorRole, role), QColor(color))
        self.setPalette(palette)
        if "Roboto" not in QFontDatabase.families():
            QFontDatabase.addApplicationFont(str(Path(__file__).parent / "assets" / "Roboto.ttf"))
        self.setFont(QFont("Roboto", 10))
        self.resize(1320, 900)
        self.setStyleSheet(STYLE)
        root = QWidget()
        root.setObjectName("root")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(12)
        header = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(36, 36))
        header.addWidget(logo)
        title = QLabel("WDO Monster  /  Demo")
        title.setObjectName("title")
        header.addWidget(title)
        header.addStretch()
        notices = QVBoxLayout()
        notices.setSpacing(6)
        header.addLayout(notices)
        layout.addLayout(header)
        self.notice = NoticeButton("Conectando ao backend local…")
        self.notice.setObjectName("notice")
        self.set_notice("Conectando ao backend local…", "info")
        notices.addWidget(self.notice)
        self.feedback = NoticeButton()
        self.feedback.setObjectName("feedback")
        self.feedback.hide()
        notices.addWidget(self.feedback)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.setCentralWidget(root)
        self._operation_tab()
        self._strategy_tab()
        self._backtest_tab()
        self._expert_tab()
        self._settings_tab()
        self._history_tab()
        for signal in [self.name.textChanged, self.description.textChanged, self.code.textChanged,
                       self.timeframe.currentTextChanged, self.risk.valueChanged,
                       self.daily.valueChanged, self.stop_atr.valueChanged,
                       self.target_r.valueChanged]:
            signal.connect(self.update_action_buttons)
        self.update_action_buttons()
        self.socket = QWebSocket()
        self.socket.textMessageReceived.connect(self._event)
        self.socket.disconnected.connect(
            lambda: self.set_notice("Backend desconectado. O estado da operação é desconhecido.", "error")
        )
        self.animation = QTimer(self)
        self.animation.timeout.connect(self.animate_loading)
        self.animation.start(120)
        QTimer.singleShot(100, self.refresh)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(8000)

    def showEvent(self, event):
        super().showEvent(event)
        style_title_bar(self)

    def set_notice(self, text, tone="info", feedback=False):
        label = self.feedback if feedback else self.notice
        message = f"{dict(info='Em andamento', success='Sucesso', warning='Atenção', error='Erro')[tone]}  ·  {text}"
        if not feedback and label.text() == message and label.property("tone") == tone:
            return
        label.setText(message)
        label.setProperty("tone", tone)
        label.style().unpolish(label)
        label.style().polish(label)
        label.show()
        label.dismiss_timer.start()

    def animate_loading(self):
        self.animation_frame += 1
        for button, label in self.busy_buttons.items():
            button.setText(f"{'◐◓◑◒'[self.animation_frame % 4]}  {label}…")
        self.progress.setVisible(bool(self.pending_requests or self.pending_jobs))

    def finish_button(self, button):
        if button in self.busy_buttons:
            button.setText(self.busy_buttons.pop(button))
            button.setEnabled(True)
            self.update_action_buttons()

    def strategy_values(self):
        return (self.name.text(), self.description.text(), self.code.toPlainText(),
                self.timeframe.currentText(), self.risk.value(), self.daily.value(),
                self.stop_atr.value(), self.target_r.value())

    def update_action_buttons(self):
        selected = bool(self.selected(self.strategy_table))
        self.strategy_backtest_button.setEnabled(selected)
        for widget in (self.name, self.description, self.timeframe, self.risk, self.daily,
                       self.stop_atr, self.target_r, self.code):
            widget.setEnabled(selected)
        self.expert_backtest_button.setEnabled(bool(self.selected(self.expert_table)))
        self.save_strategy_button.setEnabled(
            selected and self.strategy_values() != self.strategy_baseline
            and self.save_strategy_button not in self.busy_buttons
        )
        row = self.selected(self.expert_table)
        reviewable = bool(row and row["status"] not in ("approved", "rejected"))
        reviewing = any(button in self.busy_buttons for button in (self.approve_button, self.reject_button))
        for button in (self.approve_button, self.reject_button):
            button.setEnabled(reviewable and not reviewing)

    def track_jobs(self, path, rows):
        for row in rows:
            key = (path, str(row["id"]))
            if key not in self.pending_jobs or row["status"] not in ("completed", "failed"):
                continue
            button = self.pending_jobs.pop(key)
            label = self.busy_buttons.get(button, "Tarefa")
            self.finish_button(button)
            failed = row["status"] == "failed"
            message = f"{label}: {row.get('error') or 'falha na execução.'}" if failed else f"{label}: concluído."
            self.set_notice(message, "error" if failed else "success", feedback=True)

    def request(self, method, path, payload=None, callback=None, quiet=False):
        button = self.action_button if not quiet else None
        if button is not None:
            if button in self.busy_buttons:
                return
            self.busy_buttons[button] = button.text()
            button.setEnabled(False)
            self.update_action_buttons()
            self.set_notice(f"{button.text()}: enviando solicitação…", feedback=True)
        if not quiet:
            self.pending_requests += 1
        self.animate_loading()
        request = QNetworkRequest(QUrl(self.base + path))
        request.setRawHeader(b"Authorization", ("Bearer " + self.token).encode())
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        request.setTransferTimeout(15000)
        reply = self.network.sendCustomRequest(
            request, method.encode(), json.dumps(payload).encode() if payload is not None else b""
        )

        def finished():
            raw = bytes(reply.readAll()).decode("utf-8", errors="replace")
            try:
                data = json.loads(raw) if raw else {}
            except ValueError:
                data = {"detail": raw}
            if not quiet:
                self.pending_requests -= 1
            try:
                if reply.error() != QNetworkReply.NetworkError.NoError:
                    detail = data.get("detail") if isinstance(data, dict) else None
                    if isinstance(detail, list):
                        detail = "\n".join(f"{' / '.join(map(str, e.get('loc', [])))}: {e.get('msg', '')}" for e in detail)
                    message = str(detail or reply.errorString())
                    self.set_notice(message, "error", feedback=not quiet)
                else:
                    job_path = "/ai" if path.startswith("/ai/") else path
                    if method == "POST" and job_path in ("/backtests", "/collections", "/ai") and data.get("id"):
                        self.pending_jobs[(job_path, str(data["id"]))] = button
                        self.set_notice("Tarefa em execução. Acompanhe os resultados nas tabelas.", feedback=True)
                    elif not quiet and button:
                        self.set_notice(f"{self.busy_buttons[button]}: concluído.", "success", feedback=True)
                    if method == "GET" and path in ("/backtests", "/collections", "/ai"):
                        self.track_jobs(path, data)
                    if callback:
                        callback(data)
            finally:
                if button not in self.pending_jobs.values():
                    self.finish_button(button)
                self.animate_loading()
                reply.deleteLater()

        reply.finished.connect(finished)

    def page(self, name):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setObjectName("page")
        widget = QWidget()
        widget.setObjectName("pageContent")
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(4, 12, 10, 10)
        layout.setSpacing(12)
        title = QLabel(name)
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        scroll.setWidget(widget)
        self.tabs.addTab(scroll, name)
        return widget, layout

    def card(self, layout, title):
        frame = QFrame()
        frame.setObjectName("card")
        content = QVBoxLayout(frame)
        content.setContentsMargins(14, 12, 14, 12)
        content.setSpacing(10)
        heading = QLabel(title)
        heading.setObjectName("sectionTitle")
        content.addWidget(heading)
        content.addSpacing(6)
        layout.addWidget(frame)
        return content

    def fields(self, layout, fields):
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(10)
        for index, (text, widget) in enumerate(fields):
            row, column = divmod(index, 2)
            label = QLabel(text)
            label.setBuddy(widget)
            widget.setMaximumWidth(360)
            grid.addWidget(label, row * 2, column)
            grid.addWidget(widget, row * 2 + 1, column)
        layout.addLayout(grid)

    def button(self, label, callback, layout, role=None):
        button = QPushButton(label)
        button.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        if role:
            button.setProperty("role", role)

        def clicked():
            self.action_button = button
            try:
                callback()
            finally:
                self.action_button = None

        button.clicked.connect(clicked)
        layout.addWidget(button)
        return button

    def table(self, headers, layout, title):
        content = self.card(layout, title)
        table = Table(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setMinimumHeight(150)
        table.setWordWrap(False)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(30)
        table.verticalHeader().setMinimumSectionSize(28)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table.horizontalHeader().setDefaultSectionSize(150)
        table.horizontalHeader().setStretchLastSection(True)
        table.horizontalHeader().sectionHandleDoubleClicked.connect(table.resizeColumnToContents)
        table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        table.setSortingEnabled(True)
        shell = QFrame()
        shell.setObjectName("tableShell")
        shell_layout = QVBoxLayout(shell)
        shell_layout.setContentsMargins(6, 6, 6, 6)
        shell_layout.addWidget(table)
        content.addWidget(shell)
        return table

    def fill_table(self, table, rows):
        selected = table.item(table.currentRow(), 0)
        selected_id = selected.text() if selected and table.selectionModel().hasSelection() else None
        blocked = table.blockSignals(True)
        sorting = table.isSortingEnabled()
        table.setSortingEnabled(False)
        try:
            table.setRowCount(len(rows))
            for i, row in enumerate(rows):
                for j, value in enumerate(row):
                    item = TableItem(str(value))
                    item.setToolTip(str(value))
                    color = {"completed": "#86efac", "approved": "#86efac", "failed": "#fda4af",
                             "rejected": "#fda4af", "running": "#fde047", "queued": "#fdba74",
                             "pending": "#fdba74"}.get(str(value))
                    if color:
                        item.setForeground(QColor(color))
                    table.setItem(i, j, item)
        finally:
            table.setSortingEnabled(sorting)
            table.clearSelection()
            table.setCurrentCell(-1, -1)
            if selected_id is not None:
                for row in range(table.rowCount()):
                    if table.item(row, 0) and table.item(row, 0).text() == selected_id:
                        table.setCurrentCell(row, 0)
                        break
            table.blockSignals(blocked)

    def _operation_tab(self):
        _, layout = self.page("Operação")
        metrics = QHBoxLayout()
        self.metrics = {}
        for key, label in [("equity", "Patrimônio"), ("symbol", "Contrato"),
                           ("strategy", "Estratégia ativa"), ("positions", "Posições abertas")]:
            content = self.card(metrics, label)
            value = QLabel("—")
            value.setObjectName("metric")
            content.addWidget(value)
            self.metrics[key] = value
        controls = self.card(layout, "Controle da operação")
        actions = QHBoxLayout()
        controls.addLayout(actions)
        for text, route in [
            ("Conectar MT5", "/connect"),
            ("Iniciar", "/start"),
            ("Pausar entradas", "/pause"),
            ("Zerar e pausar", "/flatten"),
            ("Desligar motor", "/shutdown"),
        ]:
            self.button(
                text,
                lambda checked=False, path=route: self.request(
                    "POST", path, callback=lambda _: self.refresh()
                ),
                actions,
                role="secondary",
            )
        self.button(
            "Analisar agora",
            lambda: self.request("POST", "/ai/switch", callback=lambda _: self.refresh()),
            actions,
            role="secondary",
        )
        actions.addStretch()
        details = QVBoxLayout()
        details.setSpacing(6)
        controls.addLayout(details)
        self.operation_fields = {}
        for key, title in [("mt5", "Status MT5"), ("account", "Conta DEMO"), ("capital", "Capital inicial do dia"),
                           ("blocked", "Bloqueio global")]:
            value = QLabel(f"{title}: —")
            value.setObjectName("operationValue")
            value.setTextFormat(Qt.TextFormat.PlainText)
            details.addWidget(value)
            self.operation_fields[key] = value
        self.operation_status = QLabel("Operação: aguardando conexão")
        self.operation_status.setWordWrap(True)
        self.operation_status.setObjectName("operationValue")
        details.addWidget(self.operation_status)
        self.collection_status = QLabel("Coleta: aguardando conexão")
        self.collection_status.setWordWrap(True)
        details.addWidget(self.collection_status)
        self.collection_progress = QProgressBar()
        self.collection_progress.setAccessibleName("Progresso da coleta retroativa")
        self.collection_progress.hide()
        details.addWidget(self.collection_progress)
        self.setup_status = QLabel()
        self.setup_phase = None
        self.setup_status.setWordWrap(True)
        details.addWidget(self.setup_status)
        self.setup_retry = self.button(
            "Retomar preparação inicial",
            lambda: self.request("POST", "/setup", callback=lambda _: self.refresh()),
            details, role="secondary",
        )
        self.setup_retry.hide()
        layout.addLayout(metrics)
        self.positions = self.table(
            ["Ticket", "Contrato", "Direção", "Volume", "Entrada", "Stop", "Alvo", "Resultado"], layout,
            "Posições abertas"
        )
        self.positions.setMaximumHeight(190)
        self.operations = self.table(
            ["Entrada em", "Saída em", "Estratégia", "Contrato", "Status", "Direção", "Volume",
             "Preço de entrada", "Preço de saída", "Resultado", "Motivo / posição"],
            layout, "Operações finalizadas"
        )

    def _strategy_tab(self):
        _, layout = self.page("Estratégias")
        self.strategy_table = self.table(
            ["ID", "Nome", "Versão", "Status", "Risco %", "Limite diário %"], layout,
            "Catálogo de estratégias"
        )
        self.strategy_table.itemSelectionChanged.connect(self.select_strategy)
        self.strategy_table.setMaximumHeight(180)
        editors = QHBoxLayout()
        layout.addLayout(editors)
        editor = self.card(editors, "Parâmetros da estratégia")
        self.name = QLineEdit()
        self.description = QLineEdit()
        self.timeframe = QComboBox()
        self.timeframe.addItems(["1", "5"])
        self.risk = self.decimal(0.01, 5, 0.15)
        self.daily = self.decimal(0.01, 5, 0.75)
        self.stop_atr = self.decimal(0.01, 100, 1.5)
        self.target_r = self.decimal(0.01, 100, 2)
        self.fields(editor, [
            ("Nome", self.name),
            ("Descrição", self.description),
            ("Candles (min)", self.timeframe),
            ("Risco por operação (%)", self.risk),
            ("Perda diária (%)", self.daily),
            ("Stop ATR", self.stop_atr),
            ("Alvo R", self.target_r),
        ])
        code_card = self.card(editors, "Código Python")
        self.code = QPlainTextEdit()
        self.code.setObjectName("code")
        self.code.setMinimumHeight(220)
        self.code.setFont(QFont("Consolas", 10))
        self.code.document().setDefaultFont(QFont("Consolas", 10))
        self.code.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.code_highlighter = PythonHighlighter(self.code.document())
        self.code.setPlaceholderText("def on_bar(context, state, params):\n    return {'side': 'none'}")
        code_card.addWidget(self.code)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.save_strategy_button = self.button("Salvar como nova versão pendente", self.save_version, row)
        self.strategy_baseline = self.strategy_values()
        self.strategy_backtest_button = self.button("Usar no backtest", self.use_backtest, row)
        row.addStretch()

    @staticmethod
    def decimal(low, high, value):
        widget = QDoubleSpinBox()
        widget.setRange(low, high)
        widget.setDecimals(2)
        widget.setValue(value)
        return widget

    def _backtest_tab(self):
        _, layout = self.page("Backtest")
        panels = QHBoxLayout()
        layout.addLayout(panels)
        setup = self.card(panels, "Simular uma estratégia")
        self.bt_strategy, self.bt_symbol = QComboBox(), QComboBox()
        self.bt_symbol.setEditable(True)
        now = datetime.now(SP)
        day = now.date() - timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
        self.bt_start, self.bt_end = QDateTimeEdit(), QDateTimeEdit()
        for widget, hour, minute in [(self.bt_start, 9, 0), (self.bt_end, 17, 5)]:
            widget.setDisplayFormat("dd/MM/yyyy HH:mm")
            widget.setCalendarPopup(True)
            widget.setDateTime(QDateTime(day.year, day.month, day.day, hour, minute, 0))
        self.bt_capital = self.decimal(1, 1e12, 10000)
        self.bt_slippage = self.decimal(0, 100, 1)
        self.bt_validation = self.decimal(1, 99, 30)
        self.fields(setup, [
            ("Estratégia / versão", self.bt_strategy),
            ("Contrato histórico", self.bt_symbol),
            ("Início (São Paulo)", self.bt_start),
            ("Fim (São Paulo)", self.bt_end),
            ("Capital inicial", self.bt_capital),
            ("Slippage (ticks)", self.bt_slippage),
            ("Parcela de validação (%)", self.bt_validation),
        ])
        actions = QHBoxLayout()
        setup.addLayout(actions)
        self.button("Coletar período", self.collect_history, actions, role="secondary")
        self.button("Executar backtest", self.run_backtest, actions)
        actions.addStretch()
        self.bt_table = self.table(["ID", "Estratégia", "Status", "Resultado", "Drawdown", "Erro"], layout,
                                   "Execuções de backtest")
        self.bt_table.setMaximumHeight(180)
        self.bt_table.itemSelectionChanged.connect(self.select_backtest)
        report = self.card(panels, "Relatório da simulação")
        self.bt_report = QLabel("Selecione uma execução para ver os resultados.")
        self.bt_report.setTextFormat(Qt.TextFormat.PlainText)
        self.bt_report.setWordWrap(True)
        report.addWidget(self.bt_report)
        grid = QGridLayout()
        report.addLayout(grid)
        self.bt_metrics = {}
        for i, (key, title) in enumerate([
            ("profit", "Resultado sem taxas"), ("final_capital", "Capital final"),
            ("max_drawdown", "Drawdown máximo"), ("trades", "Operações"),
            ("win_rate", "Taxa de acerto"), ("expectancy", "Expectativa por operação"),
        ]):
            row, column = divmod(i, 2)
            grid.addWidget(QLabel(title), row * 2, column)
            value = QLabel("—")
            value.setObjectName("metric")
            grid.addWidget(value, row * 2 + 1, column)
            self.bt_metrics[key] = value
        self.bt_details = QLabel()
        self.bt_details.setObjectName("muted")
        self.bt_details.setTextFormat(Qt.TextFormat.PlainText)
        self.bt_details.setWordWrap(True)
        report.addWidget(self.bt_details)
        self.bt_trades = self.table(
            ["Nº", "Entrada (São Paulo)", "Saída (São Paulo)", "Direção", "Contratos", "Preço entrada",
             "Stop", "Alvo", "Preço saída", "Resultado sem taxas", "Motivo da saída", "Amostra"],
            layout, "Operações da simulação",
        )
        self.bt_trades.setMinimumHeight(260)
        for column in (1, 2, 9, 10):
            self.bt_trades.setColumnWidth(column, 190)
        self.bt_segments = self.table(["Amostra", "Operações", "Resultado sem taxas"], layout,
                                      "Desenvolvimento e validação")
        self.bt_segments.setFixedHeight(150)

    def _expert_tab(self):
        _, layout = self.page("Expert")
        self.button(
            "Solicitar nova proposta",
            lambda: self.request("POST", "/ai/expert", callback=lambda _: self.refresh()),
            layout,
        )
        self.expert_table = self.table(["ID", "Estratégia", "Versão", "Status", "Origem"], layout,
                                       "Versões para revisão")
        self.expert_table.itemSelectionChanged.connect(self.select_expert)
        self.expert_details = QPlainTextEdit()
        self.expert_details.setReadOnly(True)
        self.expert_details.setFont(QFont("Consolas", 10))
        self.expert_details.setMinimumHeight(160)
        panels = QHBoxLayout()
        layout.addLayout(panels)
        self.card(panels, "Proposta e resultados").addWidget(self.expert_details)
        self.expert_code = QPlainTextEdit()
        self.expert_code.setObjectName("code")
        self.expert_code.setFont(QFont("Consolas", 10))
        self.expert_code.document().setDefaultFont(QFont("Consolas", 10))
        self.expert_code.setReadOnly(True)
        self.expert_code.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.expert_code.setMinimumHeight(240)
        self.expert_highlighter = PythonHighlighter(self.expert_code.document())
        self.card(panels, "Código Python da proposta").addWidget(self.expert_code)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.expert_backtest_button = self.button("Rodar backtest normal", self.expert_backtest, row)
        self.approve_button = self.button("Aprovar versão selecionada", lambda: self.review(True), row)
        self.reject_button = self.button("Rejeitar versão selecionada", lambda: self.review(False), row, role="danger")
        row.addStretch()

    def _settings_tab(self):
        _, layout = self.page("Configurações")
        panels = QHBoxLayout()
        layout.addLayout(panels)
        account_card = self.card(panels, "Contrato e limites de risco")
        self.symbol = QComboBox()
        self.global_daily = self.decimal(0.01, 5, 5)
        self.global_cap = QSpinBox()
        self.global_cap.setRange(1, 100)
        self.global_cap.setValue(4)
        self.spread = self.decimal(0.01, 100, 2)
        self.calendar_until = QDateEdit()
        self.calendar_until.setCalendarPopup(True)
        self.calendar_until.setDate(datetime.now(SP).date())
        self.calendar_confirm = QCheckBox("Revisei os horários especiais da B3 para o período informado")
        self.fields(account_card, [
            ("Contrato WDO", self.symbol),
            ("Perda global diária (%)", self.global_daily),
            ("Quantidade de contratos por operação", self.global_cap),
            ("Spread máximo (ticks)", self.spread),
            ("Calendário revisado até", self.calendar_until),
        ])
        self.button(
            "Buscar contratos no MT5",
            lambda: self.request("GET", "/symbols", callback=self.load_symbols),
            account_card,
        )
        account_card.addStretch()
        layout.addStretch()
        layout = self.card(panels, "Calendário de negociação")
        layout.addWidget(
            QLabel("Sessões especiais · YYYY-MM-DD HH:MM HH:MM · uma linha por data, com abertura e fechamento.")
        )
        self.sessions = QPlainTextEdit()
        self.sessions.setMaximumHeight(100)
        layout.addWidget(self.sessions)
        layout.addWidget(self.calendar_confirm)
        self.button("Salvar configurações", self.save_settings, layout)
        layout.addStretch()

    def _history_tab(self):
        _, layout = self.page("Histórico")
        self.history = self.table(["Data", "Evento", "Detalhes"], layout,
                                  "Eventos da operação")
        analyses = QHBoxLayout()
        layout.addLayout(analyses)
        self.ai_table = self.table(["Data", "Análise", "Status", "Custo estimado · US$", "Resultado / erro"], analyses,
                                   "Análises de inteligência artificial")
        self.ai_table.setToolTip("Estimativa por tokens e preços Standard de 04/11/2026; não é a cobrança oficial. "
                                 "Análises antigas e falhas sem consumo informado aparecem como Não disponível.")
        self.collection_table = self.table(["Data", "Coleta histórica", "Status", "Resultado / erro"], analyses,
                                           "Coletas de dados históricos")

    def refresh(self):
        self.request("GET", "/state", callback=self.show_state, quiet=True)
        self.request("GET", "/strategies", callback=self.show_strategies, quiet=True)
        self.request("GET", "/backtests", callback=self.show_backtests, quiet=True)
        self.request("GET", "/contracts", callback=self.show_contracts, quiet=True)
        self.request("GET", "/operations", callback=self.show_operations, quiet=True)
        self.request(
            "GET",
            "/collections",
            callback=lambda rows: self.fill_table(
                self.collection_table,
                [
                    [
                        r["created_at"],
                        r["request"]["symbol"],
                        r["status"],
                        json.dumps(r["result"] or r["error"], ensure_ascii=False),
                    ]
                    for r in rows
                ],
            ),
            quiet=True,
        )
        self.request(
            "GET",
            "/events",
            callback=lambda rows: self.fill_table(
                self.history, [[r["at"], r["kind"], json.dumps(r["data"], ensure_ascii=False)] for r in rows]
            ),
            quiet=True,
        )
        self.request(
            "GET",
            "/ai",
            callback=self.show_analyses,
            quiet=True,
        )
        if not self.settings:
            self.request("GET", "/settings", callback=self.show_settings, quiet=True)
        if self.socket.state().value == 0:
            request = QNetworkRequest(QUrl(self.base.replace("http:", "ws:") + "/events/ws"))
            request.setRawHeader(b"Authorization", ("Bearer " + self.token).encode())
            self.socket.open(request)

    def _event(self, message):
        self.show_state(json.loads(message)["state"])

    def show_operations(self, rows):
        statuses = {"rejected": "Recusada", "blocked": "Recusada pelo CORE"}
        sorting = self.operations.isSortingEnabled()
        self.operations.setSortingEnabled(False)
        self.fill_table(self.operations, [
            [datetime.fromisoformat(r["at"]).astimezone(SP).strftime("%d/%m/%Y %H:%M:%S"),
             datetime.fromisoformat(r["exit_at"]).astimezone(SP).strftime("%d/%m/%Y %H:%M:%S")
             if r["exit_at"] else "—",
             f"{r['strategy_id']} · {r['strategy_name']}" if r["strategy_id"] else "Não identificada",
             r["symbol"] or "—", statuses.get(r["status"], r["status"]),
             {"0": "Compra", "1": "Venda", "buy": "Compra", "sell": "Venda"}.get(r["side"], "—"),
             r["volume"] or "—", r["price"] or "—", r["exit_price"] or "—", brl(r["profit"]),
             f"{r['reason']} · {r['ticket']}"] for r in rows
        ])
        for index, row in enumerate(rows):
            self.operations.item(index, 0).setData(Qt.ItemDataRole.UserRole,
                                                  datetime.fromisoformat(row["at"]).timestamp())
            if row["exit_at"]:
                self.operations.item(index, 1).setData(Qt.ItemDataRole.UserRole,
                                                      datetime.fromisoformat(row["exit_at"]).timestamp())
            for column, key in [(6, "volume"), (7, "price"), (8, "exit_price"), (9, "profit")]:
                if row[key] is not None:
                    self.operations.item(index, column).setData(Qt.ItemDataRole.UserRole, Decimal(str(row[key])))
        self.operations.setSortingEnabled(sorting)

    def show_analyses(self, rows):
        sorting = self.ai_table.isSortingEnabled()
        self.ai_table.setSortingEnabled(False)
        self.fill_table(self.ai_table, [
            [r["created_at"], r["kind"], r["status"],
             f"US$ {Decimal(str(r['estimated_cost_usd'])):.6f}" if r.get("estimated_cost_usd") is not None
             else "Não disponível", json.dumps(r["output"] or r["error"], ensure_ascii=False)] for r in rows
        ])
        for index, row in enumerate(rows):
            if row.get("estimated_cost_usd") is not None:
                self.ai_table.item(index, 3).setData(Qt.ItemDataRole.UserRole, Decimal(str(row["estimated_cost_usd"])))
        self.ai_table.setSortingEnabled(sorting)

    def show_state(self, state):
        setup = state.get("initial_setup") or {}
        self.setup_status.setText(setup.get("message", ""))
        self.setup_status.setVisible(bool(setup) and setup.get("status") != "completed")
        self.setup_retry.setVisible(setup.get("status") == "failed")
        if setup.get("status") != self.setup_phase:
            self.setup_phase = setup.get("status")
            if self.setup_phase in ("completed", "failed"):
                self.request("GET", "/settings", callback=self.show_settings, quiet=True)
        account = state.get("account") or {}
        self.connected_account = account.get("login") if state["connected"] else None
        day = state.get("day") or {}
        mode = "Operando" if state["running"] else "Entradas pausadas"
        if state["running"] and state.get("blocked_reason"):
            mode = "Habilitado · entradas bloqueadas: " + state["blocked_reason"]
        error = state.get("error")
        connected = state["connected"]
        collection = state.get("collection") or {}
        catching_up = state["catching_up"]
        self.collection_progress.setVisible(catching_up)
        if collection:
            self.collection_progress.setRange(0, 100)
            self.collection_progress.setValue(collection["percent"])
            cursor = datetime.fromtimestamp(collection["cursor_msc"] / 1000, SP)
            target = datetime.fromtimestamp(collection["target_msc"] / 1000, SP)
            text = (f"Coleta retroativa: {collection['percent']}% · "
                    f"Recuperado até {cursor:%d/%m/%Y %H:%M:%S} · "
                    f"Atualizando até {target:%d/%m/%Y %H:%M:%S} (São Paulo). "
                    "Novas entradas aguardam a conclusão." if catching_up else
                    f"Coleta atualizada até {cursor:%d/%m/%Y %H:%M:%S} (São Paulo).")
        else:
            self.collection_progress.setRange(0, 0)
            text = "Coleta retroativa: preparando recuperação dos dados…" if catching_up else "Coleta: aguardando dados"
        if not connected:
            text = "Coleta pausada · MT5 desconectado. " + text
        self.collection_status.setText(text)
        if connected and state["running"] and catching_up and not state.get("blocked_reason"):
            mode = "Habilitado · aguardando coleta retroativa"
        message = error or ("Recuperando ticks históricos…" if state["catching_up"]
                            else "Motor conectado" if connected else "MT5 desconectado. Conecte para operar.")
        if setup.get("status") in ("queued", "running", "failed"):
            self.set_notice(setup["message"], "error" if setup["status"] == "failed" else "info")
        else:
            self.set_notice(message, "error" if error else "warning" if not connected
                            else "info" if state["catching_up"] else "success")
        for key, value in dict(equity=brl(account.get("equity")), symbol=state.get("symbol") or "—",
                               strategy=state.get("active_strategy") or "—", positions=len(state["positions"])).items():
            self.metrics[key].setText(str(value))
        self.operation_status.setText(f"Operação: {mode if connected else 'aguardando conexão'}")
        self.operation_status.setProperty("stateTone", "warning" if not connected or not state["running"]
                                         or state.get("blocked_reason") or catching_up else "success")
        self.operation_status.style().unpolish(self.operation_status)
        self.operation_status.style().polish(self.operation_status)
        for key, value in dict(mt5=f"Status MT5: {'Conectado' if connected else 'Desconectado'}",
                               account=f"Conta DEMO: {account.get('login') or self.settings.get('confirmed_account') or '—'}",
                               capital=f"Capital inicial do dia: {brl(day.get('e0'))}",
                               blocked=f"Bloqueio global: {'Ativo · entradas bloqueadas' if day.get('blocked') else 'Inativo'}").items():
            self.operation_fields[key].setText(value)
        blocked = self.operation_fields["blocked"]
        blocked.setProperty("stateTone", "error" if day.get("blocked") else "success")
        blocked.style().unpolish(blocked)
        blocked.style().polish(blocked)
        self.fill_table(
            self.positions,
            [
                [
                    p["ticket"],
                    p["symbol"],
                    "Compra" if p["type"] == 0 else "Venda",
                    p["volume"],
                    p["price_open"],
                    p["sl"],
                    p["tp"],
                    p["profit"],
                ]
                for p in state["positions"]
            ],
        )

    def show_strategies(self, rows):
        if rows == self.strategies:
            return
        selected = self.bt_strategy.currentData()
        self.strategies = rows
        self.fill_table(
            self.strategy_table,
            [
                [
                    r["id"],
                    r["name"],
                    r["version"],
                    r["status"],
                    r["params"]["risk_pct"],
                    r["params"]["daily_pct"],
                ]
                for r in rows
            ],
        )
        self.fill_table(
            self.expert_table, [[r["id"], r["name"], r["version"], r["status"], r["origin"]] for r in rows]
        )
        self.bt_strategy.clear()
        for r in rows:
            self.bt_strategy.addItem(f"{r['id']} · {r['name']} v{r['version']} · {r['status']}", r["id"])
        index = self.bt_strategy.findData(selected)
        if index >= 0:
            self.bt_strategy.setCurrentIndex(index)
        self.select_expert()
        if not self.selected(self.strategy_table):
            self.select_strategy()

    def selected(self, table):
        row = table.currentRow()
        if row < 0 or not table.selectionModel().hasSelection() or table.item(row, 0) is None:
            return None
        sid = int(table.item(row, 0).text())
        return next((s for s in self.strategies if s["id"] == sid), None)

    def select_strategy(self):
        self.update_action_buttons()
        row = self.selected(self.strategy_table)
        self.loaded_strategy = row
        if not row:
            return
        self.name.setText(row["name"])
        self.description.setText(row["description"])
        self.code.setPlainText(row["code"])
        p = row["params"]
        self.timeframe.setCurrentText(str(p["timeframe"]))
        for widget, key in [
            (self.risk, "risk_pct"),
            (self.daily, "daily_pct"),
            (self.stop_atr, "stop_atr"),
            (self.target_r, "target_r"),
        ]:
            widget.setValue(float(p[key]))
        self.strategy_baseline = self.strategy_values()
        self.update_action_buttons()

    def save_version(self):
        snapshot = self.strategy_values()
        if (self.loaded_strategy is None or snapshot == self.strategy_baseline
                or self.save_strategy_button in self.busy_buttons):
            return
        parent = self.loaded_strategy
        params = dict(parent["params"]) if parent else {"algorithm": "custom"}
        params.pop("max_contracts", None)
        params.update(
            timeframe=int(self.timeframe.currentText()),
            risk_pct=str(self.risk.value()),
            daily_pct=str(self.daily.value()),
            stop_atr=str(self.stop_atr.value()),
            target_r=str(self.target_r.value()),
        )

        def saved(_):
            if self.loaded_strategy is parent:
                self.strategy_baseline = snapshot
            self.update_action_buttons()
            self.refresh()

        self.request(
            "POST",
            "/strategies",
            dict(
                name=self.name.text(),
                description=self.description.text(),
                code=self.code.toPlainText(),
                params=params,
                parent_id=parent["id"] if parent else None,
            ),
            callback=saved,
        )

    def use_backtest(self):
        row = self.selected(self.strategy_table)
        if row:
            self.bt_strategy.setCurrentIndex(self.bt_strategy.findData(row["id"]))
            self.tabs.setCurrentIndex(2)
        else:
            self.set_notice("Selecione uma estratégia para usar no backtest.", "warning", feedback=True)

    def run_backtest(self):
        def dt(widget):
            return widget.dateTime().toPython().replace(tzinfo=SP).isoformat()

        self.request(
            "POST",
            "/backtests",
            dict(
                strategy_id=self.bt_strategy.currentData(),
                symbol=self.bt_symbol.currentText(),
                start=dt(self.bt_start),
                end=dt(self.bt_end),
                capital=str(self.bt_capital.value()),
                slippage_ticks=str(self.bt_slippage.value()),
                validation_fraction=self.bt_validation.value() / 100,
            ),
            callback=lambda _: self.refresh(),
        )

    def collect_history(self):
        self.request(
            "POST",
            "/collections",
            dict(
                symbol=self.bt_symbol.currentText(),
                start=self.bt_start.dateTime().toPython().replace(tzinfo=SP).isoformat(),
                end=self.bt_end.dateTime().toPython().replace(tzinfo=SP).isoformat(),
            ),
            callback=lambda _: self.refresh(),
        )

    def show_backtests(self, rows):
        if self.results == rows:
            return
        self.results = rows
        self.fill_table(
            self.bt_table,
            [
                [
                    r["id"],
                    r["strategy_id"],
                    r["status"],
                    (r["summary"] or {}).get("profit", "—"),
                    (r["summary"] or {}).get("max_drawdown", "—"),
                    r["error"] or "",
                ]
                for r in rows
            ],
        )
        self.select_expert()

    def select_backtest(self):
        row = self.bt_table.currentRow()
        if row >= 0 and self.bt_table.selectionModel().hasSelection() and self.bt_table.item(row, 0):
            self.request("GET", "/backtests/" + self.bt_table.item(row, 0).text(), callback=self.show_report)

    def show_report(self, data):
        for value in self.bt_metrics.values():
            value.setText("—")
            value.setStyleSheet("")
        self.bt_details.clear()
        self.fill_table(self.bt_trades, [])
        self.fill_table(self.bt_segments, [])
        if data["status"] != "completed":
            status = {"queued": "Na fila", "running": "Em execução", "failed": "Falhou"}.get(
                data["status"], data["status"])
            self.bt_report.setText(f"{status} · {data.get('error') or 'Aguarde a execução.'}")
            return
        r = data["result"]
        self.bt_report.setText("Simulação concluída" if r["trades"] else "Simulação concluída · Nenhuma operação no período.")
        for key, value in self.bt_metrics.items():
            value.setText(str(len(r["trades"])) if key == "trades" else
                          f"{r[key]:.1%}".replace(".", ",") if key == "win_rate" else brl(r[key]))
            if key in ("profit", "expectancy"):
                profit = Decimal(str(r[key]))
                value.setStyleSheet(f"color: {'#86efac' if profit > 0 else '#fda4af' if profit < 0 else '#e8eaf0'};")
        lines = [
            f"Tempo em posição: {r['exposure_seconds']:.0f}s",
            f"Ticks: {r['tick_count']}",
            f"Slippage: {r['slippage_ticks']} ticks",
            "Taxas e corretagem não consideradas.",
            "",
            f"Qualidade: {r['quality']['invalid_quotes']} cotações inválidas; "
            f"{r['quality']['gaps_over_60s']} intervalos maiores que 60s; "
            f"{r['quality']['rejected_volume']} entradas sem volume informado suficiente.",
            f"Sinais: {r['quality'].get('signals', 'não registrado')}; "
            f"recusados por orçamento: {r['quality'].get('rejected_budget', 'não registrado')}; "
            f"por spread: {r['quality'].get('rejected_spread', 'não registrado')}.",
        ]
        self.bt_details.setText("\n".join(lines))
        segments = {"development": "Desenvolvimento", "validation": "Validação", "boundary": "Cruza a divisão"}
        self.fill_table(self.bt_segments, [
            [label, r["segments"][key]["trades"], brl(r["segments"][key]["profit"])]
            for key, label in segments.items() if key in r["segments"]
        ])
        reasons = {"stop": "Stop", "target": "Alvo", "session_end": "Fim da sessão",
                   "global_limit": "Limite global", "strategy_limit": "Limite da estratégia"}
        rows = []
        for i, trade in enumerate(r["trades"], 1):
            rows.append([
                i, *[datetime.fromisoformat(trade[key]).astimezone(SP).strftime("%d/%m/%Y %H:%M:%S")
                     for key in ("entry_time", "exit_time")],
                {"buy": "Compra", "sell": "Venda"}.get(trade["side"], trade["side"]), trade["volume"],
                *[str(trade[key]).replace(".", ",") for key in ("entry", "stop", "target", "exit")],
                brl(trade["profit"]), reasons.get(trade["reason"], trade["reason"]),
                segments.get(trade.get("segment"), "—"),
            ])
        sorting = self.bt_trades.isSortingEnabled()
        self.bt_trades.setSortingEnabled(False)
        self.fill_table(self.bt_trades, rows)
        for row, trade in enumerate(r["trades"]):
            for column, key in [(1, "entry_time"), (2, "exit_time"), (4, "volume"), (5, "entry"),
                                (6, "stop"), (7, "target"), (8, "exit"), (9, "profit")]:
                item = self.bt_trades.item(row, column)
                number = (datetime.fromisoformat(trade[key]).timestamp() if column in (1, 2)
                          else Decimal(str(trade[key])))
                item.setData(Qt.ItemDataRole.UserRole, number)
                if column >= 4:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            profit = Decimal(str(trade["profit"]))
            self.bt_trades.item(row, 9).setForeground(QColor(
                "#86efac" if profit > 0 else "#fda4af" if profit < 0 else "#e8eaf0"))
        self.bt_trades.setSortingEnabled(sorting)

    def select_expert(self):
        row = self.selected(self.expert_table)
        self.update_action_buttons()
        if row:
            results = [r for r in self.results if r["strategy_id"] == row["id"]]
            self.expert_details.setPlainText(
                row["description"]
                + "\n\n"
                + json.dumps(row["params"], ensure_ascii=False, indent=2)
                + "\n\nBacktests desta versão\n"
                + json.dumps(results, ensure_ascii=False, indent=2)
            )
            self.expert_code.setPlainText(row["code"])

    def expert_backtest(self):
        row = self.selected(self.expert_table)
        if row:
            self.bt_strategy.setCurrentIndex(self.bt_strategy.findData(row["id"]))
            self.tabs.setCurrentIndex(2)
        else:
            self.set_notice("Selecione uma versão para usar no backtest.", "warning", feedback=True)

    def review(self, approve):
        row = self.selected(self.expert_table)
        if row:
            if row["status"] in ("approved", "rejected") or any(
                button in self.busy_buttons for button in (self.approve_button, self.reject_button)
            ):
                return

            def reviewed(_):
                self.show_strategies([
                    dict(strategy, status="approved" if approve else "rejected")
                    if strategy["id"] == row["id"] else strategy for strategy in self.strategies
                ])
                self.refresh()

            self.request(
                "POST",
                f"/strategies/{row['id']}/{'approve' if approve else 'reject'}",
                callback=reviewed,
            )
        else:
            self.set_notice("Selecione uma versão para revisar.", "warning", feedback=True)

    def show_contracts(self, rows):
        self.stored_contracts = rows
        current = self.bt_symbol.currentText()
        symbols = sorted({r["symbol"] for r in rows} | set(self.discovered_symbols))
        if symbols != [self.bt_symbol.itemText(i) for i in range(self.bt_symbol.count())]:
            self.bt_symbol.clear()
            self.bt_symbol.addItems(symbols)
            if current in symbols:
                self.bt_symbol.setCurrentText(current)

    def load_symbols(self, rows):
        now = datetime.now(SP)
        year_start = datetime(now.year, 1, 1, tzinfo=SP).timestamp()
        self.discovered_symbols = [
            r["name"] for r in rows if r["expiration_time"] >= year_start
        ]
        self.show_contracts(self.stored_contracts)
        current = self.symbol.currentText()
        self.symbol.clear()
        for row in sorted(
            (r for r in rows if r["expiration_time"] > now.timestamp()),
            key=lambda r: r["expiration_time"],
        ):
            self.symbol.addItem(row["name"])
        self.symbol.setCurrentText(current or self.settings.get("symbol", ""))

    def show_settings(self, data):
        self.settings = data
        if data["symbol"]:
            self.symbol.addItem(data["symbol"])
        self.global_daily.setValue(float(data["limits"]["daily_pct"]))
        self.global_cap.setValue(data["limits"]["max_contracts"])
        self.spread.setValue(float(data["limits"]["max_spread_ticks"]))
        self.sessions.setPlainText(
            "\n".join(
                f"{day} {data['session_starts'].get(day, '09:00')} {data['session_ends'].get(day, '18:00')}"
                for day in sorted(set(data["session_starts"]) | set(data["session_ends"]))
            )
        )
        if data["calendar_valid_until"]:
            from PySide6.QtCore import QDate

            self.calendar_until.setDate(QDate.fromString(data["calendar_valid_until"], "yyyy-MM-dd"))
            self.calendar_confirm.setChecked(True)

    def save_settings(self):
        if not self.calendar_confirm.isChecked():
            self.set_notice("Revise e confirme os horários das sessões especiais da B3.", "warning", feedback=True)
            return
        try:
            account = self.connected_account or self.settings.get("confirmed_account")
            if account is None:
                raise ValueError("Conecte o MT5 para identificar a conta demo.")
            starts, ends = {}, {}
            for line in self.sessions.toPlainText().splitlines():
                if line.strip():
                    day, start, end = line.split()
                    starts[day], ends[day] = start, end
            payload = dict(
                symbol=self.symbol.currentText(),
                confirmed_account=account,
                limits=dict(
                    daily_pct=str(self.global_daily.value()),
                    max_contracts=self.global_cap.value(),
                    max_spread_ticks=str(self.spread.value()),
                ),
                holidays=self.settings.get("holidays", []),
                session_starts=starts,
                session_ends=ends,
                calendar_valid_until=self.calendar_until.date().toString("yyyy-MM-dd"),
            )
            self.request(
                "PUT",
                "/settings",
                payload,
                callback=lambda _: self.request("GET", "/settings", callback=self.show_settings),
            )
        except ValueError as exc:
            self.set_notice(f"Confira a conta conectada e as sessões especiais: {exc}", "warning", feedback=True)

    def closeEvent(self, event):
        self.timer.stop()
        self.animation.stop()
        self.socket.close()
        event.accept()


def launch(env):
    import httpx

    try:
        response = httpx.get(
            f"http://127.0.0.1:{env.port}/health",
            headers={"Authorization": "Bearer " + env.api_token.get_secret_value()},
            timeout=2,
        )
        response.raise_for_status()
    except (httpx.ConnectError, httpx.ConnectTimeout):
        Path(".local").mkdir(exist_ok=True)
        with open(".local/backend.log", "a", encoding="utf-8") as log:
            subprocess.Popen(
                [sys.executable, "-m", "wdo_monster", "backend"],
                stdout=log,
                stderr=log,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    set_app_identity()
    app = QApplication(sys.argv)
    window = Window(env)
    app.setWindowIcon(window.windowIcon())
    window.showMaximized()
    sys.exit(app.exec())
