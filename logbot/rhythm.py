"""Когда писать первой (LOG-58): время выбирает сервер по записям самого человека, без вопросов и экранов настройки.

Окна (`windows`) — часы, в которые человек обычно рассказывает: отдельно для будней и выходных, по местному времени
записей `source='tg'` (голос, текст и ответы vetka — они тоже записи). Импорт старого дневника настоящего времени не
имеет и не учитывается. Вес записи падает вдвое каждые `HALF_LIFE_DAYS`: свежее важнее старого. Запись, которая пришла
в ответ на сообщение первой, весит вдвое больше (`ANSWER_BONUS`): в этот час человеку удобно отвечать.
Окно — от часа до обычного времени до `WINDOW_AFTER` часов после, внутри 10–22 (`life.WINDOW_HOURS`). Мало записей такого дня
недели — берутся все дни, мало всех — час первой записи.

`tz_mismatch` — угаданный пояс явно не сходится со временем записей: заметная часть приходится на глубокую ночь.

Всё — чистые функции: время, пояс и записи аргументами.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from . import life

LOOKBACK_DAYS = 60
HALF_LIFE_DAYS = 14
ANSWER_BONUS = 2.0
ANSWER_WITHIN = 3 * 3600  # запись не позже стольких секунд после сообщения первой — ответ на него
MIN_DAYS = 3  # разных дней с записями, чтобы судить о привычке
MAX_WINDOWS = 3
PEAK_SHARE = 0.35  # пик слабее этой доли главного — случайность, не привычка
PEAK_GAP = 3  # часов между пиками
WINDOW_BEFORE, WINDOW_AFTER = 1, 2  # окно [пик − 1; пик + 2)
NIGHT_END = 5  # до этого часа человек ещё не лёг
NIGHT = range(2, 6)  # часы, в которые почти никто не ведёт дневник
TZ_MIN_ENTRIES, TZ_MIN_DAYS, TZ_NIGHT_SHARE = 5, 2, 0.4


def is_weekend(d) -> bool:
    return d.weekday() >= 5


def _clamp(hour: int) -> int:
    """Час внутри окна. Ночь — конец вечера, а не утро: кто пишет после полуночи, тому в десять утра писать рано."""
    lo, hi = life.WINDOW_HOURS
    return hi - 1 if hour < NIGHT_END else min(max(hour, lo), hi - 1)


def _peaks(score: dict[int, float]) -> list[int]:
    """Часы-пики по убыванию веса, не ближе `PEAK_GAP` друг к другу. Сосед добавляет половину веса: 20:50 и 21:10 —
    одно время."""
    smooth = {h: score.get(h, 0) + 0.5 * (score.get((h - 1) % 24, 0) + score.get((h + 1) % 24, 0))
              for h in range(24) if score.get(h)}
    out: list[int] = []
    for h in sorted(smooth, key=lambda h: (-smooth[h], h)):
        if smooth[h] < PEAK_SHARE * max(smooth.values()) or len(out) >= MAX_WINDOWS:
            break
        if all(min(abs(h - o), 24 - abs(h - o)) >= PEAK_GAP for o in out):
            out.append(h)
    return out


def hours(created: list[float], tz: ZoneInfo, now: float, weekend: bool, asked: list[float] = ()) -> list[int]:
    """Обычные часы человека для такого дня (будни или выходные), внутри 10–21, по возрастанию. Записей нет — []."""
    rows = [t for t in created if 0 <= now - t <= LOOKBACK_DAYS * life.DAY]
    local = {t: datetime.fromtimestamp(t, tz) for t in rows}

    def enough(ts) -> bool:
        return len({local[t].date() for t in ts}) >= MIN_DAYS

    same = [t for t in rows if is_weekend(local[t].date()) == weekend]
    use = same if enough(same) else rows if enough(rows) else []
    if not use:
        return [_clamp(datetime.fromtimestamp(min(created), tz).hour)] if created else []
    score: dict[int, float] = {}
    for t in use:
        w = 0.5 ** ((now - t) / life.DAY / HALF_LIFE_DAYS)
        if any(0 < t - a <= ANSWER_WITHIN for a in asked):
            w *= ANSWER_BONUS
        score[local[t].hour] = score.get(local[t].hour, 0) + w
    return sorted({_clamp(h) for h in _peaks(score)})


def windows(created: list[float], tz: ZoneInfo, now: float, asked: list[float] = ()) -> list[tuple[int, int]]:
    """Окна сегодняшнего дня [(с часа, до часа)), внутри 10–22. Записей нет — []."""
    lo, hi = life.WINDOW_HOURS
    weekend = is_weekend(datetime.fromtimestamp(now, tz).date())
    return [(max(h - WINDOW_BEFORE, lo), min(h + WINDOW_AFTER, hi)) for h in hours(created, tz, now, weekend, asked)]


def in_window(now: float, tz: ZoneInfo, wins: list[tuple[int, int]]) -> bool:
    h = datetime.fromtimestamp(now, tz).hour
    return any(a <= h < b for a, b in wins)


def tz_mismatch(created: list[float], tz: ZoneInfo) -> bool:
    """Время записей явно не сходится с поясом: от `TZ_MIN_ENTRIES` записей за `TZ_MIN_DAYS` дня, и не меньше
    `TZ_NIGHT_SHARE` из последних двадцати — между двумя и шестью часами ночи."""
    local = [datetime.fromtimestamp(t, tz) for t in sorted(created)[-20:]]
    night = [d for d in local if d.hour in NIGHT]
    return (len(local) >= TZ_MIN_ENTRIES and len({d.date() for d in night}) >= TZ_MIN_DAYS
            and len(night) >= TZ_NIGHT_SHARE * len(local))
