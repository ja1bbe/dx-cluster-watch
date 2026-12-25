"""cty.dat（AD1C, country-files.com）によるDXCCエンティティ判定。

GitHub側・PC側の両方で同じこのモジュールを使うので、
交信済み一覧とスポットの判定キー（エンティティの主プレフィックス）が必ず一致する。
"""
from __future__ import annotations

import re
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

CTY_URL = "https://www.country-files.com/cty/cty.dat"

# エイリアスに付く上書き指定 (CQ)[ITU]<緯度/経度>{大陸}~時差~ を取り除く
_OVR = re.compile(r"\(\d+\)|\[\d+\]|<[^>]*>|\{[^}]*\}|~[^~]*~")
# 移動・付加記号（エンティティ判定には使わない）
_SUFFIX = {"P", "M", "QRP", "QRPP", "A", "LH", "B", "J", "R", "T", "X", "N"}
# DXCCの対象外
_NO_DXCC = {"MM", "AM", "SAT"}


# 米国の州の添え字（W1AW/7OR＝オレゴン など。2026-12-25 追加）。
# 「短いほうがプリフィックス」の決まりだと 7OR が 7O（イエメン）と読まれてしまうので、先に見分ける
US_STATE_POS = {'AL':(32.8,-86.8),'AZ':(34.3,-111.7),'AR':(34.9,-92.4),'CA':(37.2,-119.5),'CO':(39.0,-105.5),'CT':(41.6,-72.7),'DE':(39.0,-75.5),'FL':(28.6,-82.4),'GA':(32.7,-83.4),'ID':(44.4,-114.6),'IL':(40.0,-89.2),'IN':(39.9,-86.3),'IA':(42.1,-93.5),'KS':(38.5,-98.4),'KY':(37.5,-85.3),'LA':(31.1,-92.0),'ME':(45.4,-69.2),'MD':(39.0,-76.8),'MA':(42.3,-71.8),'MI':(44.3,-85.4),'MN':(46.3,-94.3),'MS':(32.7,-89.7),'MO':(38.4,-92.5),'MT':(47.0,-109.6),'NE':(41.5,-99.8),'NV':(39.3,-116.6),'NH':(43.7,-71.6),'NJ':(40.2,-74.7),'NM':(34.4,-106.1),'NY':(42.9,-75.5),'NC':(35.6,-79.4),'ND':(47.5,-100.5),'OH':(40.3,-82.8),'OK':(35.6,-97.5),'OR':(43.9,-120.6),'PA':(40.9,-77.8),'RI':(41.7,-71.5),'SC':(33.9,-80.9),'SD':(44.4,-100.2),'TN':(35.9,-86.4),'TX':(31.5,-99.3),'UT':(39.3,-111.7),'VT':(44.1,-72.7),'VA':(37.5,-78.9),'WA':(47.4,-120.5),'WV':(38.6,-80.6),'WI':(44.6,-89.9),'WY':(43.0,-107.6),'DC':(38.9,-77.0)}
_US_CALL = re.compile(r"^(K|N|W|A[A-L])[A-Z]?\d[A-Z]{1,4}$")


def us_state_suffix(parts):
    """["W1AW", "7OR"] のような組なら (本体のコール, 州の略号) を返す。違えば None"""
    if len(parts) != 2:
        return None
    for a, b in ((parts[0], parts[1]), (parts[1], parts[0])):
        if re.fullmatch(r"\d[A-Z]{2}", b) and (b[1:] in US_STATE_POS or b[1:] in ("AK", "HI")) and _US_CALL.match(a):
            return a, b[1:]
    return None


def us_state_base(parts):
    """州の添え字なら、エンティティを決めるためのコール（アラスカ・ハワイは KL7・KH6）。違えば None"""
    r = us_state_suffix(parts)
    if not r:
        return None
    return {"AK": "KL7", "HI": "KH6"}.get(r[1], r[0])


@dataclass(frozen=True)
class Entity:
    name: str
    prefix: str  # 主プレフィックス（例: JA, 3B8, VP8/h）。判定キーとして使う
    cont: str
    cq: str
    itu: str
    lat: float | None = None   # 代表地点の緯度（北が正）
    lon: float | None = None   # 代表地点の経度（東が正。cty.dat は西が正なので符号を反転して持つ）


class CtyDat:
    def __init__(self, text: str):
        self.prefixes: dict[str, Entity] = {}
        self.exact: dict[str, Entity] = {}
        self.entities: dict[str, Entity] = {}
        for chunk in text.split(";"):
            chunk = chunk.strip()
            if not chunk:
                continue
            parts = chunk.split(":")
            if len(parts) < 9:
                continue
            name, cq, itu, cont, _lat, _lon, _tz, main = (p.strip() for p in parts[:8])
            # 先頭が * のものはCQ WAE専用でDXCCエンティティではない（例: *IG9）
            if main.startswith("*"):
                continue
            try:
                lat, lon = float(_lat), -float(_lon)
            except ValueError:
                lat = lon = None
            ent = Entity(name, main, cont, cq, itu, lat, lon)
            self.entities[main] = ent
            for tok in ":".join(parts[8:]).replace("\n", " ").split(","):
                tok = _OVR.sub("", tok).strip()
                if not tok:
                    continue
                if tok.startswith("="):
                    self.exact[tok[1:].upper()] = ent
                else:
                    self.prefixes[tok.upper()] = ent

    def lookup(self, call: str) -> Entity | None:
        if not call:
            return None
        c = re.sub(r"-.*$", "", call.strip().upper())  # JA1ABC-# / JA1ABC-2 など
        if c in self.exact:
            return self.exact[c]
        parts = [p for p in c.split("/") if p]
        if any(p in _NO_DXCC for p in parts):
            return None
        parts = [p for p in parts if p not in _SUFFIX and not (len(p) == 1 and p.isdigit())]
        if not parts:
            return None
        # VP8/G3ABC, G3ABC/VP8 → 短い方を地域プレフィックスとみなす（簡易判定）。W1AW/7OR など米国の州の添え字は先に見分ける
        base = parts[0] if len(parts) == 1 else (us_state_base(parts) or min(parts, key=len))
        if base in self.exact:
            return self.exact[base]
        for i in range(len(base), 0, -1):
            ent = self.prefixes.get(base[:i])
            if ent:
                return ent
        return None


def load(cache: Path, max_age_days: float = 7.0) -> CtyDat:
    """cty.datを読む。古ければ取り直し、取得に失敗したら手元の版を使う。

    git checkoutではファイルの更新時刻が当てにならないので、取得時刻は別ファイルに残す。
    """
    stamp = cache.with_suffix(".stamp")
    try:
        fetched_at = float(stamp.read_text().strip())
    except (OSError, ValueError):
        fetched_at = 0.0
    if not cache.exists() or time.time() - fetched_at > max_age_days * 86400:
        try:
            req = urllib.request.Request(CTY_URL, headers={"User-Agent": "dx-cluster-watch"})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read().decode("latin-1")
            if "Japan" in data and len(data) > 10000:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(data, encoding="latin-1")
                stamp.write_text(str(time.time()))
        except Exception as e:  # noqa: BLE001
            if not cache.exists():
                raise
            print(f"cty.datの更新に失敗（手元の版を使用）: {e}")
    return CtyDat(cache.read_text(encoding="latin-1"))
