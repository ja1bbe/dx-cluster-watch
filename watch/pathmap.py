"""通知メールに付ける「方位の地図」（2026-12-10 追加）

自局（既定 PM95RN）を中心にした正距方位図に、相手の位置・短経路・長経路・オーロラ帯（NOAA OVATION）を描き、
オーロラ帯を避ける「ずらした方位」を伝搬レーダ（ja1bbe_radar.html）と同じ考え方で探す。

- 位置：エンティティの代表位置（cty.dat）。グリッドが分かればそれを使う
- オーロラ帯：OVATION の値 10% 以上を「かかる」とする（取れないときは地磁気緯度 62° 以上）
- ずらした方位：途中で折れ曲がる2本の大圏で近似。左右60°まで5°刻み、遠回りが大圏の1.3倍以内で、
  オーロラ帯（10%以上。取れないときは地磁気緯度60°以上）を通らないもののうち、ずらす角が最も小さいもの
- 図の中の文字は英語（GitHub の実行環境に日本語の字体がないため）
"""
from __future__ import annotations

import io
import json
import math
import os
import urllib.request
from pathlib import Path

R = math.pi / 180
EARTH = 6371.0
HALF = math.pi * EARTH
GMPOLE = (80.8, -72.6)   # 地磁気北極（双極子近似。伝搬レーダと同じ）
OVATION_URL = "https://services.swpc.noaa.gov/json/ovation_aurora_latest.json"
LAND = Path(__file__).with_name("land.json")   # Natural Earth 1:110m（public domain）


def grid_ll(g: str):
    g = (g or "").strip().upper()
    if len(g) < 4 or not (g[0].isalpha() and g[1].isalpha() and g[2].isdigit() and g[3].isdigit()):
        return None
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    if len(g) >= 6 and g[4].isalpha() and g[5].isalpha():
        lon += (ord(g[4]) - 65) * (2 / 24) + 1 / 24
        lat += (ord(g[5]) - 65) * (1 / 24) + 1 / 48
    else:
        lon += 1; lat += 0.5
    return lat, lon


def bearing_dist(la1, lo1, la2, lo2):
    p1, p2, dl = la1 * R, la2 * R, (lo2 - lo1) * R
    d = math.acos(max(-1.0, min(1.0, math.sin(p1) * math.sin(p2) + math.cos(p1) * math.cos(p2) * math.cos(dl))))
    az = (math.atan2(math.sin(dl) * math.cos(p2), math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)) / R + 360) % 360
    return az, d * EARTH


def dest(la, lo, az, km):
    d, p1, t = km / EARTH, la * R, az * R
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(t))
    l2 = lo * R + math.atan2(math.sin(t) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return p2 / R, ((l2 / R + 540) % 360) - 180


def mag_lat(la, lo):
    return math.asin(math.sin(la * R) * math.sin(GMPOLE[0] * R)
                     + math.cos(la * R) * math.cos(GMPOLE[0] * R) * math.cos((lo - GMPOLE[1]) * R)) / R


# ---------------------------------------------------------------- オーロラ帯（OVATION）
def load_aurora(timeout=30):
    """{(lon 0..359, lat -90..90): 確率%} と予測時刻。取れなければ None"""
    try:
        with urllib.request.urlopen(urllib.request.Request(OVATION_URL, headers={"User-Agent": "dx-cluster-watch"}),
                                    timeout=timeout) as r:
            d = json.load(r)
        g = {}
        for lo, la, a in d.get("coordinates", []):
            g[(int(round(lo)) % 360, int(round(la)))] = a
        return {"grid": g, "fc": d.get("Forecast Time", "")}
    except Exception:  # noqa: BLE001
        return None


def aur_at(aur, la, lo):
    if not aur:
        return None
    return aur["grid"].get((int(round(lo)) % 360, max(-90, min(90, int(round(la))))), 0)


def path_risk(st, az, km, aur):
    mm, au = 0.0, None
    x = 0.0
    while x <= km:
        la, lo = dest(st[0], st[1], az, x)
        mm = max(mm, abs(mag_lat(la, lo)))
        a = aur_at(aur, la, lo)
        if a is not None:
            au = max(au or 0, a)
        x += 200
    return mm, au


def _seg(la1, lo1, la2, lo2, step):
    az, km = bearing_dist(la1, lo1, la2, lo2)
    pts, x = [], 0.0
    while x < km:
        pts.append(dest(la1, lo1, az, x)); x += step
    pts.append((la2, lo2))
    return pts, km


def skew_search(st, az0, km0, tla, tlo, aur):
    cand = []
    for d in range(5, 65, 5):
        for s in (1, -1):
            az = (az0 + s * d + 360) % 360
            best = None
            D = 1500
            while D <= km0 + 1000:
                pla, plo = dest(st[0], st[1], az, D)
                a, ka = _seg(st[0], st[1], pla, plo, 250)
                b, kb = _seg(pla, plo, tla, tlo, 250)
                tot = ka + kb
                D += 500
                if tot > km0 * 1.3:
                    continue
                pts = a + b
                if aur:
                    if max((aur_at(aur, la, lo) or 0) for la, lo in pts) >= 10:
                        continue
                elif max(abs(mag_lat(la, lo)) for la, lo in pts) >= 60:
                    continue
                if best is None or tot < best["km"]:
                    best = {"az": az, "off": s * d, "km": tot, "pts": pts}
            if best:
                cand.append(best)
    if not cand:
        return None
    cand.sort(key=lambda c: (abs(c["off"]), c["km"]))
    return cand[0]


def _detour(dkm):
    """遠回りの距離の書き方（100 km 未満は「ほとんどなし」）"""
    return "遠回りはほとんどなし" if dkm < 100 else f"遠回り約 {round(dkm / 100) * 100:,.0f} km"


def analyse(st, tla, tlo, aur):
    """方位の助言。戻り値は数値と、メールに載せる行（日本語）"""
    az, km = bearing_dist(st[0], st[1], tla, tlo)
    lp, lpkm = (az + 180) % 360, 2 * HALF - km
    mm, au = path_risk(st, az, km, aur)
    need = (au or 0) >= 10 if aur else mm >= 62
    sk = skew_search(st, az, km, tla, tlo, aur) if need else None
    rows = [("方位（自局から）", f"短経路 {az:.0f}°（{km:,.0f} km）／長経路 {lp:.0f}°（{lpkm:,.0f} km）")]
    if aur:
        rows.append(("オーロラ帯", f"短経路上の最大 {au or 0:.0f}%（経路の最高地磁気緯度 {mm:.0f}°）"
                     + ("。かかります" if need else "。かかりません")))
    else:
        rows.append(("オーロラ帯", f"予測を取得できず。経路の最高地磁気緯度 {mm:.0f}°で判断"
                     + ("（高いのでかかるおそれ）" if need else "")))
    if not need:
        rows.append(("おすすめの方位", f"短経路 {az:.0f}°"))
    elif sk:
        side = "右（時計回り）" if sk["off"] > 0 else "左（反時計回り）"
        rows.append(("おすすめの方位", f"ずらして {sk['az']:.0f}°（{side}に {abs(sk['off'])}°、{_detour(sk['km'] - km)}）。"
                                     "オーロラ帯を避けて曲がって届く経路の目安で、届く保証ではありません"))
    else:
        rows.append(("おすすめの方位", f"短経路 {az:.0f}° はオーロラ帯を通り、避ける方位が見つかりません。"
                                     f"長経路 {lp:.0f}° も候補です（判断はオペレーター）"))
    return {"az": az, "km": km, "lp": lp, "lpkm": lpkm, "mag": mm, "aur": au, "need": need, "skew": sk, "rows": rows}


# ---------------------------------------------------------------- 地図（正距方位図）
def _xy(st, la, lo):
    az, km = bearing_dist(st[0], st[1], la, lo)
    r = km / HALF
    return r * math.sin(az * R), r * math.cos(az * R)


def draw(st, my_grid, tla, tlo, label, res, aur) -> bytes | None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Circle, Polygon
    except ImportError:
        return None
    fig, ax = plt.subplots(figsize=(5.2, 5.2), dpi=130)
    fig.patch.set_facecolor("#ffffff")
    ax.set_aspect("equal"); ax.axis("off")
    ax.add_patch(Circle((0, 0), 1.0, facecolor="#e6f0f8", edgecolor="#8aa6bf", lw=1))
    # 陸地
    try:
        rings = json.loads(LAND.read_text(encoding="utf-8"))["rings"]
    except (OSError, ValueError, KeyError):
        rings = []
    for ring in rings:
        pts = [_xy(st, la, lo) for lo, la in ring]
        jump = any(math.hypot(a[0] - b[0], a[1] - b[1]) > 0.25 for a, b in zip(pts, pts[1:]))
        if not jump and len(pts) > 2:
            ax.add_patch(Polygon(pts, closed=True, facecolor="#cfd8c4", edgecolor="#9aa88e", lw=0.4))
        else:
            seg = [pts[0]]
            for a, b in zip(pts, pts[1:]):
                if math.hypot(a[0] - b[0], a[1] - b[1]) > 0.25:
                    if len(seg) > 1:
                        ax.plot(*zip(*seg), color="#9aa88e", lw=0.4)
                    seg = [b]
                else:
                    seg.append(b)
            if len(seg) > 1:
                ax.plot(*zip(*seg), color="#9aa88e", lw=0.4)
    # オーロラ帯
    if aur:
        xs, ys, cs = [], [], []
        for (lo, la), a in aur["grid"].items():
            if a >= 10:
                x, y = _xy(st, la, lo if lo <= 180 else lo - 360)
                xs.append(x); ys.append(y); cs.append("#d9534f" if a >= 30 else "#3cb371")
        if xs:
            ax.scatter(xs, ys, s=3, c=cs, alpha=0.45, linewidths=0, zorder=2)
    # 距離の輪と方位
    for km in (5000, 10000, 15000):
        ax.add_patch(Circle((0, 0), km / HALF, fill=False, edgecolor="#9fb3c6", lw=0.5, ls=(0, (3, 3))))
        ax.text(0.01, km / HALF + 0.01, f"{km // 1000}k km", fontsize=6, color="#6b7f92")
    for a in range(0, 360, 30):
        ax.text(1.07 * math.sin(a * R), 1.07 * math.cos(a * R), f"{a}", fontsize=7, ha="center", va="center", color="#40566b")
    # 経路
    tx, ty = _xy(st, tla, tlo)
    lpx, lpy = math.sin(res["lp"] * R), math.cos(res["lp"] * R)
    ax.plot([0, lpx], [0, lpy], color="#7d8b99", lw=1.4, ls=(0, (5, 4)), zorder=3)
    ax.plot([math.sin(res["az"] * R), tx], [math.cos(res["az"] * R), ty], color="#7d8b99", lw=1.4, ls=(0, (5, 4)), zorder=3)
    ax.plot([0, tx], [0, ty], color="#f0a020", lw=2.4, zorder=4)
    if res.get("skew"):
        px = [_xy(st, la, lo) for la, lo in res["skew"]["pts"]]
        ax.plot(*zip(*px), color="#1fa8d6", lw=2.2, zorder=5)
    ax.plot([0], [0], marker="*", color="#1d2733", ms=11, zorder=6)
    ax.plot([tx], [ty], marker="o", color="#f0a020", mec="#ffffff", ms=8, zorder=6)
    ax.text(tx + 0.03, ty + 0.03, label, fontsize=9, fontweight="bold", color="#1d2733", zorder=7,
            bbox=dict(boxstyle="round,pad=0.2", fc="#ffffff", ec="none", alpha=0.8))
    # 凡例
    lg = [("short path", "#f0a020", "-"), ("skewed (avoid aurora)", "#1fa8d6", "-"), ("long path", "#7d8b99", "--"),
          ("aurora >=30%", "#d9534f", "."), ("aurora 10-30%", "#3cb371", ".")]
    for i, (t, c, s) in enumerate(lg):
        y = -1.12 - i * 0.075
        if s == ".":
            ax.plot([-1.08], [y], marker="s", color=c, ms=5, alpha=0.6)
        else:
            ax.plot([-1.13, -1.03], [y, y], color=c, lw=2, ls=s)
        ax.text(-0.99, y, t, fontsize=6.5, va="center", color="#33475b")
    fc = (aur or {}).get("fc", "")
    ax.text(1.15, -1.45, f"center {my_grid} (azimuthal equidistant)\nOVATION {fc[:16].replace('T', ' ')} UTC" if fc
            else f"center {my_grid} (azimuthal equidistant)\nOVATION: not available", fontsize=6, ha="right", va="bottom", color="#6b7f92")
    ax.set_xlim(-1.2, 1.2); ax.set_ylim(-1.5, 1.15)
    fig.tight_layout(pad=0.2)
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def for_notice(n: dict, aur, op: dict | None = None) -> dict | None:
    """通知1件ぶんの方位の助言と地図。位置が分からなければ None。
    op は運用中のペディションの予定（advice.find_op の結果）。運用地が分かればそれを使う（見立ての欄と同じ位置）"""
    my_grid = os.environ.get("MY_GRID", "PM95RN")
    st = grid_ll(my_grid)
    ent = n.get("entity")
    pos = grid_ll(n.get("grid") or "")
    how = "グリッド"
    if not pos and op and op.get("lat") is not None and op.get("lon") is not None:
        pos, how = (float(op["lat"]), float(op["lon"])), "ペディションの運用地"
    if not pos and ent is not None and ent.lat is not None and ent.lon is not None:
        pos, how = (ent.lat, ent.lon), "エンティティの代表位置（cty.dat）"
    if not st or not pos:
        return None
    res = analyse(st, pos[0], pos[1], aur)
    res["rows"].append(("位置の根拠", how))
    try:
        res["png"] = draw(st, my_grid, pos[0], pos[1], n.get("dx") or getattr(ent, "prefix", ""), res, aur)
    except Exception:  # noqa: BLE001
        res["png"] = None
    return res


# ---------------------------------------------------------------- PC 側の通知（dxcc_notify.py・dxscape_watch.py）用（2026-12-10 追加）
PHONE_URL = "https://ja1bbe.github.io/ja1bbe-iono/m.html"
_AUR = {"data": None, "t": 0.0, "busy": False}


def phone_url(call: str) -> str:
    """スマートフォン版の宇宙天気（その局を入れた状態で開く）"""
    from urllib.parse import quote
    return f"{PHONE_URL}?dx={quote((call or '').upper(), safe='/')}"


def _refresh_aurora():
    import time
    try:
        d = load_aurora(timeout=30)
        if d:
            _AUR["data"], _AUR["t"] = d, time.time()
    finally:
        _AUR["busy"] = False


def cached_aurora(max_age=600):
    """OVATION を10分ごとに裏で取り直し、手元の最新を返す（待たない。まだ無ければ None）。
    受信処理を止めないよう、取得は別スレッドで行う。1時間より古いものは使わない"""
    import threading, time
    now = time.time()
    if now - _AUR["t"] > max_age and not _AUR["busy"]:
        _AUR["busy"] = True
        threading.Thread(target=_refresh_aurora, daemon=True).start()
    return _AUR["data"] if now - _AUR["t"] < 3600 else None


def recommend(st, tla, tlo, how):
    """通知1件ぶんの「おすすめの方位」。st, (tla, tlo) は (緯度, 東経)。how は位置の根拠の文字列"""
    res = analyse(st, tla, tlo, cached_aurora())
    az, lp, sk = res["az"], res["lp"], res["skew"]
    if not res["need"]:
        short = f"短経路 {az:.0f}°（オーロラ帯にかかりません）"
    elif sk:
        side = "右" if sk["off"] > 0 else "左"
        short = (f"ずらして {sk['az']:.0f}°（短経路 {az:.0f}° から{side}に {abs(sk['off'])}°、{_detour(sk['km'] - res['km'])}。"
                 f"短経路はオーロラ帯を通ります）")
    else:
        short = f"短経路 {az:.0f}° はオーロラ帯を通り、避ける方位が見つかりません。長経路 {lp:.0f}° も候補"
    res["line"] = f"おすすめの方位: {short}\n  位置: {how}"
    res["rows"].append(("位置の根拠", how))
    return res


def rows_html(rows, font=""):
    """メールの HTML に入れる表（方位／オーロラ帯／おすすめの方位／位置の根拠）"""
    import html as _h
    out = ""
    for k, v in rows:
        strong = k == "おすすめの方位"
        out += (f'<tr><td style="{font}padding:6px 10px 6px 0;border-top:1px solid #D5DAE1;font-size:12px;color:#5A6573;'
                f'vertical-align:top;white-space:nowrap;">{_h.escape(k)}</td>'
                f'<td style="{font}padding:6px 0;border-top:1px solid #D5DAE1;font-size:{14 if strong else 13}px;'
                f'{"font-weight:800;color:#1F4E8C;" if strong else "color:#1C2430;"}">{_h.escape(v)}</td></tr>')
    return (f'<div style="{font}font-size:15px;font-weight:800;color:#1C2430;">方位とオーロラ帯（検証中）</div>'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:4px;">{out}</table>')
