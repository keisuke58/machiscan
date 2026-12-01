# MachiScan（まちスキャン）v0.2（2026-12-01）

地域（市区町村）と業種を指定すると、営業先の候補を一覧（CSV／Google スプレッドシート）にするツール。
ホームページ制作・業務システムの営業先を、地域と業種でまとめて探すためのツール。町をスキャンして、店とサイトの状態を一覧にする。

## できること
| 列 | 取り方 |
|---|---|
| 事業者名・業種 | OpenStreetMap（Overpass API） |
| 所在地 | OpenStreetMap。住所が入っていない店は、**国土地理院の逆ジオコーダー**で地図の位置から町丁目まで（例：東京都目黒区八雲四丁目） |
| Web サイトの URL（なければ「なし」） | OpenStreetMap。`--find-website` を付けると、ない店は **Claude の Web 検索**で公式サイトを探し、開けるか確かめる（「要確認」と書く） |
| SSL | https で開けるかを確かめる |
| スマホ対応・表示速度スコア・LCP | Google PageSpeed Insights API（モバイル） |
| 気になる点（1〜2 行） | Claude API（`claude-opus-5-5`、拒否されたときはサーバー側で別モデルに切り替え） |
| URL の出典・住所の出典・出典 | どこから取ったかを 1 行ずつ残す |

- 境界の近くで、実際は隣の市区町村の店は外す（`--keep-border` で残す）。
- 公開サーバーが混んでいるときは、サーバーを替えて待って試し直す。

## 規約について（依頼の条件に合わせた）
- 事業者の情報は **OpenStreetMap（ODbL）**：出典（© OpenStreetMap contributors）を表示すれば保存・利用できる。
- 住所の補いは **国土地理院**の公開 API（出典を表示）。
- Google マップ（Places API）は、取ったデータを一覧として長く保存することが規約で制限されているので使わない。
- スクレイピングはしない（Web 検索は Claude の検索ツール経由、見つけた URL を開くのは公式サイトの 1 ページだけ）。個人の氏名・個人のメールは集めない。

## 弱いところ
- OpenStreetMap は日本では URL が入っている店が少ない（目黒区の歯科 21 件中 1 件、横浜市の美容室 14 件中 0 件、2026-12-01）→ `--find-website` で補う。1 件ごとに API の料金がかかる。
- 店の数も Google マップより少ない地域がある。足りなければ、国の **gBizINFO**（法人情報の公開 API）を足す案。

## セットアップ
```bash
python -m pip install -r requirements.txt
export ANTHROPIC_API_KEY=...        # 気になる点・URL 探しに使う（依頼者のキー）
export PAGESPEED_API_KEY=...        # PageSpeed Insights（キーがないと 1 日の回数がすぐ尽きる）
```
Google スプレッドシートに書くとき：`pip install gspread`、Google Cloud でサービスアカウントを作って JSON を保存し、そのメールアドレスにスプレッドシートを共有する。

## 使い方
```bash
python machiscan.py --list                                                   # 業種の一覧
python machiscan.py --area "東京都目黒区" --industry 歯科 --out meguro_dentist.csv
python machiscan.py --area "東京都目黒区" --industry 歯科 --find-website       # URL がない店も探す
python machiscan.py --area "神奈川県横浜市" --industry 美容室 --sheet-id <ID> --google-creds service_account.json
python machiscan.py --area "東京都目黒区" --industry 美容室 --limit 20 --no-psi --no-ai   # API キーなしで試す
```
- 市区町村は「東京都目黒区」のように都道府県から書く（同じ名前の区・市を区別するため）。
- 業種は `machiscan.py` の `INDUSTRIES`（OpenStreetMap のタグとの対応表）に足せる。

## テスト
```bash
python test_machiscan.py      # ネットもお金も使わない：クエリ・住所・CSV・PageSpeed の読み取り・AI の返事の処理
```
2026-12-01：テスト 8 個すべて通過。実データでも動作確認（目黒区の歯科 21 件、住所は 21 件すべて埋まった → `sample_meguro_dentist.csv`。横浜市の美容室 14 件）。PageSpeed と Claude の部分は、キーがないので本物の API ではまだ試していない（テストでは偽物の返事で確認）。

## ライセンス
コードは MIT。出力するデータは © OpenStreetMap contributors（ODbL）と国土地理院の出典表示が必要。
