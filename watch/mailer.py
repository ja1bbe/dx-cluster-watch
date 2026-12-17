"""全バンドNEW通知のHTMLメール（起源ラベル付き、Kp・太陽風速度のグラフ付き）。

IC-7850運用時の通知と同じ形にそろえるため、件名は
  [起源] 全バンドNEW <コール> <バンド> FT8 ...
とし、本文の先頭に起源ごとに色分けしたラベルを置く。
既存の通知システムのHTML生成部分があれば、build_html() をそちらに差し替えてよい。
"""
from __future__ import annotations

import datetime as dt
import html
import urllib.parse
import io
import json
import os
import smtplib
import ssl
import urllib.request

import callcheck
import spotkind
import advice
import pathmap
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

UTC = dt.timezone.utc
JST = dt.timezone(dt.timedelta(hours=9))

KP_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
# dxcc_notify.py と同じ取得先（リアルタイム太陽風、1分値）
SW_URL = "https://services.swpc.noaa.gov/json/rtsw/rtsw_wind_1m.json"

# 自局受信は青系、クラスターは赤・橙系
LABEL_COLORS = {
    "IC-7850": "#1f6fb2",
    "IC-7851": "#2a8fd6",
    "SDR": "#4fa3e0",
    "DXSCAPE": "#c0392b",
    "DXSummit": "#e67e22",
    "PSK": "#2e86c1",
    "DX Summit": "#e67e22",
}
CLUSTER_SOURCES = ("DXSCAPE", "DXSummit", "DX Summit")


def label_color(source: str) -> str:
    for key, color in LABEL_COLORS.items():
        if source.startswith(key):  # 「SDR-湯河原」なども SDR の色
            return color
    return "#555555"


# ---------------------------------------------------------------- 宇宙天気
def _get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "dx-cluster-watch"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def _t(s) -> dt.datetime:
    s = str(s).replace("T", " ")[:19]
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)


def _series(url: str, field: str) -> list[tuple[dt.datetime, float]]:
    """NOAAのJSONを読む（先頭行が見出しの配列形式／オブジェクト配列形式の両方に対応）。"""
    data = _get_json(url)
    out: list[tuple[dt.datetime, float]] = []
    if not data:
        return out
    if isinstance(data[0], list):
        head = [str(h).lower() for h in data[0]]
        ti, vi = head.index("time_tag"), head.index(field)
        rows = [(r[ti], r[vi]) for r in data[1:]]
    else:
        low = [{str(k).lower(): v for k, v in r.items()} for r in data]
        rows = [(r.get("time_tag"), r.get(field)) for r in low]
    for t, v in rows:
        try:
            out.append((_t(t), float(v)))
        except (TypeError, ValueError):
            pass
    return out


def _rtsw_series(url: str, field: str) -> list[tuple[dt.datetime, float]]:
    """RTSW（オブジェクトの配列。新しい順のことがあり、複数の衛星の値が混ざる）を読む。
    active の項目があれば、現在使われている衛星（active=true）の値だけを使い、時刻順に並べる。"""
    data = _get_json(url)
    rows = [{str(k).lower(): v for k, v in r.items()} for r in data if isinstance(r, dict)]
    if any("active" in r for r in rows):
        rows = [r for r in rows if r.get("active") in (True, "true", 1)]
    out: dict[dt.datetime, float] = {}
    for r in rows:
        try:
            out[_t(r.get("time_tag"))] = float(r.get(field))
        except (TypeError, ValueError):
            pass
    return sorted(out.items())


def fetch_space_weather() -> dict:
    sw: dict = {"kp": [], "speed": [], "error": ""}
    try:
        sw["kp"] = _series(KP_URL, "kp")
    except Exception as e:  # noqa: BLE001
        sw["error"] += f"Kp取得失敗: {e} "
    try:
        sw["speed"] = _rtsw_series(SW_URL, "proton_speed")
    except Exception as e:  # noqa: BLE001
        sw["error"] += f"太陽風取得失敗: {e}"
    return sw


def make_charts(sw: dict) -> list[tuple[str, bytes]]:
    """グラフはPNGで本文に埋め込む（GmailはSVGやdata URIを表示しないため）。
    GitHubの実行環境には日本語フォントがないので、グラフ内の文字は英語にする。"""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.dates as mdates
        import matplotlib.pyplot as plt
    except ImportError:
        return []
    now = dt.datetime.now(UTC)
    charts: list[tuple[str, bytes]] = []

    kp = [(t, v) for t, v in sw["kp"] if now - t <= dt.timedelta(days=3)]
    if kp:
        fig, ax = plt.subplots(figsize=(6, 2.2), dpi=110)
        colors = ["#2e8b57" if v < 4 else "#e0a800" if v < 5 else "#c0392b" for _, v in kp]
        ax.bar([t for t, _ in kp], [v for _, v in kp], width=0.11, align="edge", color=colors)
        ax.axhline(4, ls="--", lw=0.8, color="gray")
        ax.set_ylim(0, 9)
        ax.set_title("Planetary Kp (last 3 days, UTC)", fontsize=9)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%m/%d %H", tz=UTC))
        ax.tick_params(labelsize=7)
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png")
        plt.close(fig)
        charts.append(("kp", buf.getvalue()))

    sp = [(t, v) for t, v in sw["speed"] if now - t <= dt.timedelta(hours=24)]
    if sp:
        fig, ax = plt.subplots(figsize=(6, 2.2), dpi=110)
        ax.plot([t for t, _ in sp], [v for _, v in sp], lw=1.0, color="#1f6fb2")
        ax.axhline(500, ls="--", lw=0.8, color="gray")
        ax.set_title("Solar wind speed, km/s (last 24 h, UTC)", fontsize=9)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=UTC))
        ax.tick_params(labelsize=7)
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png")
        plt.close(fig)
        charts.append(("speed", buf.getvalue()))
    return charts


# ---------------------------------------------------------------- メール本文
def subject(n: dict, test: bool = False) -> str:
    # dxscape_watch.py と同じ形: [起源] 印 バンド コール (エンティティ)
    # 印は dxcc_notify.SUBJECT_MARK['ATNO'] と同じものを、リポジトリ変数 ATNO_MARK に入れておく
    mark = os.environ.get("ATNO_MARK") or "全バンド初"
    if n.get("suspect"):   # 裏付けの無い、パイレーツの疑いがある受信（pirate.py）。全バンド初の印は付けない
        s = f"[PSK]［要確認］{n['band']} {n['dx'] or n['entity'].name}（パイレーツの可能性）"
        return ("【試験】" if test else "") + s
    if n.get("miscall"):   # 1文字違いのコールが PSK Reporter で受信されている（callcheck.py）。全バンド初の印は付けない
        s = f"[{n['source']}]［要確認］{n['band']} {n['dx']}（{n['miscall']['cand']} の誤りの可能性）"
        return ("【試験】" if test else "") + s
    if n.get("confirmed"):
        mark = f"{mark}（確認済み）"
    if n.get("rare_call"):   # 交信済みのエンティティでも、見張りの一覧（RARE_CALLS）に入れた珍しいコール（rare_watch.py）
        mark = "珍局"
    if n["source"] == "PSK":   # 相手のコールサインが分かればそれも、分からなければエンティティ名だけ
        s = (f"[PSK] {mark} {n['band']} {n['dx']} ({n['entity'].name})（日本で受信）" if n.get("dx")
             else f"[PSK] {mark} {n['band']} {n['entity'].name}（日本で受信）")
    else:
        s = (f"[{n['source']}] {mark} {n['band']} {n['dx']} ({n['entity'].name})"
             + spotkind.subject_tail(n.get("comment", ""), n.get("spotter", "")))
    return ("【試験】" if test else "") + s


def _history_text(n: dict) -> str:
    items = []
    for src, iso in n.get("history", []):
        try:
            items.append(f"{src} {dt.datetime.fromisoformat(iso).astimezone(UTC):%H:%M}")
        except (TypeError, ValueError):
            items.append(src)
    return " → ".join(items) + "（UTC）" if items else ""


def _hm(iso) -> str:
    try:
        return dt.datetime.strptime(iso, "%Y-%m-%dT%H:%MZ").strftime("%H:%M")
    except (TypeError, ValueError):
        return "-"


def build_html(n: dict, sw: dict, cids: dict[str, str], ops: list[dict] | None = None) -> str:
    e = html.escape
    ent = n["entity"]
    t: dt.datetime = n["time"]
    color = label_color(n["source"])
    kind = "クラスター（JA局のスポット）" if n["source"].startswith(CLUSTER_SOURCES) else "自局受信"
    kp_now = f"{sw['kp'][-1][1]:.2f}" if sw.get("kp") else "取得できず"
    sp_now = f"{sw['speed'][-1][1]:.0f} km/s" if sw.get("speed") else "取得できず"

    psk = n.get("psk")
    if psk:
        kind = "日本の局の受信（PSK Reporter）"
        per = [f"{x['band']}：大区画 {'・'.join(x.get('f') or []) or '-'}、日本の局 最大{x.get('ja', '-')}局・"
               + (f"見張りで{x.get('s', '-')}分間受信" if x.get("live") else f"抜き取り{x.get('s', '-')}回")
               + (f"、{x['snr']} dB" if x.get("snr") is not None else "") + f"（最後 {x['t']:%H:%M} UTC）" for x in psk]
        calls = [f"{x['band']}：{c['c']}"
                 + (f"　{c['khz']:.1f} kHz" if c.get("khz") else "")
                 + f"（日本の局 {c.get('ja', '-')}局、{_hm(c.get('t'))} UTC）"
                 for x in psk for c in (x.get("calls") or [])]
        rows = [
            ("エンティティ", f"{ent.name}（{ent.prefix}、{ent.cont}）"),
        ] + [("受信した局" if i == 0 else "", v) for i, v in enumerate(calls)] + [
            ("受信したバンド", n["band"]),
            ("最後に受信", f"{t:%H:%M} UTC（{t.astimezone(JST):%H:%M} JST）ごろの抜き取り"),
        ] + [("バンドごと" if i == 0 else "", v) for i, v in enumerate(per)] + [
            ("通知したPC", "GitHub（PSK の受信は常時）"),
            ("捉えた起源", "PSK Reporter（日本の局の受信を、JA1BBE が20分ごとに8分間抜き取り）"),
            ("最新のKp", kp_now), ("太陽風速度", sp_now),
        ]
    else:
        rows = [
        ("コール", n["dx"]),
        ("エンティティ", f"{ent.name}（{ent.prefix}、{ent.cont}）"),
        ("周波数", f"{n['khz']:.1f} kHz（{n['band']}, FT8）"),
        ("スポット時刻", f"{t:%H:%M} UTC（{t.astimezone(JST):%H:%M} JST）"),
        ("コメント", n.get("comment") or "-"),
        ("スポッター", n.get("spotter") or "-"),
        ] + spotkind.rows(n.get("comment", ""), n.get("spotter", "")) + [   # 受信のみ・交信の報告（spotkind.py）
        ("通知したPC", "GitHub（IC-7850停止中の代行）"),
        ]
        hist = _history_text(n)
        if hist:
            rows.append(("捉えた起源", hist))
        rows += [("最新のKp", kp_now), ("太陽風速度", sp_now)]

    table = "".join(
        f'<tr><td style="padding:4px 10px;color:#666;white-space:nowrap">{e(k)}</td>'
        f'<td style="padding:4px 10px">{e(v)}</td></tr>'
        for k, v in rows
    )
    try:
        adv = advice.rows(n, ops or [])
    except Exception:
        adv = []
    adv_html = ""
    if adv:
        adv_tbl = "".join(
            f'<tr><td style="padding:4px 10px;color:#666;white-space:nowrap">{e(k)}</td>'
            f'<td style="padding:4px 10px">{e(v)}</td></tr>'
            for k, v in adv
        )
        adv_html = (f'<h3 style="margin:14px 0 4px;font-size:15px">見立て（検証中）</h3>'
                    f'<table style="border-collapse:collapse;font-size:14px">{adv_tbl}</table>'
                    f'<p style="font-size:small;color:#666;margin:4px 0 0">スポットの時刻の、両端の昼夜の境目からの時間です。'
                    f'太陽の位置は簡易の式で計算しています。開いている保証ではありません。</p>')
    imgs = "".join(
        f'<div style="margin-top:8px"><img src="cid:{cid}" alt="{e(name)}" style="max-width:100%"></div>'
        for name, cid in cids.items() if name != "pathmap"
    )
    # 方位の地図とおすすめの方位（2026-12-10 追加。pathmap.py）
    pm = n.get("pathmap")
    pm_html = ""
    if pm:
        pm_tbl = "".join(
            f'<tr><td style="padding:4px 10px;color:#666;white-space:nowrap;vertical-align:top">{e(k)}</td>'
            f'<td style="padding:4px 10px">{e(v)}</td></tr>' for k, v in pm["rows"])
        pm_img = (f'<div style="margin-top:6px"><img src="cid:{cids["pathmap"]}" alt="方位の地図" style="max-width:100%;width:520px"></div>'
                  if "pathmap" in cids else "")
        pm_html = (f'<h3 style="margin:14px 0 4px;font-size:15px">方位とオーロラ帯（検証中）</h3>'
                   f'<table style="border-collapse:collapse;font-size:14px">{pm_tbl}</table>{pm_img}'
                   f'<p style="font-size:small;color:#666;margin:4px 0 0">自局を中心にした地図です（中心からの方向が方位、距離は中心からの距離）。'
                   f'黄色の線が短経路、紫の点線がオーロラ帯を避けて曲がる経路の目安、水色の点線が長経路。'
                   f'紺が昼の海、黒が夜（太陽高度 −6° 以下）、紫がかった帯が薄明で、スポットの時刻の状態です。'
                   f'緑・赤はオーロラ帯（NOAA OVATION の予測）。橙の点線が地磁気緯度 ±60°（静穏時のオーロラ帯の赤道側の縁の目安）、'
                   f'白い点線が 0°・±30°・±70°（地磁気を双極子で近似）。'
                   f'どの方位で呼ぶかは、オペレーターの判断です。</p>')
    err = f'<p style="color:#999;font-size:12px">{e(sw["error"])}</p>' if sw.get("error") else ""
    # 裏付けの確認（パイレーツの疑いがあるエンティティだけ。pirate.py、2026-12-16 追加）
    title, vf_html = ("珍局（見張りの一覧）" if n.get("rare_call") else "全バンド初"), ""
    vf = n.get("verify")
    mc = n.get("miscall")
    if mc:
        title = "要確認（コールの誤りの可能性）"
        vf_html = (f'<div style="background:#fff4e0;padding:6px 10px;border-radius:4px;margin:4px 0 8px;font-size:14px">'
                   f'{e(callcheck.note(n["dx"], mc))}</div>')
    if vf:
        vf_tbl = "".join(
            f'<tr><td style="padding:4px 10px;color:#666;white-space:nowrap">{e(k)}</td>'
            f'<td style="padding:4px 10px">{e(v)}</td></tr>' for k, v in vf["rows"])
        if n.get("suspect"):
            title = "要確認（パイレーツの可能性）"
            head = ("ペディションの登録も、DXクラスターのスポットもありません。パイレーツ（なりすまし）の可能性があります。"
                    "このエンティティの要確認の通知は1日1回だけです。あとで裏付けが取れたら「全バンド初（確認済み）」で知らせます。")
            box = "#fdecea"
        else:
            title = "全バンド初（確認済み）" if n.get("confirmed") else "全バンド初"
            head = f"パイレーツの疑いがあるエンティティのため確かめました。裏付け：{vf['basis']}。"
            box = "#eaf5ea"
        # 人が確かめるための QRZ.com のページ（2026-12-16 追加。自動の判定には使わない）
        qrz = ""
        if n.get("dx"):
            u = "https://www.qrz.com/db/" + urllib.parse.quote(n["dx"].upper(), safe="/")
            qrz = (f'<div style="font-size:14px;margin-top:6px">QRZ.com で確かめる：<a href="{e(u)}">{e(n["dx"])}</a>'
                   f'<span style="color:#666;font-size:12px">（ページが無い、または「パイレーツ」の書き込みがないかを見てください。'
                   f'ページがあっても本物とは限りません）</span></div>')
        vf_html = (f'<div style="background:{box};padding:6px 10px;border-radius:4px;margin:4px 0 8px">'
                   f'<div style="font-size:14px;margin-bottom:4px">{e(head)}</div>'
                   f'<table style="border-collapse:collapse;font-size:14px">{vf_tbl}</table>{qrz}</div>')
    note = (("日本の局が、このエンティティの信号を受信しました。"
             + ("「受信した局」の周波数は、ダイヤルではなく信号そのものの周波数です（FT8 なら、ダイヤル＋音の高さ）。"
                if any(x.get("calls") for x in psk) else "コールサインと周波数は分かりません。")
             + "WSJT-X の画面やクラスターで、いま出ている局を確かめてください。まれに誤った解読のことがあります。")
            if psk else "国内局のスポットです。誤ったコールサインの場合があります。")
    return f"""<html><body style="font-family:sans-serif">
<div><span style="background:{color};color:#fff;padding:3px 10px;border-radius:4px;font-weight:bold">{e(n['source'])}</span>
<span style="color:#666;margin-left:8px">{e(kind)}</span></div>
<h2 style="margin:10px 0 6px">{e(title)}　{e(n['band'])} {e(n['dx'] or ent.name)}</h2>
{vf_html}<table style="border-collapse:collapse;font-size:14px">{table}</table>
<p style="font-size:small;color:#666">{e(note)}</p>
{pm_html}{adv_html}{imgs}{err}
</body></html>"""


def build_message(n: dict, sw: dict, charts, sender: str, to: str, test: bool,
                  ops: list[dict] | None = None) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject(n, test)
    msg["From"] = sender
    msg["To"] = to
    if n.get("psk"):
        p = n["psk"]
        text = (f"{subject(n, test)}\n{n['entity'].name}  {n['band']}  最後 {n['time']:%H:%M} UTC\n"
                + "".join(f"{x['band']}：{c['c']}" + (f"  {c['khz']:.1f} kHz" if c.get("khz") else "") + "\n"
                          for x in p for c in (x.get("calls") or []))
                + "\n".join(f"{x['band']}：大区画 {'・'.join(x.get('f') or []) or '-'}、日本の局 最大{x.get('ja', '-')}局" for x in p))
    else:
        text = f"{subject(n, test)}\n{n['entity'].name}  {n['khz']:.1f} kHz  {n['time']:%H:%M} UTC"
    if n.get("miscall"):
        text += "\n\n" + callcheck.note(n["dx"], n["miscall"])
    if n.get("verify"):
        text += "\n" + "".join(f"\n{k}：{v}" for k, v in n["verify"]["rows"])
        if n.get("dx"):
            text += f"\nQRZ.com：https://www.qrz.com/db/{urllib.parse.quote(n['dx'].upper(), safe='/')}"
    try:
        text += "".join(f"\n{k}：{v}" for k, v in advice.rows(n, ops or []))
    except Exception:
        pass
    pm = n.get("pathmap")
    if pm:
        text += "".join(f"\n{k}：{v}" for k, v in pm["rows"])
        if pm.get("png"):
            charts = list(charts) + [("pathmap", pm["png"])]
    msg.set_content(text)
    cids = {name: make_msgid(domain="dx-cluster-watch")[1:-1] for name, _ in charts}
    msg.add_alternative(build_html(n, sw, cids, ops), subtype="html")
    html_part = msg.get_payload()[1]
    for name, png in charts:
        html_part.add_related(png, "image", "png", cid=f"<{cids[name]}>")
    return msg


def send_all(notices: list[dict], dry_run: bool = False, outdir: Path = Path("out"),
             test: bool = False) -> None:
    if not notices:
        return
    sw = fetch_space_weather()
    charts = make_charts(sw)
    ops = advice.load_ops()
    aur = pathmap.load_aurora()
    for n in notices:
        try:
            n["pathmap"] = pathmap.for_notice(n, aur, advice.find_op(ops, n.get("dx", ""), n["time"]))
        except Exception as e:  # noqa: BLE001  地図が作れなくても通知は送る
            print(f"方位の地図を作れませんでした: {e}")
    sender = os.environ.get("GMAIL_USER", "dry-run@example.invalid")
    to = os.environ.get("MAIL_TO", sender)
    msgs = [build_message(n, sw, charts, sender, to, test, ops) for n in notices]
    if dry_run:
        outdir.mkdir(parents=True, exist_ok=True)
        for i, m in enumerate(msgs, 1):
            (outdir / f"notice_{i:02d}.eml").write_bytes(bytes(m))
        print(f"{len(msgs)}件のメールを {outdir} に保存（送信なし）")
        return
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ctx) as s:
        s.login(os.environ["GMAIL_USER"], os.environ["GMAIL_APP_PASSWORD"])
        for m in msgs:
            s.send_message(m)
    print(f"{len(msgs)}件の通知を送信")
