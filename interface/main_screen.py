from app.injector import Injector
from app.camera_manager import CameraManager
from app.main_manager import MainManager
from app.translation_manager import TranslationManager

from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QGridLayout, QLabel, QHBoxLayout,
    QFrame, QSizePolicy, QScrollArea, QPushButton, QLineEdit
)
from PyQt5.QtCore import Qt, QRect, QSize, pyqtSignal
from PyQt5.QtGui import QFont, QFontMetrics, QPixmap

from interface.flags import flag_icon
from interface.styles import COLORS
import logging
import os

log = logging.getLogger(__name__)

# IVR request reasons (WT Competition Rules, Art. 21). Each reason is also
# its translation key in app/translations.py.
OPPONENT_PENALTIES = ["falling_down", "boundary_line", "attack_after_kalyeo", "attack_fallen"]
# One row each; a row with several reasons puts them side by side.
APPEALS = [["technical_point", "head_kick"], ["own_gamjeom"], ["punch_misidentified"], ["gamjeom_wrong_player"]]
TECHNICAL = ["timer_issue", "scoreboard_entry", "phantom_points", "invalidate_after_gamjeom"]
# Buttons with a smaller explanation in brackets under the text ("<key>_note").
WITH_NOTE = {"technical_point", "head_kick", "punch_misidentified"}

LOGO_PATH = os.path.join(os.path.dirname(__file__), "assets", "truevar_logo_light.png")

SIDE_COLORS = {
    "blue": {"base": COLORS["blue"], "tint": "#17243A", "hover": "#4A86F0"},
    "red": {"base": COLORS["red"], "tint": "#3A1A1D", "hover": "#F0676B"},
    "green": {"base": COLORS["success"], "tint": "#14302A", "hover": "#4FD596"},
    "amber": {"base": COLORS["warning"], "tint": "#33280F", "hover": "#F5BC62"},
}


def _button_style(color):
    c = SIDE_COLORS[color]
    return f"""
        QPushButton {{
            background-color: {c['tint']};
            color: {COLORS['text_primary']};
            border: 2px solid {c['base']};
            border-radius: 10px;
            padding: 6px;
            font-size: 23px;
            font-weight: 700;
        }}
        QPushButton:hover {{
            background-color: {c['base']};
            border-color: {c['hover']};
            color: white;
        }}
        QPushButton:pressed {{
            background-color: {c['hover']};
        }}
        QPushButton[selected="true"] {{
            background-color: {c['base']};
            border: 4px solid white;
            color: white;
        }}
    """


class SquareButton(QPushButton):
    """Button that keeps its height equal to its width and shrinks its font
    when a (translated) text would not fit."""

    MAX_PX = 21
    MIN_PX = 10
    INSET = 20  # padding + border on both sides, plus a little air

    def __init__(self, base_style):
        super().__init__()
        self.base_style = base_style
        self.font_px = None
        # Ignored width: all buttons in a row get the same width, whatever their text.
        policy = QSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self._apply_font(self.MAX_PX)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return width

    def setText(self, text):
        super().setText(text)
        self._fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        avail_w = self.width() - self.INSET
        avail_h = self.height() - self.INSET
        if avail_w <= 0 or avail_h <= 0:
            return
        font = QFont(self.font())
        font.setWeight(QFont.Bold)
        px = self.MAX_PX
        while px > self.MIN_PX:
            font.setPixelSize(px)
            rect = QFontMetrics(font).boundingRect(QRect(0, 0, 10000, 10000), Qt.AlignCenter, self.text())
            if rect.width() <= avail_w and rect.height() <= avail_h:
                break
            px -= 1
        self._apply_font(px)

    def _apply_font(self, px):
        if px != self.font_px:
            self.font_px = px
            self.setStyleSheet(self.base_style + f"QPushButton {{ font-size: {px}px; }}")


class NoteButton(QPushButton):
    """Button with its text and, under it, a smaller note in brackets."""

    def __init__(self, base_style):
        super().__init__()
        self.setStyleSheet(base_style)
        self.label = QLabel()
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.RichText)
        self.label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.label.setStyleSheet("background: transparent; border: none;")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.addWidget(self.label)

    def set_texts(self, text, note):
        self.label.setText(
            f"<div style='font-size: 23px; font-weight: 700;'>{text}</div>"
            f"<div style='font-size: 18px; font-weight: 500; color: #D2D7DD;'>({note})</div>"
        )


class LogoLabel(QLabel):
    """Logo that scales with the width it gets, keeping its aspect ratio."""

    def __init__(self, path):
        super().__init__()
        self.source = QPixmap(path)
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet("background: transparent;")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._rescale(320)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rescale(self.width())

    def _rescale(self, width):
        if self.source.isNull() or width <= 0:
            return
        width = min(width, 360)
        if self.pixmap() is not None and self.pixmap().width() == width:
            return
        pixmap = self.source.scaledToWidth(width, Qt.SmoothTransformation)
        self.setPixmap(pixmap)
        self.setFixedHeight(pixmap.height())


class LanguageButton(QPushButton):
    def __init__(self, code, name):
        super().__init__()
        self.code = code
        self.setIcon(flag_icon(code))
        self.setIconSize(QSize(36, 24))
        self.setFixedSize(52, 38)
        self.setToolTip(name)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setStyleSheet(f"""
            QPushButton {{
                background-color: {COLORS['bg_card']};
                border: 2px solid {COLORS['border']};
                border-radius: 8px;
                padding: 0;
            }}
            QPushButton:hover {{
                background-color: {COLORS['bg_secondary']};
                border-color: {COLORS['text_secondary']};
            }}
            QPushButton:checked {{
                border-color: {COLORS['accent']};
                background-color: #1A2B45;
            }}
        """)


class MainScreen(QWidget):
    # [(side, reason), ...] - side is "blue", "red" or "none" (unofficial review).
    # Several when buttons were selected with a right click first.
    replay_requested = pyqtSignal(list)

    def __init__(self):
        super().__init__()
        self.camera_manager: CameraManager = Injector.find(CameraManager)
        self.translations: TranslationManager = Injector.find(TranslationManager)
        self.is_recording = False
        # (widget, translation key) for every translated text
        self.translated = []
        self.language_buttons = []
        # Right-click selected buttons: {(side, reason): button}
        self.selected = {}
        self.blink_timers = {}
        self.video_widgets = []
        self.init_ui()
        self.start()

    def init_ui(self):
        root = QHBoxLayout()
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(24)

        vertical = QVBoxLayout()
        vertical.setSpacing(16)
        vertical.addSpacing(8)
        vertical.addWidget(LogoLabel(LOGO_PATH))

        # --- Centered status card ---
        card = QFrame()
        card.setObjectName("card")
        card.setMaximumWidth(380)
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)

        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 32, 20, 32)
        card_layout.setSpacing(14)
        card_layout.setAlignment(Qt.AlignCenter)
        card_layout.setSizeConstraint(QVBoxLayout.SetMinimumSize)

        self.status_label = QLabel()
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.setWordWrap(True)
        # Room for two lines: Qt doesn't grow a word-wrapped label reliably
        # when the translated text starts to wrap.
        self.status_label.setMinimumHeight(80)
        card_layout.addWidget(self.status_label)

        vertical.addStretch(1)
        vertical.addWidget(card)
        vertical.addStretch(1)

        unofficial = self._make_button("none", "amber", "unofficial_review")
        unofficial.setMinimumHeight(96)
        unofficial.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        vertical.addWidget(unofficial)

        vertical.addLayout(self._build_language_bar())

        root.addWidget(self._build_side("blue"), 5)
        root.addLayout(vertical, 2)
        root.addWidget(self._build_side("red"), 5)
        self.setLayout(root)

        # connect recording status
        self.camera_manager.is_recording_stream.connect(self.update_status)
        self.translations.language_changed.connect(self.retranslate)
        self.retranslate()

    def _build_language_bar(self):
        grid = QGridLayout()
        grid.setSpacing(8)
        per_row = 4
        languages = self.translations.languages
        for i, (code, name) in enumerate(languages):
            button = LanguageButton(code, name)
            button.clicked.connect(lambda _=False, c=code: self.translations.set_language(c))
            row, col = divmod(i, per_row)
            # center a shorter last row: each button spans 2 half-columns
            offset = (per_row - min(per_row, len(languages) - row * per_row))
            grid.addWidget(button, row, col * 2 + offset, 1, 2, Qt.AlignCenter)
            self.language_buttons.append(button)
        wrapper = QHBoxLayout()
        wrapper.addStretch(1)
        wrapper.addLayout(grid)
        wrapper.addStretch(1)
        return wrapper

    def retranslate(self, *_):
        tr = self.translations.tr
        for widget, key in self.translated:
            if isinstance(widget, NoteButton):
                widget.set_texts(tr(key), tr(key + "_note"))
            else:
                widget.setText(tr(key))
        for button in self.language_buttons:
            button.setChecked(button.code == self.translations.language)
        self.update_status(self.is_recording)

    def _build_side(self, side):
        column = QFrame()
        column.setObjectName(f"{side}Column")
        base = SIDE_COLORS[side]["base"]
        column.setStyleSheet(f"""
            QFrame#{side}Column {{
                background-color: {COLORS['bg_card']};
                border: 1px solid {COLORS['border']};
                border-top: 4px solid {base};
                border-radius: 12px;
            }}
        """)

        layout = QVBoxLayout(column)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        layout.addWidget(self._section_label("sec_penalty"))
        layout.addLayout(self._button_row(side, side, OPPONENT_PENALTIES))

        layout.addSpacing(6)
        layout.addWidget(self._section_label("sec_others"))
        # These stretch vertically to fill the column (no empty gap).
        for reasons in APPEALS:
            row = QHBoxLayout()
            row.setSpacing(10)
            for reason in reasons:
                button = self._make_button(side, side, reason)
                button.setMinimumHeight(80)
                button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
                row.addWidget(button, 1)
            layout.addLayout(row, 1)

        layout.addSpacing(6)
        layout.addWidget(self._section_label("sec_technical"))
        layout.addLayout(self._button_row(side, "green", TECHNICAL))
        return column

    def _section_label(self, key):
        label = QLabel()
        self.translated.append((label, key))
        label.setObjectName("sectionTitle")
        label.setStyleSheet(f"background: transparent; color: {COLORS['text_secondary']};"
                            " font-size: 18px; font-weight: 800; letter-spacing: 2px;")
        return label

    def _button_row(self, side, color, items):
        row = QHBoxLayout()
        row.setSpacing(10)
        for reason in items:
            row.addWidget(self._make_button(side, color, reason, square=True))
        return row

    def _make_button(self, side, color, reason, square=False):
        if square:
            button = SquareButton(_button_style(color))
        elif reason in WITH_NOTE:
            button = NoteButton(_button_style(color))
        else:
            button = QPushButton()
            button.setStyleSheet(_button_style(color))
        self.translated.append((button, reason))
        # Keep keyboard focus on the window: a focused button would swallow
        # Space/Enter and other hotkeys handled in MainWindow.keyPressEvent.
        button.setFocusPolicy(Qt.NoFocus)
        button.clicked.connect(lambda _=False, s=side, r=reason: self._on_request(s, r))
        # Right click selects/deselects: several reasons for one replay
        button.setContextMenuPolicy(Qt.CustomContextMenu)
        button.customContextMenuRequested.connect(
            lambda _pos, b=button, s=side, r=reason: self._toggle_selected(b, s, r))
        return button

    def _toggle_selected(self, button, side, reason):
        key = (side, reason)
        if key in self.selected:
            del self.selected[key]
        else:
            self.selected[key] = button
        self._set_selected_look(button, key in self.selected)
        log.info(f"IVR request selection: {list(self.selected)}")

    @staticmethod
    def _set_selected_look(button, selected):
        button.setProperty("selected", selected)
        # re-apply the stylesheet so the [selected="true"] rule takes effect
        button.style().unpolish(button)
        button.style().polish(button)
        button.update()

    def clear_selection(self):
        for button in self.selected.values():
            self._set_selected_look(button, False)
        self.selected = {}

    def _on_request(self, side, reason):
        requests = list(self.selected)
        if (side, reason) not in self.selected:
            requests.append((side, reason))
        self.clear_selection()
        log.info(f"IVR request: {requests}")
        self.replay_requested.emit(requests)

    def update_status(self, is_recording):
        self.is_recording = is_recording
        tr = self.translations.tr
        if is_recording:
            self.status_label.setStyleSheet(
                f"color: {COLORS['success']}; font-weight: 800; font-size: 28px; background: transparent;"
            )
            self.status_label.setText(tr("status_recording"))
        else:
            self.status_label.setStyleSheet(
                f"color: {COLORS['danger']}; font-weight: 800; font-size: 28px; background: transparent;"
            )
            self.status_label.setText(tr("status_not_recording"))

    def start(self):
        for widget in self.video_widgets:
            widget.start()

    def stop(self):
        for widget in self.video_widgets:
            widget.stop()