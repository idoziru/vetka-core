"""Контакты помощи по стране (LOG-26 этап 4): `/sos`, кризисный ответ без модели и строка контактов в кризисных
правилах советчика гостя.

Страна берётся из `guest_profile.country`: русское название из `access.COUNTRIES` (кнопка) или свободный текст
(«Другая»). Владелец — Кипр (`OWNER_COUNTRY`), его тексты байт в байт прежние (`texts.CRISIS_FALLBACK`).

Правило номеров: каждый номер — только с официальным источником (сайт службы или государства), URL и дата проверки —
комментарием рядом. Линии без официального источника в список не попадают: остаётся экстренный номер страны
и https://findahelpline.com. Страны нет в списке или экстренный номер не подтверждён — «местный экстренный номер»
и findahelpline.com. Номера меняются редко, но меняются: при сомнении — перепроверить по источнику.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

FIND_A_HELPLINE = "https://findahelpline.com"
OWNER_COUNTRY = "cy"
LOCAL_EMERGENCY = "местный экстренный номер"


@dataclass(frozen=True)
class Helpline:
    emergency: str | None  # экстренный номер страны; None — не подтверждён официальным источником
    lines: tuple[tuple[str, str], ...] = ()  # (служба, номер) — линии психологической помощи


HELPLINES: dict[str, Helpline] = {  # код access.COUNTRIES → контакты; у каждого номера — источник
    "cy": Helpline(
        "112",  # источник: https://digital-strategy.ec.europa.eu/en/policies/112 (112 во всём ЕС), проверено 2026-12-13
        (("Cyprus Samaritans", "8000 7773"),)),  # источник: https://www.cyprussamaritans.org/, проверено 2026-12-13
    "de": Helpline(
        "112",  # источник: https://digital-strategy.ec.europa.eu/en/policies/112 (112 во всём ЕС), проверено 2026-12-13
        (("TelefonSeelsorge", "0800 111 0 111 или 0800 111 0 222"),)),  # источник: https://www.telefonseelsorge.de/, проверено 2026-12-13
    "ru": Helpline("112"),  # источник: https://mchs.gov.ru/deyatelnost/press-centr/novosti/1431843, проверено 2026-12-13
    "ge": Helpline("112"),  # источник: https://112.gov.ge/?p=1715, проверено 2026-12-13
    "kz": Helpline("112"),  # источник: https://egov.kz/cms/ru/articles/emergency_number_112, проверено 2026-12-13
    "am": Helpline("112"),  # источник: https://mia.gov.am/2026/03/10/112-6/ (МВД Армении: единый 112 с 15.02.2026 вместо 911 и 102), проверено 2026-12-13
    "rs": Helpline("112"),  # источник: https://www.gov.uk/foreign-travel-advice/serbia/getting-help, проверено 2026-12-13
}
UNKNOWN = Helpline(None)


def _norm(s: str) -> str:
    return " ".join(str(s or "").strip().lower().replace("ё", "е").split())


def code_of(country: str | None) -> str | None:
    """Код страны: сам код, русское название из `access.COUNTRIES` или None (свободный текст, пусто)."""
    from .access import COUNTRIES  # поздний импорт: access импортирует texts, а не наоборот

    c = _norm(country or "")
    if c in COUNTRIES:
        return c
    for code, (name, _) in COUNTRIES.items():
        if _norm(name) == c:
            return code
    return None


def for_country(country: str | None) -> Helpline:
    """Контакты страны; неизвестная страна — запасной вариант (findahelpline.com)."""
    return HELPLINES.get(code_of(country) or "", UNKNOWN)


def contacts_line(h: Helpline) -> str:
    """«112 и Cyprus Samaritans 8000 7773» · «112 и findahelpline.com» · «местный экстренный номер и …»."""
    first = h.emergency or LOCAL_EMERGENCY
    if h.lines:
        return first + " и " + ", ".join(f"{name} {num}" for name, num in h.lines)
    return f"{first} и {FIND_A_HELPLINE}"


def given(text: str, h: Helpline) -> bool:
    """В тексте есть все контакты страны: экстренный номер и каждая служба (любым из её номеров); номер не подтверждён —
    findahelpline.com."""
    def has(number: str) -> bool:
        return re.search(r"(?<!\d)" + r"[\s().-]*".join(re.sub(r"\D", "", number)) + r"(?!\d)", text) is not None

    if h.emergency is None:
        return FIND_A_HELPLINE.split("//")[1] in text
    return has(h.emergency) and all(any(has(n) for n in num.split(" или ")) for _, num in h.lines)


def sos_text(persona) -> str:
    """Ответ на `/sos`: владельцу — на «ты» (`texts.SOS`), гостю — на «вы» (`access.T_SOS`). Без модели."""
    from . import texts
    from .access import T_SOS

    h = for_country(persona.country)
    lines = [f"Экстренная помощь: {h.emergency or LOCAL_EMERGENCY}."]
    lines += [f"{name}: {num}." for name, num in h.lines]
    lines.append(f"Линии помощи в других странах: {FIND_A_HELPLINE}")
    return (T_SOS if persona.guest else texts.SOS).format(contacts="\n".join(lines))


def crisis_fallback(persona) -> str:
    """Кризисный ответ без модели: владельцу — `texts.CRISIS_FALLBACK` байт в байт, гостю — на «вы» по его стране."""
    from . import texts
    from .access import T_CRISIS_FALLBACK

    if not persona.guest:
        return texts.CRISIS_FALLBACK
    return T_CRISIS_FALLBACK.format(contacts=contacts_line(for_country(persona.country)))
