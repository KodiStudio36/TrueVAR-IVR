import json
import logging

from PyQt5.QtCore import QObject, pyqtSignal

import config
from app.injector import singleton, Injector
from app.translations import LANGUAGES, DEFAULT_LANGUAGE, STRINGS

log = logging.getLogger(__name__)


@singleton
class TranslationManager(QObject):
    """Current UI language. Screens connect to language_changed and re-read
    their texts with tr(). The choice is kept in settings/language.json."""

    language_changed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.language = self._load()

    @property
    def languages(self):
        return LANGUAGES

    def set_language(self, code):
        if code not in STRINGS or code == self.language:
            return
        log.info(f"language -> {code}")
        self.language = code
        self._save()
        self.language_changed.emit(code)

    def tr(self, key):
        """Text for key in the current language (English if it has none)."""
        return STRINGS[self.language].get(key) or STRINGS[DEFAULT_LANGUAGE].get(key, key)

    def _load(self):
        try:
            with open(config.language_settings_file, encoding="utf-8") as f:
                code = json.load(f).get("language")
            if code in STRINGS:
                return code
        except (OSError, ValueError, AttributeError):
            pass
        return DEFAULT_LANGUAGE

    def _save(self):
        try:
            with open(config.language_settings_file, "w", encoding="utf-8") as f:
                json.dump({"language": self.language}, f)
        except OSError:
            log.exception("Could not save the language")


def tr(key):
    """Shortcut: tr("sec_replay")."""
    return Injector.find(TranslationManager).tr(key)
