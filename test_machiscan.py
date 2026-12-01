"""ネットにつながなくても動く部分のテスト: python -m pytest -q（または python test_machiscan.py）"""
import csv
import os
import tempfile

import machiscan as L


def test_split_area():
    assert L.split_area("東京都目黒区") == ("東京都", "目黒区")
    assert L.split_area("北海道札幌市") == ("北海道", "札幌市")
    assert L.split_area("大阪府 大阪市") == ("大阪府", "大阪市")
    assert L.split_area("目黒区") == (None, "目黒区")


def test_query_has_area_and_tags():
    q = L.build_query("東京都目黒区", L.INDUSTRIES["歯科"], 50)
    assert '["name"="東京都"]' in q and '["name"="目黒区"](area.p)' in q
    assert '"amenity"="dentist"' in q and "out center tags 50" in q


def test_to_business_and_address():
    el = {"type": "node", "id": 1, "tags": {
        "name": "祐天寺デンタル", "addr:province": "東京都", "addr:city": "目黒区",
        "addr:quarter": "祐天寺", "addr:block_number": "2", "website": " https://example.com "}}
    b = L.to_business(el, "歯科")
    assert b.name == "祐天寺デンタル"
    assert b.address == "東京都目黒区祐天寺2"
    assert b.website == "https://example.com"
    assert b.osm_id == "node/1"


def test_no_website_becomes_nashi_and_csv_bom():
    b = L.to_business({"type": "way", "id": 2, "tags": {"name": "A 歯科"}}, "歯科")
    assert b.row()["WebサイトのURL"] == "なし"
    path = os.path.join(tempfile.mkdtemp(), "x.csv")
    L.write_csv([b], path)
    raw = open(path, "rb").read()
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    assert rows[0]["事業者名"] == "A 歯科" and rows[0]["出典"].startswith("©")



class _Blk:
    def __init__(self, text):
        self.type, self.text = "text", text


class _Resp:
    def __init__(self, text, stop="end_turn"):
        self.content, self.stop_reason = [_Blk(text)], stop


class _Client:
    """Claude API の代わり（お金を使わずに中身の処理を確かめる）"""
    def __init__(self, text, stop="end_turn"):
        self.calls, outer = [], self
        class _M:
            def create(self, **kw):
                outer.calls.append(kw)
                return _Resp(text, stop)
        class _B:
            messages = _M()
        self.beta = _B()


def _biz():
    return L.Business(name="A 歯科", industry="歯科", address="東京都目黒区中町一丁目", website="https://a.example",
                      osm_id="node/1", ssl="あり", mobile_friendly="なし", perf_score="35", lcp_s="6.2")


def test_ai_note_uses_fallbacks_and_returns_text():
    c = _Client("スマホ対応がなく、表示も遅い（6.2 秒）。")
    assert L.ai_note(c, "claude-opus-5-5", _biz()).startswith("スマホ対応")
    kw = c.calls[0]
    assert kw["model"] == "claude-opus-5-5" and kw["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in kw["betas"]


def test_ai_note_refusal_is_empty():
    assert L.ai_note(_Client("", stop="refusal"), "claude-opus-5-5", _biz()) == ""


def test_find_website_parses_url_or_none():
    assert L.find_website(_Client("公式サイト: https://a-shika.jp/ です。"), "m", _biz()) == "https://a-shika.jp/"
    assert L.find_website(_Client("なし"), "m", _biz()) == ""


def test_pagespeed_parse(monkeypatch=None):
    sample = {"lighthouseResult": {"categories": {"performance": {"score": 0.42}},
              "audits": {"viewport": {"score": 0}, "largest-contentful-paint": {"numericValue": 5300}}}}

    class _R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return sample

    class _S:
        def get(self, *a, **k): return _R()

    assert L.pagespeed(_S(), "https://a.example", None) == {"perf_score": "42", "mobile_friendly": "なし", "lcp_s": "5.3"}


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
