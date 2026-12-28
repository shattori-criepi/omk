# ichijo-energy-node

開発者宅の住宅用PV・蓄電池・PCS設備がローカルLANで公開するECHONET Lite値を、OMKのMQTTブローカーへ送る読み取り専用サービスです。標準ライブラリの小さなUDP実装を使い、GET以外のECHONET Lite要求、機器設定変更、探索、ブロードキャスト、ルーティングは行いません。

## 位置づけ

`ichijo-energy-node`は、OMKの標準構成や必須サービスには含まれないオプションサービスです。service名は検証profileの由来を示す内部識別子であり、住宅販売会社や機器メーカーの対応範囲を表すものではありません。

現時点では、開発者宅の**1住宅・1メーカー・単一機種／設備構成**でのみ動作確認しています。同一または近い設備を含め、他個体、他型番、他構成での動作は保証しません。住宅販売会社・機器メーカーが公式提供または想定するAPI／利用方法ではありません。対象設備がないOMK環境では、導入、設定、起動する必要はありません。

既存のBルート、SEN66、sensor-collectorとは独立したサービスであり、未使用時にOMKの標準機能へ影響しません。同種の住宅設備やパワーコンディショナのローカルデータをMQTTへ変換するエッジノードを実装する際の参考実装として、OMKリポジトリ内に保持します。

この検証profile固有のECHONET Liteオブジェクト、プロパティ、単位、符号規則、状態コードを前提とするため、現時点では汎用的な`power-conditioner-node`などへ改名しません。collectorの固定EOJ/EPCは、この単一の実機確認済みprofile専用であり、EOJやinstanceの自動探索は行いません。他設備へ流用する場合は、対象実機でEOJ、EPC、単位、符号、状態コードをあらためて確認してください。

```text
Validated PV / battery / PCS ECHONET Lite profile -- UDP/3610, GET only --> Raspberry Pi --> MQTT --> OMK collector (omk/#)
```

`sensor-collector`はすでに`omk/#`を購読しているため、`power-flow`と`status`は変更なしでJSONL一次保存されます。正常な`power-flow`はDashboardの表示用に`data/latest/catalog.json`と`data/latest/items/`の項目を更新します。`data/latest/ichijo_power_flow.json`は旧固定表示用の互換出力です。

## Validated equipment profile

このprofileは開発者宅の1住宅・1メーカー・単一機種／設備構成での確認結果であり、他設備への互換性を示すものではありません。検証profileの由来として住宅販売会社名を内部service名に残していますが、同社または各機器メーカーの公式API／公式利用方法ではありません。

| 項目 | 現在の記録 |
| --- | --- |
| PCS manufacturer / model | **TODO — human confirmation required** |
| battery manufacturer / model | **TODO — human confirmation required** |
| communication device manufacturer / model | **TODO — human confirmation required** |
| firmware version | **TODO — human confirmation required** |
| verification date | **TODO — human confirmation required** |
| 接続方式 | 同一L2上のIPv4 UDP/3610、ECHONET Lite Format 1、GET-only/read-only |

ここにない機器情報は推測しません。型番または構成が異なる設備へ適用する前に、下記のEOJ、EPC、単位、符号、状態コードを実機で確認してください。

## 対象と変換

| 値 | EOJ / EPC | EDT | 実機確認済みの規則 |
| --- | --- | --- | --- |
| PV瞬時発電 | `027901` / `E0` | unsigned 2 bytes | W、正値 |
| 蓄電池SOC | `027D01` / `E4` | unsigned 1 byte | % |
| 蓄電池充放電 | `027D01` / `D3` | signed 4 bytes | 正=充電、負=放電 |
| 蓄電池運転状態 | `027D01` / `CF` | unsigned 1 byte | `42` charging、`43` discharging、`44` standby |
| 系統瞬時電力 | `028701` / `C6` | signed 4 bytes | 正=買電、負=売電 |
| PCS交流瞬時電力 | `02A501` / `E7` | signed 4 bytes | 実機で負=交流側出力 |

未知の状態コードは`unknown`とし、`battery_operating_state_raw`にも生コードを残します。PCS E7は現時点の実機確認範囲に基づき`pcs_ac_output_power_w = max(-raw, 0)`とします。正値の意味（系統から蓄電池への充電など）は未確認です。

住宅消費電力は`PCS交流出力 + 買電 - 売電`で計算します。PVと蓄電池電力は個別の計測値として保持しますが、各ECHONET Liteプロパティは順次取得されるため、急変時の時刻差の影響を抑える目的で住宅消費の計算には使いません。必須値が欠けた場合は`load_power_w`を`null`、`quality`を`degraded`にします。負の収支値は0に丸めず保持し、同じく`degraded`とします。`measured_at`は全プロパティを読み終えた取得サイクル終了時刻で、JSTのISO 8601です。

## 設定と起動

`cp .env.example .env`の後、実機値に合わせて環境変数を設定します（`.env`はGit管理外）。主な値は`ICHIJO_DEVICE_ID`（既定`ichijo-001`）、`ICHIJO_ECHONET_TARGET_IP`（必須。空欄不可）、`ICHIJO_ECHONET_INTERFACE`（`eth0`）、`ICHIJO_POLL_INTERVAL_SECONDS`（`10`）、`ICHIJO_ECHONET_TIMEOUT_SECONDS`（`2`）、`ICHIJO_ECHONET_RETRY_COUNT`（`1`）、`ICHIJO_PROPERTY_INTERVAL_SECONDS`（`0.05`）、`MQTT_HOST`（Gateway上では`127.0.0.1`）、`MQTT_PORT`（`1883`）、`MQTT_KEEPALIVE_SECONDS`（`60`）です。ローカルIPは指定インターフェースから取得し、UDP送受信とも3610を使います。

```bash
cd services/ichijo-energy-node
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
# 自分で作成・確認した.envを環境変数へ読み込む（アプリは自動読込みしない）
set -a
. ./.env
set +a
PYTHONPATH=src .venv/bin/python -m ichijo_energy_node

# 実機導入時: MQTTへ送らず1サイクルを標準出力
PYTHONPATH=src .venv/bin/python -m ichijo_energy_node --once --no-mqtt

# 実機ネットワークなしの単体テスト
PYTHONPATH=src .venv/bin/python -m pytest
```

## Raspberry Piでのsystemd常時運用

実運用では、リポジトリルートから次を実行します。スクリプト全体を`sudo`で起動せず、必要な管理操作だけでsudoを使います。runtime依存だけを`requirements.txt`から導入し、systemdサービスを有効化して起動します。

```bash
./scripts/setup-ichijo-energy-node.sh --dry-run
./scripts/setup-ichijo-energy-node.sh --print-unit
./scripts/setup-ichijo-energy-node.sh
```

事前にsystemdユニットの展開結果だけを確認する場合は、root権限やファイル変更を必要としません。

```bash
scripts/setup-ichijo-energy-node.sh --print-unit
```

実運用の設定は`/etc/omk/ichijo-energy-node.env`に置きます。初回セットアップ時だけ`.env.example`から`root:root`・`0600`で生成されます。その直後は`ICHIJO_ECHONET_TARGET_IP`を設定してsetupを再実行するまでserviceを有効化・起動しません。既存ファイルは上書きせず、必要なキー名と対象IPの設定有無だけを検査します。旧`ICHJO_*`キーを検出した場合は内容を変更せず、`ICHIJO_*`へ移行してから再実行するよう安全に停止します。設定値はdry-runやログへ表示しません。systemdの`EnvironmentFile`として読むため、`KEY=value`だけを記述し、`export`やshell展開には依存しないでください。設定を編集しただけでは反映されないため、次で再起動します。

```bash
sudo systemctl restart omk-ichijo-energy-node.service
```

unitは内容が異なる場合だけ更新され、同一なら維持されます。通常setupはpipを実行するため、activeなサービスへ依存関係を反映する目的でrestartします。setupログは`logs/setup/ichijo-energy-node-setup-YYYYMMDD-HHMMSS.log`です。既存の実測データや`data/latest/ichijo_power_flow.json`には影響しません。状態とログは次で確認できます。

```bash
sudo systemctl status omk-ichijo-energy-node.service --no-pager
sudo journalctl -u omk-ichijo-energy-node.service -f
systemctl is-enabled omk-ichijo-energy-node.service
systemctl is-active omk-ichijo-energy-node.service
```

停止して自動起動を無効化するには次を実行します。

```bash
sudo systemctl disable --now omk-ichijo-energy-node.service
```

`network-online.target`はネットワーク準備の補助に留めます。起動時に`eth0`へIPv4がなければアプリケーションは終了し、systemdが10秒ごとに再起動して後から復旧します。MQTT未接続中もECHONETの収集は続きますが、MQTTメッセージのローカル永続バッファはありません。systemd導入後も、上記の`--once --no-mqtt`診断モードを手動で使えます。

## MQTT

QoSは0です。`omk/<device_id>/power-flow`はサイクルごとに1件、retainなしで送ります。`omk/<device_id>/status`はretainありで、接続時`online`、正常終了時`offline`を送信し、Last Willにも`offline`を設定します。Paho MQTTの1～30秒指数バックオフを使用します。

```json
{"device_id":"ichijo-001","measured_at":"2026-08-03T15:32:14+09:00","pv_power_w":410,"battery_soc_percent":48,"battery_charge_power_w":0,"battery_discharge_power_w":683,"battery_operating_state":"discharging","battery_operating_state_raw":67,"grid_import_power_w":14,"grid_export_power_w":0,"pcs_ac_output_power_w":1093,"load_power_w":1107,"quality":"normal","errors":[]}
```

## トラブルシューティングと未確認事項

`Network configuration error`は対象インターフェースにIPv4がない状態です。`ECHONET timeout`は対象IP、同一L2接続、UDP 3610、送信元が3610であることを確認します。DEBUGログで生フレームを確認できますが、通常ログへは出しません。

対象IPの将来的な変更、自動探索、E7正値の意味、長期連続運転、ネットワーク切断からの実機復旧、OMK専用AP経由のMQTTは未実装・未確認です。`power-flow`のJSONL→Parquet変換とlatest JSON経由のdashboard表示は対応済みです。[Dashboard](../dashboard/README.md)では「カスタム」で対象項目を選択します。10分を超えて古くなった項目は表示できなくなり、Bルート電力への自動切替はありません。

旧設定で`MQTT_HOST=192.168.50.1`を指定している場合は、`/etc/omk/ichijo-energy-node.env`を`127.0.0.1`へ変更してからsetupを再実行してください。setupはこの旧設定を検出すると、service変更前に停止します。
