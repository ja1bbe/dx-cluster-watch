"""珍局の見張り（隙間なく）。2026-12-16 追加。

propagation の統計は「20分ごとに8分」の抜き取りなので、短い時間だけ出る局を取りこぼすことがある。
この見張りは PSK Reporter の配信（日本の局が受信した報告）を切れ目なく受け取り、次のものだけを拾う。

  ・全バンド未交信のエンティティ
  ・見張りの一覧（リポジトリ変数 RARE_CALLS。カンマ区切りのコール。例: 4U1UN,4U1A）に入れたコール
    （エンティティとして交信済みでも知らせる。件名は「珍局」）

誤ったデコードで知らせないよう、直近15分に「日本の局2局以上」か「1局で2分以上にわたり3回以上」受信したものだけ。
知らせる流れは cluster_watch.py の PSK の通知と同じ（6時間に1回・P5 のパイレーツの確認・メールの形）。
統計（propagation の抜き取り）とは混ぜない。受信した日本の局のコールサインはメモリの中で数えるだけで、残さない。

GitHub Actions（rare.yml）で1時間ごとに起動し、約54分受け取る。知らせた記録は状態リポジトリの
rare_notified.json に書き、cluster_watch.py もそれを読んで二重に知らせないようにする。

  python watch/rare_watch.py --minutes 54 --state state/notified.json --cty state/cty.dat --state-repo state
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import subprocess
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cluster_watch as cw  # noqa: E402
import ctydat  # noqa: E402
import mailer  # noqa: E402

UTC = dt.timezone.utc
JAPAN = "339"                       # ADIF の国番号（日本）
BROKER, PORT = "mqtt.pskreporter.info", 1883
TOPIC = f"pskr/filter/v2/+/+/+/+/+/+/+/{JAPAN}"   # 受信局が日本
BANDS = {"160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m", "6m"}
KEEP_MIN = 60      # 覚えておく長さ
SURE_MIN = 15      # 確かさを判断する長さ
RARE_CALLS = {c.strip().upper() for c in (os.environ.get("RARE_CALLS") or "").split(",") if c.strip()}


class Watch:
    def __init__(self, cty, worked):
        self.cty, self.worked = cty, worked
        self.lock = threading.Lock()
        self.rep = defaultdict(list)    # (エンティティ名, バンド, コール) -> [(時刻, 受信局の番号, 受信局の大区画, kHz, SNR)]
        self.rx_ids: dict[str, int] = {}  # 受信局 → 番号（コールサインは外に出さない）
        self.count = 0
        self.ja_all = 0   # 日本の局が海外の局を受信した報告の総数（配信が届いているかの確認用）

    def add(self, m: dict) -> None:
        try:
            if str(m.get("ra", "")) != JAPAN or str(m.get("sa", "")) == JAPAN:
                return
            self.ja_all += 1
            band = str(m.get("b") or "").lower()
            if band not in BANDS:
                return
            call = str(m.get("sc") or "").upper()
            ent = self.cty.lookup(call)
            if ent is None or ent.name == "Japan":
                return
            rare = call in RARE_CALLS or call.split("/")[0] in RARE_CALLS
            if ent.name in self.worked and not rare:
                return
            t = dt.datetime.fromtimestamp(int(m.get("t") or time.time()), UTC)
            rc = str(m.get("rc") or "").upper()
            rf = str(m.get("rl") or "").upper()[:2]
            khz = float(m.get("f") or 0) / 1000 or None
            snr = m.get("rp")
        except (TypeError, ValueError):
            return
        with self.lock:
            rid = self.rx_ids.setdefault(rc, len(self.rx_ids))
            self.rep[(ent.name, band, call)].append((t, rid, rf, khz, snr))
            self.count += 1

    def sure_hits(self, now: dt.datetime) -> tuple[dict, dict]:
        """確かな受信だけを now.json の hits と同じ形にする。戻り値: (全バンド未交信の分, 見張りの一覧の分)"""
        atno: dict[str, list] = defaultdict(list)
        rare: dict[str, list] = defaultdict(list)
        with self.lock:
            for k in list(self.rep):
                self.rep[k] = [r for r in self.rep[k] if now - r[0] < dt.timedelta(minutes=KEEP_MIN)]
                if not self.rep[k]:
                    del self.rep[k]
            by_eb = defaultdict(list)
            for (name, band, call), rs in self.rep.items():
                by_eb[(name, band)].append((call, rs))
        for (name, band), lst in by_eb.items():
            for want_rare in (False, True):
                # 未交信のエンティティはコールを問わず全バンド初として、交信済みなら見張りの一覧のコールだけを珍局として
                if (name in self.worked) != want_rare:
                    continue
                cand = [(c, rs) for c, rs in lst
                        if not want_rare or c in RARE_CALLS or c.split("/")[0] in RARE_CALLS]
                calls, allrs = [], []
                for c, rs in cand:
                    recent = [r for r in rs if now - r[0] < dt.timedelta(minutes=SURE_MIN)]
                    rx = {r[1] for r in recent}
                    mins = {r[0].replace(second=0) for r in recent}
                    if len(rx) >= 2 or (len(recent) >= 3 and len(mins) >= 2):
                        khz = next((r[3] for r in reversed(rs) if r[3]), None)
                        calls.append({"c": c, "khz": khz, "ja": len({r[1] for r in rs}),
                                      "t": max(r[0] for r in rs).strftime("%Y-%m-%dT%H:%MZ")})
                        allrs += rs
                if not calls:
                    continue
                calls.sort(key=lambda x: (x["ja"], x["t"]), reverse=True)
                snrs = [r[4] for r in allrs if isinstance(r[4], (int, float))]
                hit = {"name": name, "last": max(r[0] for r in allrs).strftime("%Y-%m-%dT%H:%MZ"),
                       "s": len({r[0].replace(second=0) for r in allrs}), "ja": len({r[1] for r in allrs}),
                       "f": sorted({r[2] for r in allrs if r[2]}), "snr": max(snrs) if snrs else None,
                       "calls": calls[:3], "live": True}
                (rare if want_rare else atno)[band].append(hit)
        return atno, rare


def run_mqtt(w: Watch, stop: threading.Event) -> None:
    import paho.mqtt.client as mqtt

    def on_connect(cl, userdata, flags, rc, props=None):
        print(f"[PSKR] 接続しました（{rc}）")
        cl.subscribe(TOPIC)

    def on_message(cl, userdata, msg):
        try:
            w.add(json.loads(msg.payload))
        except ValueError:
            pass

    try:
        cl = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="", clean_session=True)
    except AttributeError:   # paho-mqtt 1.x
        cl = mqtt.Client()
    cl.on_connect, cl.on_message = on_connect, on_message
    cl.reconnect_delay_set(min_delay=5, max_delay=120)
    while not stop.is_set():
        try:
            cl.connect(BROKER, PORT, keepalive=60)
            cl.loop_start()
            while not stop.is_set():
                time.sleep(1)
            cl.loop_stop()
            cl.disconnect()
        except Exception as e:  # noqa: BLE001
            print(f"[PSKR] 接続できませんでした: {type(e).__name__}（30秒後に再試行）")
            stop.wait(30)


# ---------------------------------------------------------------- 状態（状態リポジトリ）
def git(repo: str | None, *a: str) -> bool:
    if not repo:
        return True
    r = subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True)
    return r.returncode == 0


def load_state(args) -> tuple[dict, dict]:
    """cluster_watch.py の記録に、見張りの記録を重ねたもの"""
    git(args.state_repo, "pull", "-q", "--rebase", "--autostash")
    sp = Path(args.state)
    try:
        state = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
    except ValueError:
        state = {}
    rp = sp.with_name("rare_notified.json")
    try:
        rare = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else {}
    except ValueError:
        rare = {}
    cw.merge_rare_state(state, rp)
    return state, rare


def save_state(args, rare: dict, log_rows: list) -> None:
    sp = Path(args.state)
    now = dt.datetime.now(UTC)
    # 2日より古い記録は捨てる（6時間の重複止めと、その日の「要確認」にしか使わない）
    rare = {k: v for k, v in rare.items()
            if (cw.parse_time(v.get("last_notified")) or now) > now - dt.timedelta(days=2)}
    sp.with_name("rare_notified.json").write_text(json.dumps(rare, ensure_ascii=False, indent=1), encoding="utf-8")
    if log_rows:
        lp = sp.with_name("rare_log.csv")
        new = not lp.exists()
        with lp.open("a", newline="", encoding="utf-8") as f:
            wr = csv.writer(f)
            if new:
                wr.writerow(["実行時刻UTC", "起源", "コール", "エンティティ", "バンド", "kHz", "スポッター", "結果"])
            wr.writerows(log_rows)
    if args.state_repo:
        git(args.state_repo, "add", "rare_notified.json", "rare_log.csv")
        if not git(args.state_repo, "diff", "--cached", "--quiet"):
            git(args.state_repo, "commit", "-q", "-m", f"rare {now:%Y-%m-%dT%H:%MZ}")
            for _ in range(3):
                if git(args.state_repo, "pull", "-q", "--rebase", "--autostash") and git(args.state_repo, "push", "-q"):
                    break
                time.sleep(5)


def check(args, w: Watch, dedup: dt.timedelta) -> int:
    now = dt.datetime.now(UTC)
    atno, rare_hits = w.sure_hits(now)
    if not atno and not rare_hits:
        return 0
    state, rare = load_state(args)
    before = {k: json.dumps(v, sort_keys=True, default=str) for k, v in state.items()}
    log_rows: list = []
    notices = []
    if atno:
        data = {"recent": {"bands": {b: {"hits": hs} for b, hs in atno.items()}}}
        got, _ = cw.psk_notices(w.cty, w.worked, state, now, dedup, log_rows, data=data)
        notices += got
    by_name = {e.name: e for e in w.cty.entities.values()}
    groups: dict[str, list] = defaultdict(list)
    for band, hs in rare_hits.items():
        for h in hs:
            for c in h["calls"]:
                groups[c["c"]].append({**h, "band": band, "t": cw.parse_time(h["last"]), "calls": [c]})
    for call, hs in groups.items():
        key = f"RARE|{call}"
        rec = state.setdefault(key, {"history": [], "last_notified": None})
        prev = cw.parse_time(rec.get("last_notified"))
        if prev and now - prev < dedup:
            continue
        rec["last_notified"] = now.isoformat(timespec="seconds")
        hs.sort(key=lambda x: int(x["band"].rstrip("m")), reverse=True)
        name = hs[0]["name"]
        bands = "・".join(x["band"] for x in hs)
        notices.append({"source": "PSK", "dx": call, "band": bands, "khz": None, "time": max(x["t"] for x in hs),
                        "entity": by_name[name], "comment": "", "spotter": "", "history": [], "psk": hs,
                        "rare_call": True})
        log_rows.append([now.isoformat(timespec="seconds"), "PSK見張り", call, name, bands, "", "", "珍局で通知"])
    # 「今日は通知済み」は毎分くり返し出るので残さない
    log_rows = [r for r in log_rows if "今日は通知済み" not in r[-1]]
    for r in log_rows:
        if r[1] == "PSK":
            r[1] = "PSK見張り"
    for k, v in state.items():   # この見張りが書き換えた記録だけを rare_notified.json に残す
        if k.startswith(("PSK|", "PIRATE|", "RARE|")) and json.dumps(v, sort_keys=True, default=str) != before.get(k):
            rare[k] = v
    if notices:
        for n in notices:
            print(f"{now:%H:%M}Z 通知: [{n['source']}] {'珍局' if n.get('rare_call') else '全バンド初'} {n['band']}"
                  if args.quiet_log else f"{now:%H:%M}Z 通知: {n['dx']} {n['band']} {n['entity'].name}")
        mailer.send_all(notices, dry_run=args.dry_run, outdir=Path(args.outdir),
                        test=args.test or os.environ.get("WATCH_TEST") == "true")
    if notices or log_rows:
        save_state(args, rare, log_rows)
    return len(notices)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--minutes", type=float, default=54, help="受け取る長さ（分）")
    ap.add_argument("--state", default="state/notified.json")
    ap.add_argument("--state-repo", default="", help="状態リポジトリのフォルダ（知らせたら git で保存する）")
    ap.add_argument("--cty", default="state/cty.dat")
    ap.add_argument("--worked-file")
    ap.add_argument("--pretend-unworked", default="")
    ap.add_argument("--dedup-min", type=int, default=360)
    ap.add_argument("--check-sec", type=int, default=60, help="確かな受信を確かめる間隔（秒）")
    ap.add_argument("--quiet-log", action="store_true", help="公開ログ用：コールやエンティティを出さない")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--test", action="store_true")
    args = ap.parse_args()

    cty = ctydat.load(Path(args.cty))
    w = Watch(cty, cw.load_worked(args))
    stop = threading.Event()
    threading.Thread(target=run_mqtt, args=(w, stop), daemon=True).start()
    t_end = time.time() + args.minutes * 60
    dedup = dt.timedelta(minutes=args.dedup_min)
    total = 0
    print(f"[見張り] {args.minutes:.0f}分間受け取ります（見張りの一覧 {len(RARE_CALLS)}局）")
    while time.time() < t_end:
        time.sleep(min(args.check_sec, max(1, t_end - time.time())))
        try:
            total += check(args, w, dedup)
        except Exception as e:  # noqa: BLE001  1回の失敗で見張りを止めない
            print(f"[見張り] 確認で失敗: {type(e).__name__}: {e}", file=sys.stderr)
    stop.set()
    print(f"[見張り] 終了。日本の局の受信の報告 {w.ja_all}件のうち対象 {w.count}件、通知 {total}件")


if __name__ == "__main__":
    main()
