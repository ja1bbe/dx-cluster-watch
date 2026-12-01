"""通知メールに添える「見立て（検証中）」。2026-12-01 追加。

スポットの時刻に、自局と相手の両端が昼夜の境目からどれだけ離れていたか、
明日の同じ条件の時刻、ペディションの運用予定を、材料として並べる。
判断は受け取った人に任せる（伝搬レーダ・伝搬羅針盤と同じ考え方）。

太陽の位置は簡易の式（誤差は数分以内）。相手の位置は、ペディションの一覧に
座標があればそれを、なければ cty.dat のエンティティの代表地点を使う。
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import urllib.request

UTC = dt.timezone.utc
JST = dt.timezone(dt.timedelta(hours=9))
OPS_URL = os.environ.get("OPS_URL", "https://ja1bbe.github.io/dxpeditions/ops.json")
NEAR = dt.timedelta(hours=3)          # 日の出・日の入りから3時間以内なら「境目からの時間」で示す
H0 = -0.833                           # 日の出・日の入りの太陽高度（大気差と太陽の半径を含む）


def grid_to_ll(g: str) -> tuple[float, float] | None:
    g = (g or "").strip().upper()
    if len(g) < 4 or not (g[0:2].isalpha() and g[2:4].isdigit()):
        return None
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    if len(g) >= 6 and g[4:6].isalpha():
        lon += (ord(g[4]) - 65) * 5 / 60 + 2.5 / 60
        lat += (ord(g[5]) - 65) * 2.5 / 60 + 1.25 / 60
    else:
        lon += 1
        lat += 0.5
    return lat, lon


def sun_elev(lat: float, lon: float, t: dt.datetime) -> float:
    """太陽高度（度）。簡易の式"""
    d = (t - dt.datetime(2000, 1, 1, 12, tzinfo=UTC)).total_seconds() / 86400
    g = math.radians((357.529 + 0.98560028 * d) % 360)
    q = (280.459 + 0.98564736 * d) % 360
    L = math.radians((q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g)) % 360)
    e = math.radians(23.439 - 0.00000036 * d)
    ra = math.atan2(math.cos(e) * math.sin(L), math.cos(L))
    dec = math.asin(math.sin(e) * math.sin(L))
    gmst = (18.697374558 + 24.06570982441908 * d) % 24
    ha = math.radians(gmst * 15 + lon) - ra
    la = math.radians(lat)
    return math.degrees(math.asin(math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(ha)))


def _events(lat: float, lon: float, t0: dt.datetime, t1: dt.datetime) -> list[tuple[dt.datetime, str]]:
    """t0〜t1 の日の出（rise）・日の入り（set）を1分単位で探す"""
    out, t, step = [], t0, dt.timedelta(minutes=1)
    prev = sun_elev(lat, lon, t) - H0
    while t < t1:
        t2 = t + step
        cur = sun_elev(lat, lon, t2) - H0
        if prev < 0 <= cur:
            out.append((t2, "rise"))
        elif prev >= 0 > cur:
            out.append((t2, "set"))
        t, prev = t2, cur
    return out


def _nearest(lat: float, lon: float, t: dt.datetime):
    ev = [(abs(x - t), x, k) for x, k in _events(lat, lon, t - NEAR, t + NEAR)]
    return min(ev)[1:] if ev else None


def describe(lat: float, lon: float, t: dt.datetime) -> str:
    el = sun_elev(lat, lon, t)
    near = _nearest(lat, lon, t)
    if near:
        x, k = near
        m = round((t - x).total_seconds() / 60)
        word = "日の出" if k == "rise" else "日の入り"
        rel = f"{word}から{m}分後" if m >= 0 else f"{word}の{-m}分前"
        return f"{rel}（太陽高度 {el:+.0f}°）"
    return f"{'昼' if el > 0 else '夜'}（太陽高度 {el:+.0f}°）"


def tomorrow_same(lat: float, lon: float, t: dt.datetime) -> str | None:
    """自局側の日の出・日の入りからの時間が同じになる、明日の時刻"""
    near = _nearest(lat, lon, t)
    if not near:
        return None
    x, k = near
    nxt = [y for y, kk in _events(lat, lon, x + dt.timedelta(hours=20), x + dt.timedelta(hours=28)) if kk == k]
    if not nxt:
        return None
    t2 = nxt[0] + (t - x)
    m = round((t - x).total_seconds() / 60)
    word = "日の出" if k == "rise" else "日の入り"
    rel = f"{word}から{m}分後" if m >= 0 else f"{word}の{-m}分前"
    return f"{t2.astimezone(JST):%m月%d日 %H:%M} JST ごろ（自局の{rel}）"


def load_ops() -> list[dict]:
    try:
        req = urllib.request.Request(OPS_URL, headers={"User-Agent": "dx-cluster-watch"})
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.load(r)
        return [o for o in d.get("ops", []) if isinstance(o, dict) and o.get("call")]
    except Exception:
        return []


def find_op(ops: list[dict], call: str, when: dt.datetime) -> dict | None:
    parts = [p for p in (call or "").upper().split("/") if p]
    day = when.astimezone(UTC).date().isoformat()
    for o in ops:
        oc = str(o["call"]).upper()
        if any(p == oc or p.startswith(oc) and len(oc) >= 3 for p in parts) and o.get("start", "") <= day <= o.get("end", "9999"):
            return o
    return None


def rows(n: dict, ops: list[dict]) -> list[tuple[str, str]]:
    """メールの「見立て（検証中）」の欄に並べる行"""
    t: dt.datetime = n["time"]
    home = grid_to_ll(os.environ.get("MY_GRID", "PM95RN"))
    out: list[tuple[str, str]] = []
    op = find_op(ops, n.get("dx", ""), t)
    if home:
        out.append(("自局", describe(*home, t)))
    ent = n.get("entity")
    dx = None
    if op and op.get("lat") is not None and op.get("lon") is not None:
        dx, where = (float(op["lat"]), float(op["lon"])), "ペディションの運用地"
    elif ent is not None and getattr(ent, "lat", None) is not None:
        dx, where = (ent.lat, ent.lon), "エンティティの代表地点"
    if dx:
        out.append(("相手", f"{describe(*dx, t)}　{where}で計算"))
    if home:
        tm = tomorrow_same(*home, t)
        if tm:
            out.append(("明日の同じ条件", tm))
    if op:
        out.append(("運用の予定", f"{op.get('start', '?')} 〜 {op.get('end', '?')}（NG3K の予定。変わることがあります）"))
    return out
