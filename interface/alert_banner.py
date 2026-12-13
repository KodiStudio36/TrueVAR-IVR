"""Full-width yellow alert banner over the top third of the window, big black
text: impossible to miss from across the field of play."""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QFrame, QLabel, QVBoxLayout

from app.detection_manager import NO_INPUT
from app.injector import Injector
from app.translation_manager import TranslationManager

YELLOW = "#FFD000"
BLACK = "#000000"


class AlertBanner(QFrame):
    def __init__(self, parent):
        super().__init__(parent)
        self.translations: TranslationManager = Injector.find(TranslationManager)
        self.alerts = []
        self.setObjectName("alertBanner")
        self.setStyleSheet(f"QFrame#alertBanner {{ background-color: {YELLOW}; border: none; }}"
                           f" QLabel {{ background: transparent; color: {BLACK}; }}")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(48, 24, 48, 24)
        layout.setSpacing(14)
        layout.addStretch(1)

        self.title = self._label("font-size: 54px; font-weight: 900;")
        self.description = self._label("font-size: 26px; font-weight: 600;")
        self.others = self._label("font-size: 26px; font-weight: 800;")
        for label in (self.title, self.description, self.others):
            layout.addWidget(label)
        layout.addStretch(1)

        self.translations.language_changed.connect(lambda _: self._render())
        self.hide()

    def _label(self, style):
        label = QLabel()
        label.setAlignment(Qt.AlignCenter)
        label.setWordWrap(True)
        label.setStyleSheet(style)
        return label

    def set_alerts(self, alerts):
        """alerts: [(check, detail), ...] from DetectionManager, most important first."""
        self.alerts = alerts
        self._render()

    def _render(self):
        if not self.alerts:
            return
        tr = self.translations.tr
        check, detail = self.alerts[0]
        self.title.setText(tr(f"alert_{check}"))
        description = tr(f"alert_{check}_desc")
        if check == NO_INPUT:
            description = description.replace("{sources}", self._sources(detail))
        self.description.setText(description)

        rest = [tr(f"alert_{c}") for c, _ in self.alerts[1:]]
        self.others.setText(f"{tr('alert_also')}: " + " • ".join(rest) if rest else "")
        self.others.setVisible(bool(rest))

    def _sources(self, labels):
        tr = self.translations.tr
        names = []
        for label in labels:
            if label == "Scoreboard":
                names.append(tr("source_scoreboard"))
            else:
                names.append(tr("source_camera").replace("{n}", label.split()[-1]))
        return ", ".join(names)

    def place(self):
        """Top third of the parent, full width, no margin."""
        parent = self.parentWidget()
        self.setGeometry(0, 0, parent.width(), parent.height() // 3)
        self.raise_()
