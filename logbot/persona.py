"""Человек ящика для текстов (LOG-26 этап 4): владелец или гость с именем, родом и страной из `guest_profile`.

Шаблоны кода (инструкции советчика, задания, промпты лёгкого слоя и сообщений первым, подсказки сервера) написаны
под владельца: «Дима», образцы на «ты», телефоны Кипра. `Persona.fill` переводит шаблон для гостя:
1. точные замены образцов и фраз на «ты» из `guest_texts.SUBS` (образцы — на «вы», без мужского рода о человеке);
2. кризисные телефоны Кипра → контакты страны гостя (`helplines.contacts_line`);
3. «Дима/Димы/Диме/Диму/Димой» → «человек/человека/человеку/человека/человеком» (склонять произвольные имена
   надёжно нельзя, а «человек» сохраняет согласование глаголов).
Имя гостя модель узнаёт из одной строки преамбулы (`preamble`). Род — оттуда же (LOG-65): такой, в каком человек сам
пишет о себе; по словам не видно — из профиля, а если его там нет — без родовых слов. Просил без рода — всегда без рода. `fill` применяется только к шаблонам — никогда
к тексту записей человека. LOG-85: у сильной модели общие правила (`shared`) стоят первыми и одинаковы у всех гостей, а раздел о человеке
(`about`) — после них: иначе у каждого был бы свой кэш и в нём лежало бы имя. Для владельца `fill` — тождество, `preamble` — "": его тексты байт в байт прежние.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from . import behavior, helplines

_B = behavior.data("persona.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

_DIMA = _B["_DIMA"]
_DIMA_RE = re.compile(r"\b(" + "|".join(w for w, _ in _DIMA) + r")\b")
_DIMA_MAP = dict(_DIMA)
OWNER_PHONES = _B["OWNER_PHONES"]
GENDER_LINE = _B["GENDER_LINE"]


def _for_guest(s: str, contacts: str) -> str:
    from .guest_texts import SUBS

    for old, new in SUBS:
        s = s.replace(old, new)
    return _DIMA_RE.sub(lambda m: _DIMA_MAP[m.group(1)], s.replace(OWNER_PHONES, contacts))


@lru_cache(maxsize=8)
def shared(s: str) -> str:
    """Шаблон кода → правила, одинаковые у всех гостей: только это лежит в кэше поставщика (LOG-85). Человека здесь нет и быть не может —
    функция его не принимает; имя, род и телефоны его страны — в `Persona.about`."""
    return _for_guest(s, _B["contacts_below"])


@dataclass(frozen=True)
class Persona:
    guest: bool = False
    name: str = ""
    gender: str = "m"  # m | f | n (просил без рода) | u (не спрашивали или не ответил)
    country: str = helplines.OWNER_COUNTRY  # код или название страны из профиля

    @classmethod
    def from_profile(cls, p) -> "Persona":
        """Гость по `control.Profile` (имя уже очищено `access.clean_text`)."""
        gender = p.gender if p is not None and p.gender in GENDER_LINE else "u"
        return cls(guest=True, name=(p.name or "") if p is not None else "", gender=gender,
                   country=(p.country or "") if p is not None else "")

    def contacts(self) -> str:
        return helplines.contacts_line(helplines.for_country(self.country))

    def fill(self, s: str) -> str:
        """Шаблон кода → текст для этого человека. Владелец — без изменений."""
        return _for_guest(s, self.contacts()) if self.guest and s else s

    def preamble(self) -> str:
        """Первая строка инструкции гостя: имя, род, обращение на «вы». Владелец — ""."""
        if not self.guest:
            return ""
        name = _B["preamble.name"].format(name=self.name) if self.name else ""
        return _B["preamble"].format(name=name, gender=GENDER_LINE[self.gender])

    def instruct(self, template: str, contacts: bool = True) -> str:
        """Инструкция сильной модели: гостю — общие правила и раздел о нём, владельцу — шаблон как есть."""
        return shared(template) + self.about(contacts) if self.guest else template

    def about(self, contacts: bool = True) -> str:
        """Всё о госте, что нужно сильной модели, — последним разделом, после общих правил `shared`: имя, род, «вы» и контакты
        помощи его страны."""
        name = _B["preamble.name"].format(name=self.name) if self.name else ""
        out = _B["about"].format(name=name, gender=GENDER_LINE[self.gender])
        if contacts:
            out += _B["about.contacts"].format(contacts=self.contacts())
        return out

    def pick(self, key: str, owner):
        """Видимая строка: гостю — вариант на «вы» из `guest_texts.VY`, владельцу — `owner`."""
        if not self.guest:
            return owner
        from .guest_texts import VY

        return VY.get(key, owner)


OWNER = Persona()
