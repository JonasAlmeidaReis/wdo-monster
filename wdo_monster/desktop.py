import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QDateTime, QTimer, QUrl
from PySide6.QtGui import QFont
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWebSockets import QWebSocket
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .models import SP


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
        self.setWindowTitle("WDO Monster · Conta demo")
        self.setFont(QFont("Segoe UI", 10))
        self.resize(1320, 900)
        self.setStyleSheet("""
            QMainWindow,QWidget { background:#101827; color:#e2e8f0; font-size:13px; }
            QTabWidget::pane { border:1px solid #334155; }
            QTabBar::tab { padding:12px 18px; background:#182438; }
            QTabBar::tab:selected { background:#254565; color:#7dd3fc; }
            QPushButton { background:#254565; border:1px solid #3a607f; border-radius:5px; padding:9px 14px; }
            QPushButton:hover { background:#356080; }
            QLineEdit,QPlainTextEdit,QComboBox,QSpinBox,QDoubleSpinBox,QDateEdit,QDateTimeEdit {
                background:#182438; border:1px solid #334155; border-radius:4px; padding:5px; }
            QTableWidget { background:#131e30; gridline-color:#334155; alternate-background-color:#182438; }
            QHeaderView::section { background:#254565; padding:7px; border:0; }
            QLabel#title { font-size:25px; font-weight:700; color:#7dd3fc; }
        """)
        root = QWidget()
        layout = QVBoxLayout(root)
        title = QLabel("WDO MONSTER  /  DEMO")
        title.setObjectName("title")
        layout.addWidget(title)
        self.notice = QLabel("Conectando ao backend local…")
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.setCentralWidget(root)
        self._operation_tab()
        self._strategy_tab()
        self._backtest_tab()
        self._expert_tab()
        self._settings_tab()
        self._history_tab()
        self.socket = QWebSocket()
        self.socket.textMessageReceived.connect(self._event)
        self.socket.disconnected.connect(
            lambda: self.notice.setText("Backend desconectado. O estado da operação é desconhecido.")
        )
        QTimer.singleShot(100, self.refresh)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(8000)

    def request(self, method, path, payload=None, callback=None, quiet=False):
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
            if reply.error() != QNetworkReply.NetworkError.NoError:
                message = str(data.get("detail", reply.errorString()))
                self.notice.setText(message)
                if not quiet:
                    QMessageBox.warning(self, "WDO Monster", message)
            elif callback:
                callback(data)
            reply.deleteLater()

        reply.finished.connect(finished)

    def page(self, name):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        self.tabs.addTab(widget, name)
        return widget, layout

    def button(self, label, callback, layout):
        button = QPushButton(label)
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def table(self, headers, layout):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(table)
        return table

    def fill_table(self, table, rows):
        table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, value in enumerate(row):
                table.setItem(i, j, QTableWidgetItem(str(value)))

    def _operation_tab(self):
        _, layout = self.page("Operação")
        actions = QHBoxLayout()
        layout.addLayout(actions)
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
            )
        self.button(
            "Analisar agora",
            lambda: self.request("POST", "/ai/switch", callback=lambda _: self.refresh()),
            actions,
        )
        self.summary = QLabel("Aguardando conexão")
        self.summary.setStyleSheet("font-size:18px; padding:20px; background:#182438;")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.positions = self.table(
            ["Ticket", "Contrato", "Direção", "Volume", "Entrada", "Stop", "Alvo", "Resultado"], layout
        )
        layout.addWidget(
            QLabel(
                "Pausar bloqueia entradas e mantém a gestão de posições. Fechar esta janela mantém o motor ativo."
            )
        )

    def _strategy_tab(self):
        _, layout = self.page("Estratégias")
        self.strategy_table = self.table(
            ["ID", "Nome", "Versão", "Status", "Risco %", "Limite diário %", "Contratos"], layout
        )
        self.strategy_table.itemSelectionChanged.connect(self.select_strategy)
        form = QFormLayout()
        self.name = QLineEdit()
        self.description = QLineEdit()
        self.timeframe = QComboBox()
        self.timeframe.addItems(["1", "5"])
        self.risk = self.decimal(0.01, 5, 0.15)
        self.daily = self.decimal(0.01, 5, 0.75)
        self.contract_cap = QSpinBox()
        self.contract_cap.setRange(1, 100)
        self.stop_atr = self.decimal(0.01, 100, 1.5)
        self.target_r = self.decimal(0.01, 100, 2)
        for label, widget in [
            ("Nome", self.name),
            ("Descrição", self.description),
            ("Candles (min)", self.timeframe),
            ("Risco por operação (%)", self.risk),
            ("Perda diária (%)", self.daily),
            ("Máximo de contratos", self.contract_cap),
            ("Stop ATR", self.stop_atr),
            ("Alvo R", self.target_r),
        ]:
            form.addRow(label, widget)
        layout.addLayout(form)
        self.code = QPlainTextEdit()
        self.code.setFont(QFont("Consolas", 10))
        self.code.setPlaceholderText("def on_bar(context, state, params):\n    return {'side': 'none'}")
        layout.addWidget(self.code)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.button("Salvar como nova versão pendente", self.save_version, row)
        self.button("Usar no backtest", self.use_backtest, row)

    @staticmethod
    def decimal(low, high, value):
        widget = QDoubleSpinBox()
        widget.setRange(low, high)
        widget.setDecimals(2)
        widget.setValue(value)
        return widget

    def _backtest_tab(self):
        _, layout = self.page("Backtest")
        form = QFormLayout()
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
        for label, widget in [
            ("Estratégia / versão", self.bt_strategy),
            ("Contrato histórico", self.bt_symbol),
            ("Início (São Paulo)", self.bt_start),
            ("Fim (São Paulo)", self.bt_end),
            ("Capital inicial", self.bt_capital),
            ("Slippage (ticks)", self.bt_slippage),
            ("Parcela de validação (%)", self.bt_validation),
        ]:
            form.addRow(label, widget)
        layout.addLayout(form)
        self.button("Coletar histórico deste contrato e período", self.collect_history, layout)
        self.button("Executar backtest", self.run_backtest, layout)
        self.bt_table = self.table(["ID", "Estratégia", "Status", "Resultado", "Drawdown", "Erro"], layout)
        self.bt_table.itemSelectionChanged.connect(self.select_backtest)
        self.bt_report = QPlainTextEdit()
        self.bt_report.setReadOnly(True)
        layout.addWidget(self.bt_report)

    def _expert_tab(self):
        _, layout = self.page("EXPERT")
        self.button(
            "Solicitar nova proposta",
            lambda: self.request("POST", "/ai/expert", callback=lambda _: self.refresh()),
            layout,
        )
        self.expert_table = self.table(["ID", "Estratégia", "Versão", "Status", "Origem"], layout)
        self.expert_table.itemSelectionChanged.connect(self.select_expert)
        self.expert_details = QPlainTextEdit()
        self.expert_details.setReadOnly(True)
        self.expert_details.setFont(QFont("Consolas", 10))
        layout.addWidget(self.expert_details)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.button("Rodar backtest normal", self.expert_backtest, row)
        self.button("Aprovar versão selecionada", lambda: self.review(True), row)
        self.button("Rejeitar versão selecionada", lambda: self.review(False), row)
        layout.addWidget(
            QLabel(
                "Código pendente só roda quando você inicia o backtest. Aprovação libera a versão ao SWITCH."
            )
        )

    def _settings_tab(self):
        _, layout = self.page("Configurações")
        form = QFormLayout()
        self.account_id = QLineEdit()
        self.account_id.setReadOnly(True)
        self.account_id.setPlaceholderText("Conecte o MT5 para identificar a conta")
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
        for label, widget in [
            ("Conta demo (MT5)", self.account_id),
            ("Contrato WDO", self.symbol),
            ("Perda global diária (%)", self.global_daily),
            ("Máximo global de contratos", self.global_cap),
            ("Spread máximo (ticks)", self.spread),
            ("Calendário revisado até", self.calendar_until),
        ]:
            form.addRow(label, widget)
        layout.addLayout(form)
        self.button(
            "Buscar contratos no MT5",
            lambda: self.request("GET", "/symbols", callback=self.load_symbols),
            layout,
        )
        layout.addWidget(
            QLabel("Feriados nacionais: coletados automaticamente da Brasil API ao salvar/iniciar")
        )
        self.holidays = QPlainTextEdit()
        self.holidays.setReadOnly(True)
        self.holidays.setMaximumHeight(100)
        layout.addWidget(self.holidays)
        layout.addWidget(
            QLabel(
                "Sessões especiais: uma linha por data, no formato YYYY-MM-DD HH:MM HH:MM (abertura e fechamento)"
            )
        )
        self.sessions = QPlainTextEdit()
        self.sessions.setMaximumHeight(100)
        layout.addWidget(self.sessions)
        layout.addWidget(self.calendar_confirm)
        self.button("Salvar configurações", self.save_settings, layout)
        layout.addStretch()

    def _history_tab(self):
        _, layout = self.page("Histórico")
        self.history = self.table(["Data", "Evento", "Detalhes"], layout)
        self.ai_table = self.table(["Data", "Análise", "Status", "Resultado / erro"], layout)
        self.collection_table = self.table(["Data", "Coleta histórica", "Status", "Resultado / erro"], layout)

    def refresh(self):
        self.request("GET", "/state", callback=self.show_state, quiet=True)
        self.request("GET", "/strategies", callback=self.show_strategies, quiet=True)
        self.request("GET", "/backtests", callback=self.show_backtests, quiet=True)
        self.request("GET", "/contracts", callback=self.show_contracts, quiet=True)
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
            callback=lambda rows: self.fill_table(
                self.ai_table,
                [
                    [
                        r["created_at"],
                        r["kind"],
                        r["status"],
                        json.dumps(r["output"] or r["error"], ensure_ascii=False),
                    ]
                    for r in rows
                ],
            ),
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

    def show_state(self, state):
        account = state.get("account") or {}
        self.connected_account = account.get("login") if state["connected"] else None
        self.account_id.setText(str(self.connected_account or self.settings.get("confirmed_account") or ""))
        day = state.get("day") or {}
        mode = "OPERANDO" if state["running"] else "ENTRADAS PAUSADAS"
        self.notice.setText(
            state.get("error")
            or ("Recuperando ticks históricos…" if state["catching_up"] else "Motor conectado")
        )
        self.summary.setText(
            f"{mode}  ·  {state.get('symbol') or 'Sem contrato'}  ·  Estratégia {state.get('active_strategy') or 'nenhuma'}\n"
            f"Conta {account.get('login', '—')}  |  Patrimônio {account.get('equity', '—')}  |  Capital inicial diário {day.get('e0', '—')}\n"
            f"Bloqueio global: {'SIM' if day.get('blocked') else 'não'}  |  Posições: {len(state['positions'])}"
        )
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
                    r["params"]["max_contracts"],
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

    def selected(self, table):
        row = table.currentRow()
        if row < 0 or table.item(row, 0) is None:
            return None
        sid = int(table.item(row, 0).text())
        return next((s for s in self.strategies if s["id"] == sid), None)

    def select_strategy(self):
        row = self.selected(self.strategy_table)
        if not row:
            return
        self.loaded_strategy = row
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
        self.contract_cap.setValue(p["max_contracts"])

    def save_version(self):
        parent = self.loaded_strategy
        params = dict(parent["params"]) if parent else {"algorithm": "custom"}
        params.update(
            timeframe=int(self.timeframe.currentText()),
            risk_pct=str(self.risk.value()),
            daily_pct=str(self.daily.value()),
            max_contracts=self.contract_cap.value(),
            stop_atr=str(self.stop_atr.value()),
            target_r=str(self.target_r.value()),
        )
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
            callback=lambda _: self.refresh(),
        )

    def use_backtest(self):
        row = self.selected(self.strategy_table)
        if row:
            self.bt_strategy.setCurrentIndex(self.bt_strategy.findData(row["id"]))
            self.tabs.setCurrentIndex(2)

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
            callback=lambda _: self.notice.setText(
                "Coleta histórica iniciada. Acompanhe o evento de conclusão no Histórico."
            ),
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
        if row >= 0 and self.bt_table.item(row, 0):
            self.request("GET", "/backtests/" + self.bt_table.item(row, 0).text(), callback=self.show_report)

    def show_report(self, data):
        if data["status"] != "completed":
            self.bt_report.setPlainText(
                f"Status: {data['status']}\n{data.get('error') or 'Aguarde a execução.'}"
            )
            return
        r = data["result"]
        lines = [
            f"Resultado sem taxas: {r['profit']}",
            f"Capital final: {r['final_capital']}",
            f"Drawdown máximo: {r['max_drawdown']}",
            f"Operações: {len(r['trades'])}",
            f"Acerto: {r['win_rate']:.1%}",
            f"Expectativa por operação: {r['expectancy']}",
            f"Tempo em posição: {r['exposure_seconds']:.0f}s",
            f"Ticks: {r['tick_count']}",
            f"Slippage: {r['slippage_ticks']} ticks",
            "Taxas e corretagem não consideradas.",
            "",
            f"Qualidade: {r['quality']['invalid_quotes']} cotações inválidas; "
            f"{r['quality']['gaps_over_60s']} intervalos maiores que 60s; "
            f"{r['quality']['rejected_volume']} entradas sem volume informado suficiente.",
            "",
            "Desenvolvimento: " + str(r["segments"]["development"]),
            "Validação: " + str(r["segments"]["validation"]),
            "",
            "OPERAÇÕES",
        ]
        for trade in r["trades"]:
            lines.append(
                f"{trade['entry_time']} → {trade['exit_time']} | {trade['side']} "
                f"{trade['volume']} contrato(s) | {trade['entry']} → {trade['exit']} | "
                f"Resultado {trade['profit']} | {trade['reason']}"
            )
        self.bt_report.setPlainText("\n".join(lines))

    def select_expert(self):
        row = self.selected(self.expert_table)
        if row:
            results = [r for r in self.results if r["strategy_id"] == row["id"]]
            self.expert_details.setPlainText(
                row["description"]
                + "\n\n"
                + json.dumps(row["params"], ensure_ascii=False, indent=2)
                + "\n\nBACKTESTS DESTA VERSÃO\n"
                + json.dumps(results, ensure_ascii=False, indent=2)
                + "\n\n"
                + row["code"]
            )

    def expert_backtest(self):
        row = self.selected(self.expert_table)
        if row:
            self.bt_strategy.setCurrentIndex(self.bt_strategy.findData(row["id"]))
            self.tabs.setCurrentIndex(2)

    def review(self, approve):
        row = self.selected(self.expert_table)
        if row:
            self.request(
                "POST",
                f"/strategies/{row['id']}/{'approve' if approve else 'reject'}",
                callback=lambda _: self.refresh(),
            )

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
        self.account_id.setText(str(self.connected_account or data["confirmed_account"] or ""))
        if data["symbol"]:
            self.symbol.addItem(data["symbol"])
        self.global_daily.setValue(float(data["limits"]["daily_pct"]))
        self.global_cap.setValue(data["limits"]["max_contracts"])
        self.spread.setValue(float(data["limits"]["max_spread_ticks"]))
        self.holidays.setPlainText("\n".join(data["holidays"]))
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
            QMessageBox.warning(
                self, "Calendário", "Revise e confirme os horários das sessões especiais da B3."
            )
            return
        try:
            starts, ends = {}, {}
            for line in self.sessions.toPlainText().splitlines():
                if line.strip():
                    day, start, end = line.split()
                    starts[day], ends[day] = start, end
            payload = dict(
                symbol=self.symbol.currentText(),
                confirmed_account=int(self.account_id.text()),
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
            QMessageBox.warning(self, "Configurações", str(exc))

    def closeEvent(self, event):
        self.timer.stop()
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
    app = QApplication(sys.argv)
    window = Window(env)
    window.show()
    sys.exit(app.exec())
