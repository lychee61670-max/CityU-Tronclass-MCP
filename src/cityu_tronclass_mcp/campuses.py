"""Conservative CityU location recognition. Preserve ambiguous or unverified locations."""

from __future__ import annotations

import re
from unicodedata import normalize

CAMPUS_NAMES = {
    "taipa": "氹仔校區",
    "golden_dragon": "金龍中心校區",
    "royal": "保怡校區",
    "city_viva": "城悅酒店產教融合實踐基地",
}
# ShowClopTimeTable supplies the bilingual campus name alongside the room code.
_CAMPUS_PREFIX = {"TC": "taipa", "GDC": "golden_dragon", "VH": "city_viva"}
_CAMPUS_TEXT = {
    "taipa": r"氹仔|凼仔|\btaipa\b|何鴻燊樓|蔡繼有樓|中葡樓|何賢會議中心|王寬誠樓|大豐樓|澳門城市大學行政樓",
    "golden_dragon": r"金[龍龙]|\bgolden[ _-]dragon\b",
    "royal": r"保怡|\broyal (?:cent(?:er|re) )?campus\b",
    "city_viva": r"城[悅悦]酒店|city[ _-]viva\b",
}
# Only documented codes are accepted without a campus prefix. A room number alone
# never identifies a site or a floor. Do not use arbitrary first-letter matching.
_BUILDINGS = {
    "S": ("taipa", "何鴻燊樓"),
    "N": ("taipa", "蔡繼有樓"),
    "L": ("taipa", "中葡樓"),
    "HG": ("taipa", "何賢會議中心"),
    "WLG": ("taipa", "王寬誠樓"),
    "G": ("golden_dragon", "金龍中心"),
    "R": ("royal", "保怡中心"),
}
_ROOM = re.compile(r"(?<![A-Z0-9-])(?:(TC|GDC|VH)-)?([A-Z]{1,5})(\d{2,4}[A-Z]?(?:/[A-Z])?)(?![A-Z0-9])")
_FLOOR = re.compile(r"(?<![A-Z0-9])(?:地庫|負)?[一二三四五六七八九十百\d]{1,3}[樓層楼层]|\b\d{1,2}/F\b")
_SERVICE = re.compile(r"教務處|註冊處|招生事務處|學生事務處|研究生處|圖書館|財務部")


def describe_location(location: str) -> dict[str, str]:
    """Preserve the input and distinguish explicit campus, inferred room and ambiguity."""
    text = normalize("NFKC", location or "").upper()
    matches = {key for key, pattern in _CAMPUS_TEXT.items() if re.search(pattern, text, re.I | re.ASCII)}
    basis = "campus_name" if matches else ""
    rooms = list(_ROOM.finditer(text))
    for match in rooms:
        prefix, letters, number = match.groups()
        if prefix:
            matches.add(_CAMPUS_PREFIX[prefix])
            basis = "campus_prefix"
        if letters in _BUILDINGS and len(number) >= 3:
            matches.add(_BUILDINGS[letters][0])
            basis = basis or "room_legend"
    campus = next(iter(matches)) if len(matches) == 1 else "unknown"
    room = rooms[0] if len(rooms) == 1 else None
    building = ""
    if room and campus != "unknown":
        building = _BUILDINGS.get(room[2], ("", ""))[1]
    if not building:
        names = ("大豐樓", "行政樓", "城悅酒店", *(v[1] for v in _BUILDINGS.values()))
        building = next((name for name in names if name in text), "")
    floor = _FLOOR.search(text)
    service = _SERVICE.search(text)
    return {
        "location": location,
        "campus": campus,
        "campus_name": CAMPUS_NAMES.get(campus, ""),
        "campus_basis": "conflicting" if len(matches) > 1 else (basis or "unknown"),
        "room_code": room[0] if room else "",
        "building": building,
        "floor": floor[0] if floor else "",
        "service_point": service[0] if service else "",
    }


def identify_campus(location: str) -> str:
    """Return a stable location key, or 'unknown' for ambiguous or unrecognized input."""
    return describe_location(location)["campus"]
