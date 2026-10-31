import builtins
import keyword
import logging
import re
import sys
from pathlib import Path

from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import QApplication


def set_app_identity():
    if sys.platform == "win32":
        import ctypes

        try:
            ctypes.OleDLL("shell32").SetCurrentProcessExplicitAppUserModelID(
                ctypes.c_wchar_p("WDOMonster.Desktop")
            )
        except OSError:
            logging.getLogger(__name__).warning("Não foi possível definir a identidade do aplicativo", exc_info=True)


def style_title_bar(window):
    if sys.platform != "win32" or QApplication.platformName() != "windows":
        return

    import ctypes
    from ctypes import wintypes

    try:
        set_attribute = ctypes.WinDLL("dwmapi").DwmSetWindowAttribute
        set_attribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        set_attribute.restype = ctypes.c_long
        background = window.palette().color(window.backgroundRole())
        foreground = window.palette().color(window.foregroundRole())
        caption = background.red() | background.green() << 8 | background.blue() << 16
        text = foreground.red() | foreground.green() << 8 | foreground.blue() << 16
        # DWM keeps native caption controls, resizing and Windows snap behavior.
        for attribute, value in [(20, 1), (34, caption), (35, caption), (36, text)]:
            data = wintypes.DWORD(value)
            result = set_attribute(int(window.winId()), attribute, ctypes.byref(data), ctypes.sizeof(data))
            if result < 0:
                logging.getLogger(__name__).debug("Atributo DWM %s não suportado: %s", attribute, result)
    except OSError:
        logging.getLogger(__name__).warning("Não foi possível personalizar a barra de título", exc_info=True)


STYLE = """
QWidget { color:#e8eaf0; font-family:Roboto; font-size:14px; }
QMainWindow, QScrollArea, QWidget#root, QWidget#page { background:#101114; }
QWidget#pageContent { background:transparent; }
QFrame#card { background:#191b21; border:1px solid #30333d; border-radius:12px; }
QLabel { background:transparent; border:0; }
QLabel#title { color:#facc15; font-size:26px; font-weight:800; }
QLabel#pageTitle { font-size:23px; font-weight:700; }
QLabel#sectionTitle { font-size:16px; font-weight:700; }
QLabel#muted { color:#a6adbc; }
QLabel#metric { font-size:24px; font-weight:700; color:#fde047; }
QLabel#operationValue { font-size:14px; padding:2px 0; }
QLabel[stateTone="success"] { color:#86efac; }
QLabel[stateTone="warning"] { color:#fdba74; }
QLabel[stateTone="error"] { color:#fda4af; }
QPushButton#notice, QPushButton#feedback { padding:8px 12px; border-radius:8px; font-weight:400; text-align:left; }
QLabel[tone="info"], QPushButton#notice[tone="info"], QPushButton#feedback[tone="info"] {
    background:#252413; color:#fde68a; border:1px solid #635723; }
QLabel[tone="success"], QPushButton#notice[tone="success"], QPushButton#feedback[tone="success"] {
    background:#122d25; color:#86efac; border:1px solid #285942; }
QLabel[tone="warning"], QPushButton#notice[tone="warning"], QPushButton#feedback[tone="warning"] {
    background:#342612; color:#fdba74; border:1px solid #785023; }
QLabel[tone="error"], QPushButton#notice[tone="error"], QPushButton#feedback[tone="error"] {
    background:#351d24; color:#fda4af; border:1px solid #7b3547; }
QPushButton#notice:hover, QPushButton#feedback:hover { border-color:#facc15; }
QDialog { background:#191b21; }
QTabWidget::pane { border:0; }
QTabBar { background:transparent; border:0; }
QTabBar::tab { background:transparent; color:#a6adbc; padding:10px 18px; border:0;
    border-bottom:3px solid transparent; margin-right:4px; }
QTabBar::tab:selected { color:#facc15; border-bottom:3px solid #facc15; }
QTabBar::tab:hover { color:#fde047; }
QPushButton { background:#facc15; color:#171509; border:1px solid #facc15;
    border-radius:8px; padding:10px 12px; font-weight:600; min-height:18px; }
QPushButton:hover { background:#fde047; border-color:#fef08a; }
QPushButton:pressed { background:#eab308; padding-top:11px; padding-bottom:9px; }
QPushButton:focus { border:2px solid #fff7c2; }
QPushButton:disabled { background:#303039; color:#a6adbc; border-color:#424550; }
QPushButton[role="secondary"] { background:#252832; color:#e8eaf0; border-color:#434754; }
QPushButton[role="secondary"]:hover { background:#353947; }
QPushButton[role="danger"] { background:#351d24; color:#fda4af; border-color:#7b3547; }
QPushButton[role="danger"]:hover { background:#532633; }
QLineEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit, QDateTimeEdit {
    background:#121419; color:#e8eaf0; border:1px solid #434754; border-radius:8px;
    padding:9px 8px; selection-background-color:#66551a; selection-color:#ffffff; }
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QAbstractSpinBox:focus { border-color:#facc15; }
QComboBox QAbstractItemView { background:#191b21; selection-background-color:#51451d; }
QComboBox, QDateEdit, QDateTimeEdit, QSpinBox, QDoubleSpinBox { padding-right:30px; }
QComboBox::drop-down, QDateEdit::drop-down, QDateTimeEdit::drop-down {
    subcontrol-origin:padding; subcontrol-position:top right; width:28px;
    background:#252832; border:0; border-top-right-radius:7px; border-bottom-right-radius:7px; }
QComboBox::down-arrow, QDateEdit::down-arrow, QDateTimeEdit::down-arrow {
    image:url(@ASSETS@/chevron-down.svg); width:16px; height:16px; }
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin:padding; subcontrol-position:top right; width:26px;
    background:#252832; border:0; border-top-right-radius:7px; }
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin:padding; subcontrol-position:bottom right; width:26px;
    background:#252832; border:0; border-bottom-right-radius:7px; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
    image:url(@ASSETS@/chevron-up.svg); width:12px; height:12px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    image:url(@ASSETS@/chevron-down.svg); width:12px; height:12px; }
QComboBox::drop-down:hover, QDateEdit::drop-down:hover, QDateTimeEdit::drop-down:hover,
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover { background:#3a3725; }
QPlainTextEdit#code { font-family:Consolas; font-size:14px; background:#111318; padding:12px; }
QFrame#tableShell { background:#191b21; border:1px solid #30333d; border-radius:10px; }
QTableWidget { background:#191b21; alternate-background-color:#20232b;
    border:0; border-radius:0;
    gridline-color:#30333d; selection-background-color:#51451d; selection-color:#fff7cf; }
QTableWidget::item { padding:3px 8px; border-bottom:1px solid #2c2f38; }
QTableWidget::item:selected { background:#51451d; color:#fff7cf; }
QTableWidget::item:hover:!selected { background:#2c3039; }
QHeaderView { background:transparent; }
QHeaderView::section { background:#262932; color:#b9c0cd; padding:7px 8px; border:0; font-weight:600; }
QHeaderView::section:hover { background:#3a3725; color:#fde047; }
QHeaderView::section:first { border-top-left-radius:5px; }
QHeaderView::section:last { border-top-right-radius:5px; }
QTableCornerButton::section { background:#262932; border:0; }
QScrollArea { border:0; }
QScrollBar:vertical { background:#15171c; width:6px; margin:0; }
QScrollBar::handle:vertical { background:#facc15; border-radius:3px; min-height:28px; }
QScrollBar::handle:vertical:hover { background:#fde047; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
QScrollBar:horizontal { background:#15171c; height:6px; margin:0; }
QScrollBar::handle:horizontal { background:#facc15; border-radius:3px; min-width:28px; }
QScrollBar::handle:horizontal:hover { background:#fde047; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width:0; }
QScrollBar::add-page, QScrollBar::sub-page { background:transparent; }
QTableWidget QScrollBar { background:transparent; }
QTableWidget::corner { background:#191b21; }
QProgressBar { background:#252832; border:0; border-radius:2px; max-height:4px; }
QProgressBar::chunk { background:#facc15; }
QCheckBox { spacing:10px; }
QCheckBox::indicator { width:18px; height:18px; }
QToolTip { background:#262932; color:#fafafa; border:1px solid #555b68; padding:6px; }
QMessageBox { background:#191b21; }
""".replace("@ASSETS@", (Path(__file__).parent / "assets").as_posix())


class PythonHighlighter(QSyntaxHighlighter):
    """Color Python tokens without executing strategy code, including unfinished edits."""

    tokens = re.compile(
        r"(?P<triple>\"\"\"|''')|(?P<string>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')"
        r"|(?P<comment>\#.*)|(?P<number>\b\d+(?:\.\d+)?\b)|(?P<word>\b[A-Za-z_]\w*\b)"
    )

    def __init__(self, document):
        super().__init__(document)
        self.formats = {}
        for name, color in dict(keyword="#c4b5fd", string="#86efac", comment="#929caf",
                                number="#fdba74", builtin="#7dd3fc", function="#fde047").items():
            style = QTextCharFormat()
            style.setForeground(QColor(color))
            if name == "keyword":
                style.setFontWeight(QFont.Weight.Bold)
            self.formats[name] = style

    def highlightBlock(self, text):
        state = max(0, self.previousBlockState())
        self.setCurrentBlockState(0)
        offset = 0
        while offset < len(text):
            if state:
                delimiter = "'''" if state == 1 else '\"\"\"'
                end = text.find(delimiter, offset)
                stop = len(text) if end < 0 else end + 3
                self.setFormat(offset, stop - offset, self.formats["string"])
                if end < 0:
                    self.setCurrentBlockState(state)
                    return
                offset, state = stop, 0
                continue
            match = self.tokens.search(text, offset)
            if not match:
                break
            kind, value = match.lastgroup, match.group()
            offset = match.end()
            if kind == "triple":
                state = 1 if value == "'''" else 2
                self.setFormat(match.start(), 3, self.formats["string"])
                continue
            if kind == "word":
                kind = ("keyword" if keyword.iskeyword(value) else "builtin" if hasattr(builtins, value)
                        else "function" if text[offset:].lstrip().startswith("(") else None)
            if kind in self.formats:
                self.setFormat(match.start(), len(value), self.formats[kind])
        self.setCurrentBlockState(state)
