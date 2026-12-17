"""クラスターのスポットのコールサインを、PSK Reporter の受信と照らし合わせる（2026-12-17 追加）。

例：DXSCAPE で「5V4VJ（トーゴ）」とスポットされたが、PSK Reporter では同じ 20m で
「5Z4VJ（ケニア）」を日本の局3局が受信していた → 入力の誤りの可能性が高い。

FT8 のスポットで「全バンド初」を知らせる前に、次を確かめる。
  1. スポットされたコールが、同じバンドの PSK Reporter（propagation の now.json、直近3時間）で受信されていれば、そのまま
  2. 受信されておらず、1文字違い（置き換え・抜け・余分が1文字）のコールが直近60分に受信されていれば「要確認」
  3. どちらでもなければ、そのまま（PSK Reporter に出ない局もいるので、確かめられないだけでは止めない）

dx-cluster-watch（GitHub）と dxscape_watch.py（シャックの PC）の両方から使う。標準ライブラリだけで動く。
"""
from __future__ import annotations

import datetime as dt
import json
import time
import urllib.request

NOW_URL = "https://raw.githubusercontent.com/ja1bbe/propagation/main/data/summary/now.json"
NEAR_MIN = 60      # 1文字違いの候補として見る長さ（分）
_cache = {"t": 0.0, "data": None}


def fetch_now(url: str = NOW_URL, max_age_s: int = 300) -> dict | None:
    """now.json（5分は前回の分を使う）。取れなければ None"""
    if _cache["data"] is not None and time.time() - _cache["t"] < max_age_s:
        return _cache["data"]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ja1bbe-callcheck"})
        with urllib.request.urlopen(req, timeout=20) as r:
            _cache["data"] = json.loads(r.read().decode("utf-8"))
            _cache["t"] = time.time()
    except Exception:  # noqa: BLE001  確かめられないときは、そのまま知らせる
        return _cache["data"]
    return _cache["data"]


def _t(v):
    try:
        return dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def calls_on(data: dict | None, band: str) -> list[dict]:
    """そのバンドで受信されたコール: [{c, name, ja, t}]"""
    out = []
    v = (((data or {}).get("recent") or {}).get("bands") or {}).get(band) or {}
    for h in v.get("hits") or []:
        for c in h.get("calls") or []:
            if c.get("c"):
                out.append({"c": str(c["c"]).upper(), "name": h.get("name", ""), "ja": c.get("ja") or h.get("ja") or 0,
                            "t": _t(c.get("t")) or _t(h.get("last")), "khz": c.get("khz")})
    return out


def one_off(a: str, b: str) -> bool:
    """1文字違い（置き換え・抜け・余分が1文字）"""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    if len(a) > len(b):
        a, b = b, a
    for i in range(len(b)):
        if b[:i] + b[i + 1:] == a:
            return True
    return False


def check(call: str, band: str, now: dt.datetime, data: dict | None = None) -> dict | None:
    """誤りの可能性があれば {"cand": コール, "name": エンティティ, "ja": 局数, "t": 時刻} を返す。なければ None"""
    data = data if data is not None else fetch_now()
    if not data:
        return None
    call = call.upper().strip()
    lst = calls_on(data, band)
    base = call.split("/")[0]
    if any(x["c"] == call or x["c"].split("/")[0] == base for x in lst):
        return None   # 同じコールが受信されている
    near = [x for x in lst if x["t"] and now - x["t"] < dt.timedelta(minutes=NEAR_MIN)
            and (one_off(base, x["c"].split("/")[0]))]
    if not near:
        return None
    near.sort(key=lambda x: (x["ja"], x["t"]), reverse=True)
    return {**near[0], "cand": near[0]["c"]}


def note(call: str, m: dict) -> str:
    t = m["t"].strftime("%H:%M") if m.get("t") else "?"
    return (f"PSK Reporter では、同じバンドで {m['cand']}（{m['name']}）を"
            f"日本の局{m['ja']}局が受信しています（最後 {t} UTC）。{call} の受信はありません。"
            f"スポットの入力の誤りの可能性があります。")
