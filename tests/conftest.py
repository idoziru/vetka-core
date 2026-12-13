"""Тесты ядра идут на нейтральных заглушках поведения (`fixtures/behavior`, свой lock), а не на текстах бота:
закрытые тексты в открытое ядро не попадают. Переменные ставятся до импорта `logbot` — модули читают тексты при
импорте, поэтому этот прогон нельзя смешивать в одном процессе с закрытыми тестами `tests/`."""

import os
from pathlib import Path

_HERE = Path(__file__).resolve().parent
os.environ["VETKA_BEHAVIOR_DIR"] = str(_HERE / "fixtures" / "behavior")
os.environ["VETKA_BEHAVIOR_LOCK"] = str(_HERE / "fixtures" / "behavior.lock")

from fakes import *  # noqa: E402,F401,F403
