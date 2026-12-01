#!/usr/bin/env python3
"""MachiScan（まちスキャン）：地域（市区町村）と業種を指定すると、事業者の一覧（CSV）を作るツール（試作）。

データの取り方（規約で認められた方法だけ）:
  - 事業者の情報: OpenStreetMap（Overpass API）。ODbL ライセンスで、出典表示をすれば保存・利用できる。
  - 市区町村の範囲: 同じく OpenStreetMap の行政区域（Overpass の中で探す）。
  - サイトの診断: Google PageSpeed Insights API（公開の診断 API）。スマホ対応・表示速度を取得。
  - 住所がない店: 国土地理院の逆ジオコーダー（公開 API）で、地図の位置から町丁目まで。
  - URL がない店（任意）: Claude の Web 検索で公式サイトを探し、開けるか確かめる。
  - SSL: https で開けるかを自分で確かめる。
  - 気になる点の 1〜2 行: Claude API（任意、ANTHROPIC_API_KEY があるときだけ）。

スクレイピング（規約で禁止されている自動取得）はしない。個人の氏名・個人のメールは集めない。

使い方:
  python machiscan.py --area "目黒区" --industry 歯科 --out meguro_dentist.csv
  python machiscan.py --area "目黒区" --industry 美容室 --limit 20 --no-psi --no-ai
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field, asdict
from typing import Iterable

import requests

USER_AGENT = "MachiScan/0.2 (+https://github.com/keisuke58)"
OVERPASS_URLS = [  # 公開サーバー。つながらないときは次を試す
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]
PSI_URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
GSI_REVERSE_URL = "https://mreversegeocoder.gsi.go.jp/reverse-geocoder/LonLatToAddress"
GSI_MUNI_URL = "https://maps.gsi.go.jp/js/muni.js"  # 市区町村コード → 名前
ATTRIBUTION = "© OpenStreetMap contributors (ODbL)／住所の一部: 国土地理院"

# 業種 → OpenStreetMap のタグ。足りなければここに足す。
INDUSTRIES: dict[str, list[tuple[str, str]]] = {
    "歯科": [("amenity", "dentist")],
    "病院・クリニック": [("amenity", "clinic"), ("amenity", "doctors"), ("amenity", "hospital")],
    "薬局": [("amenity", "pharmacy")],
    "美容室": [("shop", "hairdresser")],
    "エステ・ネイル": [("shop", "beauty")],
    "飲食店": [("amenity", "restaurant")],
    "カフェ": [("amenity", "cafe")],
    "居酒屋・バー": [("amenity", "bar"), ("amenity", "pub")],
    "パン屋": [("shop", "bakery")],
    "ジム": [("leisure", "fitness_centre")],
    "不動産": [("office", "estate_agent"), ("shop", "estate_agent")],
    "税理士・会計": [("office", "tax_advisor"), ("office", "accountant")],
    "弁護士": [("office", "lawyer")],
    "ホテル・旅館": [("tourism", "hotel"), ("tourism", "guest_house")],
    "花屋": [("shop", "florist")],
    "自動車整備": [("shop", "car_repair")],
}

CSV_FIELDS = [
    "事業者名", "業種", "所在地", "WebサイトのURL",
    "SSL", "スマホ対応", "表示速度スコア(モバイル)", "LCP(秒)",
    "気になる点(AI)", "URLの出典", "住所の出典", "OSM_ID", "出典",
]


@dataclass
class Business:
    name: str
    industry: str
    address: str
    website: str
    osm_id: str
    lat: float | None = None
    lon: float | None = None
    address_source: str = ""
    website_source: str = ""
    ssl: str = ""
    mobile_friendly: str = ""
    perf_score: str = ""
    lcp_s: str = ""
    ai_note: str = ""
    extra: dict = field(default_factory=dict)

    def row(self) -> dict:
        return {
            "事業者名": self.name,
            "業種": self.industry,
            "所在地": self.address,
            "WebサイトのURL": self.website or "なし",
            "SSL": self.ssl,
            "スマホ対応": self.mobile_friendly,
            "表示速度スコア(モバイル)": self.perf_score,
            "LCP(秒)": self.lcp_s,
            "気になる点(AI)": self.ai_note,
            "URLの出典": self.website_source if self.website else "",
            "住所の出典": self.address_source,
            "OSM_ID": self.osm_id,
            "出典": ATTRIBUTION,
        }


def http() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    return s


# ---------- 1. 市区町村 → OSM の範囲（Overpass の中で探す） ----------
PREF_RE = re.compile(r"^(.+?[都道府県])(.+)$")


def split_area(area: str) -> tuple[str | None, str]:
    """「東京都目黒区」→（東京都, 目黒区）。都道府県がなければ（None, そのまま）。北海道は「道」で切れる。"""
    area = area.strip().replace(" ", "").replace("　", "")
    m = PREF_RE.match(area)
    return (m.group(1), m.group(2)) if m else (None, area)


def area_clause(area: str) -> str:
    pref, city = split_area(area)
    city_sel = f'rel["boundary"="administrative"]["name"="{city}"]'
    if pref:  # 同じ名前の市区町村（例: 中央区）を都道府県でしぼる
        return (f'area["boundary"="administrative"]["name"="{pref}"]["admin_level"="4"]->.p;'
                f'{city_sel}(area.p);map_to_area->.a;')
    return f'{city_sel}["admin_level"~"^(7|8)$"];map_to_area->.a;'


# ---------- 2. OSM から事業者を取る ----------
def build_query(area: str, tags: Iterable[tuple[str, str]], limit: int) -> str:
    parts = "".join(f'nwr["{k}"="{v}"]["name"](area.a);' for k, v in tags)
    return f"[out:json][timeout:25];{area_clause(area)}({parts});out center tags {limit};"


def overpass(session: requests.Session, query: str, rounds: int = 3) -> list[dict]:
    """公開サーバーは混むと 429/504 を返すので、サーバーを替えながら少し待って試し直す。"""
    last = None
    for attempt in range(rounds):
        for url in OVERPASS_URLS:
            try:
                r = session.post(url, data={"data": query}, timeout=(10, 60))
                r.raise_for_status()
                data = r.json()
                remark = data.get("remark", "")
                if "error" in remark.lower() or "timed out" in remark.lower():  # 混んでいて途中で止まった
                    raise ValueError(remark)
                return data.get("elements", [])
            except (requests.RequestException, ValueError) as e:
                last = e
        time.sleep(5 * (attempt + 1))
    raise SystemExit(f"Overpass API に接続できませんでした（混んでいる可能性、少し時間をおいて再実行）: {last}")


def address_of(t: dict) -> str:
    if t.get("addr:full"):
        return t["addr:full"]
    keys = ["addr:province", "addr:city", "addr:suburb", "addr:quarter", "addr:neighbourhood",
            "addr:block_number", "addr:housenumber"]
    return "".join(t.get(k, "") for k in keys)


def to_business(el: dict, industry: str) -> Business:
    t = el.get("tags", {})
    website = (t.get("website") or t.get("contact:website") or t.get("url") or "").strip()
    addr = address_of(t)
    c = el.get("center") or el
    return Business(
        name=(t.get("name:ja") or t.get("name", "")).strip(),
        industry=industry,
        address=addr,
        website=website,
        osm_id=f"{el['type']}/{el['id']}",
        lat=c.get("lat"),
        lon=c.get("lon"),
        address_source="OpenStreetMap" if addr else "",
        website_source="OpenStreetMap" if website else "",
    )


# ---------- 2b. 住所がない店は、地図の位置から町丁目まで（国土地理院の公開 API） ----------
_MUNI: dict[str, str] = {}


def muni_name(session: requests.Session, code: str) -> str:
    """「13110」→「東京都目黒区」。一覧は最初の 1 回だけ取る。"""
    if not _MUNI:
        try:
            r = session.get(GSI_MUNI_URL, timeout=20)
            r.encoding = "utf-8"
            text = r.text
            for m in re.finditer(r"MUNI_ARRAY\[\"(\d+)\"\]\s*=\s*'[^,]*,([^,]+),\d+,([^']+)'", text):
                _MUNI[m.group(1)] = m.group(2) + m.group(3).replace("　", "")
        except requests.RequestException:
            pass
    return _MUNI.get(code.lstrip("0") if code not in _MUNI else code, "")


def fill_address(session: requests.Session, b: Business, area: str) -> None:
    if b.address or b.lat is None:
        return
    try:
        r = session.get(GSI_REVERSE_URL, params={"lat": b.lat, "lon": b.lon}, timeout=15)
        r.raise_for_status()
        res = r.json().get("results") or {}
    except (requests.RequestException, ValueError):
        return
    town, code = res.get("lv01Nm", ""), str(res.get("muniCd", ""))
    if town and town != "－":
        pref, city = split_area(area)
        b.address = (muni_name(session, code) or f"{pref or ''}{city}") + town
        b.address_source = "国土地理院（位置から町丁目まで）"
    time.sleep(0.2)


# ---------- 2c. URL がない店は、Web 検索で公式サイトを探す（任意、Claude の web_search） ----------
URL_RE = re.compile(r"https?://[^\s<>\"')）]+")


def find_website(client, model: str, b: Business) -> str:
    q = (f"次の事業者の公式ホームページの URL を Web 検索で探してください。\n"
         f"事業者名: {b.name}\n業種: {b.industry}\n所在地: {b.address}\n"
         "ポータルサイト（ホットペッパー、EPARK、食べログ、Google マップ、SNS など）は公式サイトではありません。"
         "名前と所在地が一致する公式サイトが見つかれば URL を 1 つだけ、見つからなければ「なし」とだけ答えてください。")
    messages = [{"role": "user", "content": q}]
    tools = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 3,
              "user_location": {"type": "approximate", "country": "JP"}}]
    for _ in range(4):  # pause_turn は同じ会話を送り直すと続きから再開する
        resp = client.beta.messages.create(
            model=model, max_tokens=4000, tools=tools, messages=messages,
            output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        )
        if resp.stop_reason != "pause_turn":
            break
        messages = [messages[0], {"role": "assistant", "content": resp.content}]
    if resp.stop_reason == "refusal":
        return ""
    text = "".join(blk.text for blk in resp.content if blk.type == "text")
    m = URL_RE.search(text)
    return m.group(0).rstrip(".。、") if m else ""


def reachable(session: requests.Session, url: str) -> bool:
    try:
        return session.get(url, timeout=15, allow_redirects=True).status_code < 400
    except requests.RequestException:
        return False


# ---------- 3. サイトの診断 ----------
def check_ssl(session: requests.Session, url: str) -> str:
    target = url if url.startswith("http") else "https://" + url
    https = "https://" + target.split("://", 1)[1]
    try:
        r = session.get(https, timeout=15, allow_redirects=True)
        return "あり" if r.url.startswith("https://") else "なし（http に戻る）"
    except requests.exceptions.SSLError:
        return "なし（証明書エラー）"
    except requests.RequestException:
        return "確認できず"


def pagespeed(session: requests.Session, url: str, key: str | None) -> dict:
    params = {"url": url if url.startswith("http") else "https://" + url,
              "strategy": "mobile", "category": "performance"}
    if key:
        params["key"] = key
    r = session.get(PSI_URL, params=params, timeout=120)
    if r.status_code == 429:
        raise RuntimeError("PageSpeed Insights の回数制限（API キーを入れると増える）")
    r.raise_for_status()
    lh = r.json()["lighthouseResult"]
    score = lh["categories"]["performance"]["score"]
    audits = lh.get("audits", {})
    viewport = audits.get("viewport", {}).get("score")
    lcp = audits.get("largest-contentful-paint", {}).get("numericValue")
    return {
        "perf_score": "" if score is None else str(round(score * 100)),
        "mobile_friendly": {1: "あり", 0: "なし"}.get(viewport, "不明"),
        "lcp_s": "" if lcp is None else f"{lcp / 1000:.1f}",
    }


# ---------- 4. 気になる点（Claude API） ----------
def ai_note(client, model: str, b: Business) -> str:
    facts = (f"事業者名: {b.name}\n業種: {b.industry}\nURL: {b.website}\nSSL: {b.ssl}\n"
             f"スマホ対応: {b.mobile_friendly}\n表示速度スコア(モバイル, 0-100): {b.perf_score}\n"
             f"LCP: {b.lcp_s} 秒")
    resp = client.beta.messages.create(
        model=model,
        max_tokens=2000,
        output_config={"effort": "low"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=("あなたは中小企業のホームページを見る Web 制作の担当者です。"
                "渡された診断結果だけをもとに、営業先として気になる点を日本語で 1〜2 行（80 字以内）で書いてください。"
                "結果にないことは書かないでください。問題がなければ「大きな問題なし」と書いてください。"),
        messages=[{"role": "user", "content": facts}],
    )
    if resp.stop_reason == "refusal":
        return ""
    return "".join(blk.text for blk in resp.content if blk.type == "text").strip()


# ---------- まとめ ----------
def run(args: argparse.Namespace) -> list[Business]:
    if args.industry not in INDUSTRIES:
        raise SystemExit("業種は次から選んでください: " + "、".join(INDUSTRIES))
    s = http()
    elements = overpass(s, build_query(args.area, INDUSTRIES[args.industry], args.limit))
    if not elements:
        raise SystemExit(f"見つかりませんでした: {args.area}・{args.industry}（「東京都目黒区」のように都道府県から書くと確実）")
    seen, items = set(), []
    for el in elements:
        b = to_business(el, args.industry)
        if b.name and (b.name, b.address) not in seen:
            seen.add((b.name, b.address))
            items.append(b)
    print(f"{len(items)} 件見つかりました（{args.area}・{args.industry}）", file=sys.stderr)

    client = None
    if not args.no_ai:
        try:
            import anthropic
            client = anthropic.Anthropic()
        except Exception as e:  # キーがない・SDK がないときは AI の列を空にする
            print(f"AI の要約はスキップ: {e}", file=sys.stderr)

    _, city = split_area(args.area)
    for b in items:
        fill_address(s, b, args.area)
    if not args.keep_border:  # 境界の近くで、実際は隣の市区町村の店を外す
        inside = [b for b in items if not b.address or city in b.address]
        if len(inside) < len(items):
            print(f"{len(items) - len(inside)} 件は住所が {city} の外なので外しました（--keep-border で残す）", file=sys.stderr)
        items = inside

    psi_key = os.environ.get("PAGESPEED_API_KEY")
    for i, b in enumerate(items, 1):
        if not b.website and args.find_website and client is not None:
            try:
                url = find_website(client, args.model, b)
                if url and reachable(s, url):
                    b.website, b.website_source = url, "Web 検索（Claude）・要確認"
            except Exception as e:
                print(f"  URL 探し失敗 {b.name}: {type(e).__name__}", file=sys.stderr)
        if not b.website:
            continue
        b.ssl = check_ssl(s, b.website)
        if not args.no_psi:
            try:
                b.__dict__.update(pagespeed(s, b.website, psi_key))
            except Exception as e:
                b.perf_score = f"取得できず（{e}）"
        if client is not None:
            try:
                b.ai_note = ai_note(client, args.model, b)
            except Exception as e:
                b.ai_note = f"（AI 失敗: {type(e).__name__}）"
        print(f"  {i}/{len(items)} {b.name}", file=sys.stderr)
    return items


def write_sheet(items: list[Business], sheet_id: str, creds: str, title: str) -> str:
    """Google スプレッドシートに新しいシートを足して書く（gspread とサービスアカウントの JSON が要る）。"""
    import gspread
    gc = gspread.service_account(filename=creds)
    sh = gc.open_by_key(sheet_id)
    ws = sh.add_worksheet(title=title[:90], rows=len(items) + 1, cols=len(CSV_FIELDS))
    rows = [CSV_FIELDS] + [[b.row()[k] for k in CSV_FIELDS] for b in items]
    ws.append_rows(rows, value_input_option="RAW")
    return ws.url


def write_csv(items: list[Business], path: str) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:  # Excel でも文字化けしない
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        for b in items:
            w.writerow(b.row())


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--area", required=True, help="市区町村（例: 東京都目黒区）")
    p.add_argument("--industry", required=True, help="業種（--list で一覧）")
    p.add_argument("--out", default="leads.csv")
    p.add_argument("--limit", type=int, default=200)
    p.add_argument("--no-psi", action="store_true", help="PageSpeed Insights を使わない")
    p.add_argument("--no-ai", action="store_true", help="AI の要約を使わない")
    p.add_argument("--find-website", action="store_true",
                   help="URL がない店の公式サイトを Web 検索で探す（Claude の web_search、1 件ごとに料金がかかる）")
    p.add_argument("--keep-border", action="store_true", help="住所が指定の市区町村の外の店も残す")
    p.add_argument("--sheet-id", help="書き込む Google スプレッドシートの ID（URL の /d/ と /edit の間）")
    p.add_argument("--google-creds", default="service_account.json", help="サービスアカウントの JSON")
    p.add_argument("--model", default="claude-opus-5-5")
    if argv is None and "--list" in sys.argv:
        print("\n".join(INDUSTRIES))
        return
    args = p.parse_args(argv)
    items = run(args)
    write_csv(items, args.out)
    print(f"保存しました: {args.out}", file=sys.stderr)
    if args.sheet_id:
        url = write_sheet(items, args.sheet_id, args.google_creds, f"{args.area}_{args.industry}_{time.strftime('%Y%m%d_%H%M')}")
        print(f"スプレッドシートに書きました: {url}", file=sys.stderr)


if __name__ == "__main__":
    main()
