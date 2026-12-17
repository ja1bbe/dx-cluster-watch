"""DXクラスターのスポットの種類（受信のみ・交信の報告）と、コメントに書かれた経路・方位・出力を読み取る（2026-12-17 追加）。

スポットには種類の欄が無いので、コメントの言葉とスポッターの印から見分ける。
はっきりした言葉があるときだけ区分けし、迷うものは「分かりません」にする（誤って「交信成立」と出さないため）。

  受信のみ   : SWL、RX、RCVD、HRD、HEARD、LSN、CQ、CALLING など。スポッターの末尾が「-#」（自動のスポット）
  交信の報告 : TNX、TKS、THX、TU、TY、QSO、WKD、WORKED、UFB、CFM など
  両方の言葉がある・どちらも無い → 分かりません

dx-cluster-watch（GitHub）と dxscape_watch.py（シャックの PC）の両方から使う。標準ライブラリだけで動く。
"""
from __future__ import annotations

import re

QSO_WORDS = r"TNX|TKS|THX|THANKS|TU|TY|QSO|WKD|WORKED|UFB|CFM|CONFIRMED|GLAD|ARIGATO|ARIGATOU"
RX_WORDS = r"SWL|RX|RCVD|RXD|HRD|HEARD|HEAR|LSN|LISTENING|CQ|CQING|CALLING|DECODED|DECODE"
_QSO = re.compile(rf"(?<![A-Z0-9])(?:{QSO_WORDS})(?![A-Z0-9])")
_RX = re.compile(rf"(?<![A-Z0-9])(?:{RX_WORDS})(?![A-Z0-9])")
_PATH = re.compile(r"(?<![A-Z0-9])(LP|SP)(?![A-Z0-9])")
_DEG = re.compile(r"(?<![0-9])([0-9]{1,3})\s*(?:°|DEG|度)")
_PWR = re.compile(r"(?<![0-9.])([0-9]{1,4}(?:\.[0-9])?)\s*(K?W)(?![A-Z])")

LABEL = {"qso": "交信の報告（JA と交信できています）", "rx": "受信のみ", None: "分かりません"}


def classify(comment: str, spotter: str = "") -> str | None:
    """'qso'（交信の報告）・'rx'（受信のみ）・None（分からない）"""
    c = (comment or "").upper()
    q, r = bool(_QSO.search(c)), bool(_RX.search(c))
    if (spotter or "").strip().endswith("-#"):
        r = True              # 自動のスポット（受信機がデコードしたもの）
    if q and not r:
        return "qso"
    if r and not q:
        return "rx"
    return None


def extras(comment: str) -> str:
    """コメントに書かれた経路・方位・出力（例：「LP・方位 90°・出力 500W」）。無ければ空"""
    c = (comment or "").upper()
    out = []
    m = _PATH.search(c)
    if m:
        out.append({"LP": "ロングパス（LP）", "SP": "ショートパス（SP）"}[m.group(1)])
    m = _DEG.search(c)
    if m and 0 <= int(m.group(1)) < 360:
        out.append(f"方位 {int(m.group(1))}°")
    m = _PWR.search(c)
    if m:
        out.append(f"出力 {m.group(1)}{'kW' if m.group(2) == 'KW' else 'W'}")
    return "・".join(out)


def rows(comment: str, spotter: str = "") -> list[tuple[str, str]]:
    """メールの表に足す行"""
    r = [("スポットの種類", LABEL[classify(comment, spotter)])]
    x = extras(comment)
    if x:
        r.append(("スポッターの情報", x))
    return r


def subject_tail(comment: str, spotter: str = "") -> str:
    return "（JA と交信あり）" if classify(comment, spotter) == "qso" else ""
