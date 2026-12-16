"""パイレーツ（なりすまし）の疑いがあるエンティティの裏付け確認（2026-12-16 追加）。

PSK Reporter で日本の局が受信した全バンド未交信のエンティティのうち、「見張りの一覧」にあるもの
（最初は北朝鮮 P5 だけ）は、次の3つを確かめてから知らせる。

  1. ペディションの登録：ADXO（ops.json）に、そのコールかそのエンティティの運用が今日の日付で載っている
  2. DXクラスターの裏付け：DX Summit に、同じコール（コールが分からなければ同じエンティティ）の
     スポットが直近60分にある（日本以外の局のスポットを先に挙げる）
  3. 続けて聞こえるか：PSK Reporter の抜き取り2回以上で受信している（参考。これだけでは裏付けにしない）

1 か 2 があれば、いつもの「全バンド初」で知らせ、本文に裏付けを書く。
どちらも無ければ、件名を「［要確認］…（パイレーツの可能性）」にして、そのエンティティは1日1回だけ知らせる。
その後に裏付けが取れたら、「全バンド初（確認済み）」で知らせ直す。

一覧はリポジトリ変数で変えられる（カンマ区切り）。
  PIRATE_WATCH  見張るエンティティ名（cty.dat の名前。既定は DPR of Korea）
  PIRATE_TRUST  確認しなくてよいコール（本物と分かったもの）
  PIRATE_NEVER  知らせないコール（パイレーツと分かったもの）
"""
from __future__ import annotations

import datetime as dt
import os

UTC = dt.timezone.utc
JST = dt.timezone(dt.timedelta(hours=9))
SPOT_WINDOW_MIN = 60


def _set(env: str, default: str = "") -> set[str]:
    return {x.strip() for x in (os.environ.get(env) or default).split(",") if x.strip()}


WATCH = _set("PIRATE_WATCH", "DPR of Korea")
TRUST = {c.upper() for c in _set("PIRATE_TRUST")}
NEVER = {c.upper() for c in _set("PIRATE_NEVER")}


def watched(name: str) -> bool:
    return name in WATCH


def _op_for(ops: list[dict], cty, name: str, call: str, now: dt.datetime) -> dict | None:
    """そのコール、またはそのエンティティの、今日の日付を含む運用"""
    day = now.astimezone(UTC).date().isoformat()
    call = (call or "").upper()
    for o in ops:
        if not (o.get("start", "") <= day <= o.get("end", "9999")):
            continue
        oc = str(o.get("call", "")).upper()
        if call and (call == oc or call.split("/")[0] == oc):
            return o
        ent = cty.lookup(oc)
        if ent is not None and ent.name == name:
            return o
    return None


def _spots_for(spots: list[dict], cty, name: str, call: str, now: dt.datetime) -> list[dict]:
    out = []
    for s in spots:
        t = s.get("time")
        if not t or now - t > dt.timedelta(minutes=SPOT_WINDOW_MIN) or t - now > dt.timedelta(minutes=2):
            continue
        dx = str(s.get("dx", "")).upper()
        if call:
            if dx != call.upper():
                continue
        else:
            ent = cty.lookup(dx)
            if ent is None or ent.name != name:
                continue
        out.append(s)
    # 日本以外の局のスポットを先に（日本の局どうしの見間違いの連鎖を避けるため）
    def is_ja(s):
        e = cty.lookup(s.get("spotter", ""))
        return e is not None and e.name == "Japan"
    out.sort(key=lambda s: (is_ja(s), -(s["time"].timestamp())))
    return out


def check(cty, name: str, call: str, hs: list[dict], ops: list[dict], spots: list[dict] | None,
          now: dt.datetime) -> dict:
    """結果: {"ok": 裏付けあり, "rows": [(項目, 結果), ...], "basis": 裏付けの短い説明}"""
    rows: list[tuple[str, str]] = []
    basis = []
    if call and call.upper() in TRUST:
        rows.append(("確認しなくてよいコール", f"{call}（PIRATE_TRUST に登録済み）"))
        return {"ok": True, "rows": rows, "basis": "登録済みのコール"}

    op = _op_for(ops, cty, name, call, now)
    if op:
        rows.append(("ペディションの登録", f"あり：{op.get('call')}（{op.get('start', '?')}〜{op.get('end', '?')}、ADXO）"))
        basis.append(f"ペディション {op.get('call')}")
    else:
        rows.append(("ペディションの登録", "なし（ADXO に今日の運用が載っていない）"))

    if spots is None:
        rows.append(("DXクラスター", "確かめられず（DX Summit を取得できなかった）"))
    else:
        sp = _spots_for(spots, cty, name, call, now)
        if sp:
            s = sp[0]
            rows.append(("DXクラスター", f"あり：{s['dx']} {s['khz']:.1f} kHz {s['time']:%H:%M} UTC、"
                                       f"スポッター {s['spotter']}（直近{SPOT_WINDOW_MIN}分に{len(sp)}件）"))
            basis.append(f"DX Summit {len(sp)}件")
        else:
            what = call or f"{name} のコール"
            rows.append(("DXクラスター", f"なし（DX Summit に直近{SPOT_WINDOW_MIN}分の {what} のスポットが無い）"))

    n_s = max((int(x.get("s") or 0) for x in hs), default=0)
    rows.append(("続けて聞こえるか", f"抜き取り{n_s}回で受信" + ("" if n_s >= 2 else "（1回だけ）") + "（参考）"))
    return {"ok": bool(basis), "rows": rows, "basis": "・".join(basis)}


def today_jst(now: dt.datetime) -> str:
    return now.astimezone(JST).date().isoformat()
