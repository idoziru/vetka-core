"""Место по координатам: обратный геокодер Nominatim (OpenStreetMap).

Отправляются только координаты, без личных данных. Ошибка — координаты числами.
"""

from __future__ import annotations

import aiohttp

USER_AGENT = "log-diary-bot/1.0"


def coords(lat: float, lon: float) -> str:
    return f"{lat:.5f}, {lon:.5f}"


def format_place(data: dict) -> str:
    """Ответ Nominatim → «город, адрес»."""
    a = data.get("address") or {}
    city = next((a[k] for k in ("city", "town", "village", "hamlet", "municipality", "county", "state") if a.get(k)), "")
    street = a.get("road") or a.get("pedestrian") or a.get("footway") or ""
    house = a.get("house_number") or ""
    place = a.get("amenity") or a.get("shop") or a.get("tourism") or ""
    addr = " ".join(x for x in (street, house) if x)
    parts = [x for x in (city, place, addr) if x]
    if parts:
        return ", ".join(parts)
    return (data.get("display_name") or "").strip()


async def reverse(session: aiohttp.ClientSession, lat: float, lon: float,
                  api: str = "https://nominatim.openstreetmap.org") -> str:
    try:
        async with session.get(
            f"{api}/reverse",
            params={"format": "jsonv2", "lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "zoom": "18",
                    "addressdetails": "1", "accept-language": "ru"},
            headers={"User-Agent": USER_AGENT}, timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                return coords(lat, lon)
            data = await resp.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return coords(lat, lon)
    return format_place(data) or coords(lat, lon)
