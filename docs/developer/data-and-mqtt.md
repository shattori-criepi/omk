# データ経路とMQTT仕様

MQTTは、各データ取得処理をRaspberry Piへ集約するLAN内の内部データバスである。ESP32 Nodeはnative Meshで自動選出されたRootへ送り、RootだけがOMK専用Wi-Fi経由で`192.168.50.1:1883`へ接続する。各Nodeはクラウドへ直接接続しない。Composeはbrokerを`127.0.0.1:1883`だけへ公開し、`wlan0`にbindしたsystemd socket proxyがAP clientの接続を中継する。Gateway上のhost serviceは`127.0.0.1:1883`を使用する。

`sensor-collector`はMQTTから受け取った計測データをJSONLに保存し、Dashboardの現在値用にlatest状態キャッシュを更新します。`data-transformer`はJSONLから集計・書き出し用のParquetを作成します。`harvest-uploader`は別clientとしてMQTTを直接購読し、1分ごとに集約してSORACOM Harvestへの送信を試みます。

## トピックとdevice_id

`device_id`は測定元を識別する論理設定値である。SEN66ではNodeの`logical_id`、BLEではregistryの`sensor_id`、Bルート・Ichijoでは各サービスの設定値を使う。物理Nodeの`node_id`やBLEの`device_key`とは区別する。測定トピックは`omk/<device_id>/<data_type>`を基本とする。OMK Nodeの登録状態は、eFuse由来の`node_id`を使う専用のregistration topicで通知する。

| 用途 | トピック | QoS | retain |
| --- | --- | --- | --- |
| Bルート瞬時電力 | `omk/<device_id>/power` | 0 | false |
| Bルート積算電力量 | `omk/<device_id>/cumulative-energy` | 0 | false |
| Bルート30分電力量 | `omk/<device_id>/interval-energy` | 0 | false |
| Ichijo電力フロー | `omk/<device_id>/power-flow` | 0 | false |
| Bルート・Ichijo可用性 | `omk/<device_id>/status` | 0 | true |
| Native Node登録設定 | `omk/node/<node_id>/registration/config` | 1 | true |
| Node登録ACK | `omk/node/<node_id>/registration/ack` | 1 | true |
| Node raw BLE relay | `omk-relay/<relay_node_id>/ble/raw` | 0 | false |
| Node raw SEN66 relay | `omk-relay/<node_id>/sen66/raw` | 0 | false |
| SEN66測定値 | `omk/<device_id>/sen66` | 0 | false |
| 論理device可用性 | `omk/<logical_id>/status` | 0 | true |
| OMK Node登録状態 | `omk/node/<node_id>/registration/status` | 1 | true |
| OMK Node heartbeat | `omk/node/<node_id>/status` | 0 | false |
| NodeのBLEスキャン診断 | `omk/node/<node_id>/measurement` | 0 | false |
| BLE中継対象一覧の配布 | `omk/node/<node_id>/ble_list/config` | 1 | false |
| BLE環境センサ | `omk/<sensor_id>/environment` | 0 | false |
| BLE人感・在不在状態 | `omk/<sensor_id>/motion` | 0 | false |
| BLE開閉状態 | `omk/<sensor_id>/contact` | 0 | false |
| BLEプラグ電力 | `omk/<sensor_id>/power` | 0 | false |

表のQoSはpublisher側の設定である。Bルート・Ichijoは従来どおり各サービスがpublishする。Nodeのregistration status/ack・heartbeat・raw relayはRootが代理publishする。SEN66もRootから物理Node IDの内部raw topicへ送り、BLE Sensor Managerが台帳の現所有者・適用revision・希望revisionを照合してから既存のSEN66測定topicへpayloadを変更せずpublishする。これにより旧Nodeの滞留データをCollector・Dashboard・Harvestへの配信前に除外する。BLE Sensor Managerはraw BLEをdecodeして通常のBLE測定値へ変換し、Nodeへのregistration configと論理device可用性もpublishする。Rootは登録設定とBLE中継対象一覧をQoS 1で購読し、必要に応じて対象NodeへMeshで転送する。

- `measurement`は各NodeのBLEスキャン診断レポート（`m`にBase64形式の診断データ）をRootがpublishする。センサの測定値とは別で、通常運用でこのレポートを処理する専用の購読者はない。
- `ble_list/config`はBLE Sensor Managerから非Rootへの設定である。heartbeatで受け取る`ble_digest`と有効なSwitchBot一覧のCRC32が一致しない場合、対象の`boot_id`と、機器IDをソートして連結した`ids`を送る。64台を超える場合は配布しない。Rootは`omk/node/+/ble_list/config`で受け取る。

collectorとHarvestは`omk/#`をQoS 0で購読する。collectorは診断・設定を含む管理メッセージもJSONLへ保存する。[data-transformer](../../services/data-transformer/README.md#変換対象と出力)は`measurement`と`ble_list/config`を管理情報として`ignored`に集計し、Parquetから除外する。Harvestは測定対象だけを集約する。USB provisioningの完了確認も対象Nodeのregistration statusを使用する。

SEN66測定トピックの例は`omk/sen66-001/sen66`である。

論理deviceの`omk/<logical_id>/status`はGatewayがretain付きでpublishする。Nodeの30秒heartbeatまたは新しいSEN66/BLE転送を受信するとonline、120秒受信がなければofflineとなる（判定周期5秒）。retained登録状態はonlineの根拠にしない。Native MeshではMQTTセッションをRootに集約する。

## Payload

### Bルート・Ichijo

Bルートpayloadはすべて`device_id`を持ち、次のfieldを送る。

| data type | 時刻field | 測定field・品質 |
| --- | --- | --- |
| `power` | `measured_at` | `net_power_w`（買電が正、売電が負） |
| `cumulative-energy` | `metered_at`、`received_at` | `cumulative_energy_import_kwh`、`cumulative_energy_export_kwh` |
| `interval-energy` | `start_at`、`end_at` | `import_energy_kwh`、`export_energy_kwh`、`quality_status` |

時刻はoffset付きISO 8601。積算payloadの`received_at`はBルート取得側の時刻で、collectorの外側の`received_at`とは別である。30分値は正常時`quality_status=normal`、逆方向非対応時は`reverse_not_supported`で売電量が`null`となる。前回値なし・非30分間隔・負の積算差分では30分値自体を生成・publishしない。瞬時・積算payloadには`quality`や`source`を付けない。

Ichijoの`power-flow`は取得サイクル終了時の`measured_at`、PV・系統・蓄電池・PCS・負荷の値、`quality`（`normal`/`degraded`）、`errors`を持つ。取得失敗は`null`で保持する。全fieldとJSON例は[Ichijo README](../../services/ichijo-energy-node/README.md#mqtt)を参照する。Bルート・Ichijoの可用性payloadは`device_id`と`status`（`online`/`offline`）を持ち、Ichijoだけが`timestamp`も付ける。statusは接続時・正常終了時・Last Will用で、計測時刻や品質の代わりにはならない。

### SEN66・Node登録

Nodeは約10秒ごとにSEN66を読み出す。Logical IDがある場合、初回の取得成功時に送信を試み、以後は前回の試行から20秒以上経過したときに取得できた最新値だけを送信キューへ渡す。キューへの引き渡しに失敗しても次の間隔を待ち、過去の値をまとめて送り直すことはない。未取得値はJSONの`null`にする。Nodeは`measured_at`を付けないため、保存時にはcollectorの`received_at`、Harvest集約時にはuploader自身の受信時刻を使う。

```json
{"protocol_version":2,"node_id":"112233445566","boot_id":"0123456789abcdef","revision":7,"seq":11,"meta":{"boot_id":"0123456789abcdef","seq":11,"enqueue_seq":6},"device_id":"sen66-001","uptime_ms":123456,"pm1_0_ug_m3":4.1,"pm2_5_ug_m3":6.8,"pm4_0_ug_m3":8.2,"pm10_0_ug_m3":10.5,"relative_humidity_percent":48.2,"temperature_celsius":25.3,"voc_index":92.0,"nox_index":null,"co2_ppm":612.0}
```

`harvest-uploader`はSEN66のtopic中のLogical IDをHarvest field prefixに使う。たとえば`omk/sen66-001/sen66`は`sen66-001_temperature_c`と`sen66-001_co2_ppm`を生成し、`omk/sen66-002/sen66`は別の`sen66-002_temperature_c`と`sen66-002_co2_ppm`を生成する。更新前からSEN66のLogical IDとBLEセンサの`sensor_id`が重複している場合、IDを変更するまで温度・湿度・CO₂濃度の共通項目は同じフィールドの1分平均に混在し得る。

Nodeの測定payloadには、従来の値に加えて`protocol_version:2`、`node_id`、`revision`、16桁hexの`boot_id`、種別ごとの`seq`を付ける。SEN66の`seq`と`meta.seq`は読み出し成功ごと、`meta.enqueue_seq`はキューへの引き渡し成功ごとに進む。`seq`の飛びだけでは通信欠損と判定できない。Gatewayの可用性管理は重複・既知の旧boot・逆順の受信で鮮度を延長しない。collectorのJSONL保存にexactly-onceや全経路の並べ替えを追加するものではない。

Nodeは30秒ごとと登録変更時に、登録状態をRootへ送る。Rootは`registration/status`をQoS 1・retain付きでpublishする。

```json
{"protocol_version":2,"node_id":"112233445566","revision":7,"registration_state":"registered","logical_id":"sen66-001","capabilities":3,"connected_sensors":["sen66"],"boot_id":"0123456789abcdef","seq":12,"uptime_s":360}
```

新しいGatewayはこの状態から適用済みIDを取り込める。Gatewayに保存済みの解除・変更要求がある場合は希望状態を優先して再同期し、古いretained状態で登録を復活させない。IDは1〜48文字のASCII英数字・`-`・`_`、他NodeのLogical IDや登録済みBLEセンサの`sensor_id`と重複する新規登録・ID変更は拒否する。

登録設定は`{"protocol_version":2,"revision":8,"logical_id":"sen66-002"}`、解除は同じ形式で`logical_id:null`。Gatewayは希望状態を永続化してからretained QoS 1で送り、未完了設定を5秒周期で再送する。NodeはNVSへ適用した実際のrevisionとIDを`registration/ack`で返し、`result`は`applied`または`rejected`。ACK消失時は次回状態通知からも適用完了を確認できる。変更なしの再接続でACKは作らない。適用済み解除のretained config/ackは消去するが、GatewayとNodeの解除revisionは保持する。

解除・変更の適用確認までは旧IDと途中の未確認要求IDを予約し、別NodeやBLEセンサへの割当を拒否する。設定再送はBroker接続中だけ行い、Paho標準キューを64件に制限する。送信中の要求と5秒以内の同revision要求は重複enqueueしない。再接続時は保存済みの最新希望状態から再送する。

この登録形式はNative Mesh用である。Gatewayは旧配布版の登録v1と直接送信するSEN66も扱う。USB provisioning v2とDiscovery BLE v1は引き続き利用する。

### Node heartbeat

`omk/node/<node_id>/status`は30秒周期・QoS 0・非retain。上記の登録状態と共通の識別field・`uptime_s`を持つ。`is_root`、`mesh_layer`、親切断回数などでMeshの状態を、`sen66_rc` と `sen66_to` でセンサの復旧状況を確認できる。

通信queueは有限で、期限切れやRoot交代時にはデータを破棄する。SDK内の滞留を含む端到端の期限や無欠測は保証しない。責務と限界は[Mesh設計](../decisions/esp-wifi-mesh-node-networking.md)を参照。

## 汎用JSONL収集

`sensor-collector`は`omk/#`をQoS 0で購読し、測定値とNodeの登録状態・診断・設定などの管理メッセージを収集する。JSONLのpayloadを機種別の列へ展開しない。ただし保存前に、通常BLE topicの`device_id`と`source`に基づくdirect優先フィルタを適用する。direct受信から30秒未満のrelay観測はJSONL・latestともに更新しない。sourceがない旧payloadは従来どおり保存する。

Raspberry Pi側でAsia/Tokyoの受信時刻をミリ秒付きISO 8601形式で付与し、`data/sensors/YYYY/MM/DD.jsonl`へ1メッセージ1行で追記する。通常のJSON payloadの共通構造は次のとおりである。例では`payload`内を`device_id`だけに省略している。

```json
{"received_at":"2026-07-30T10:54:12.123+09:00","topic":"omk/sen66-001/sen66","qos":0,"retain":false,"payload":{"device_id":"sen66-001"}}
```

JSONとして解析できないUTF-8 payloadは`payload_raw`と`payload_parse_error`を記録する。UTF-8でないpayloadは`payload_base64`と`payload_encoding: "base64"`で保持し、メッセージを破棄しない。汎用経路のCSVはParquetから後段で生成する。Bルートサービスは別途、専用CSVをMQTT配送前にも保存する。

## latest状態キャッシュ

JSONL保存に成功した正常JSON payloadは、payloadの`device_id`、MQTT topic、payload fieldを組み合わせた汎用latest storeにも記録される。`data/latest/items/<stable-item-id>.json`は各scalar値の最新レコード、`data/latest/catalog.json`は検出済みsource/value候補の一覧である。IDは`SHA-256(topic + NUL + device_id + NUL + field)`由来のため、BルートとBLE Plugが同じ`power` data typeを使っても衝突しない。catalogは通信断で候補を削除しない。候補から除くメタデータと保存形式は[sensor-collector README](../../services/sensor-collector/README.md)を参照する。

旧固定表示との互換のため、Bルート`power`（`net_power_w`を持つpayload）、SEN66`sen66`、住宅用PV・蓄電池・PCS profileの`power-flow`は、それぞれ`data/latest/broute_power.json`、`sen66.json`、`ichijo_power_flow.json`にも更新する。Plugの`power`はこの旧Bルートcacheを更新しない。collectorは同一ディレクトリの一時ファイルをatomic置換するため、Dashboardは読取り途中のJSONを参照しない。Display Item選択、推奨表示、custom表示と設定保存は現在のDashboardに実装され、設定は`data/dashboard/settings.json`へ保存される。

## BLEセンサ

Gatewayの`omk-ble-sensor-manager`が直接受信（direct）とNode中継（relay）に共通のdecoderと登録台帳を使う。物理`device_key`でセンサを特定し、有効な登録の論理`sensor_id`を通常topicとpayloadの`device_id`に使う。

| 段階 | 送信・保存の条件 |
| --- | --- |
| BLE受信 | アドバタイズ間隔は機器や状態に依存する。GatewayとNative Meshの非Rootがそれぞれ受信する。 |
| Node中継 | 非Rootが約10秒ごとに送信対象をまとめ、Rootが`omk-relay/<relay_node_id>/ble/raw`へpublishする。環境・電力は代表観測、人感・在不在・開閉は状態変化を優先し、同じバッチに複数の変化が入り得る。変化のない行動センサは前回報告から60秒以上経過した観測が対象。空バッチは送らない。 |
| Gatewayの通常topic | 有効なdirect観測から30秒未満のrelayは採用しない。人感・在不在・開閉では推定観測順が逆転するrelayも除く。初回とdirect/relay切替時は即時、その後は機器ごとに最短10秒間隔でpublishする。人感・在不在・開閉・プラグのスイッチ状態が変われば、採用時に間隔を待たずpublishする。 |
| collector | 通常topicを受信し、経路選択後に採用したメッセージごとにJSONLへ保存する。固定周期のサンプリングは行わない。 |
| Harvest | uploader自身が受信・採用した値を受信時刻のJSTの分ごとに集約する。温湿度・CO₂・電力は平均、人感・在不在は最大、開閉は最終状態と変化の有無、スイッチは最終状態を使う。 |

rawはcollectorとuploaderの購読範囲外である。両者は通常topicでもそれぞれの受信に基づいてdirectを30秒優先する。中継の容量制限や[経路選択](../decisions/ble-direct-relay-route-selection.md)があるため、すべての変化が記録されるとは限らない。

directの`measured_at`はGatewayのBLE callback時刻、旧単件relayではraw受信時刻である。バッチでは`measured_at = Gatewayのraw受信時刻 − age_ms`とする。`age_ms`はNodeでの観測からバッチ作成までの経過時間（0〜30,000ミリ秒）である。通信遅延は補正しない。機器管理用の受信時刻はこの補正前の時刻で、JSONLの`received_at`はcollectorが通常topicを受けた時刻である。分境界では、Parquetの観測時刻とHarvestの集約対象の分が異なることがある。

BLEの通常MQTTトピックの`measured_at`は、direct・旧単件relay・[バッチ中継](../decisions/ble-direct-relay-route-selection.md#gatewayでのsensor特定とrelay入力)のすべてでミリ秒付きのISO 8601形式（JST、`+09:00`）とする。更新前のバッチ中継にはUTC（`+00:00`）の記録があるため、比較には各時刻のオフセットを使う。

通常の`omk/<sensor_id>/`配下のpayloadには`source`（`direct`または`relay`）を付け、relayに限り`relay_node_id`を加える。`quality: "normal"`はenvironmentとpowerだけに付ける。

- `environment`には取得できた`temperature_c`、`relative_humidity_percent`、`co2_ppm`、`battery_percent`を含める。
- `motion`の`motion_state`は0=不在、1=検知。Presence Sensor Proでは照度レベル（`light_level`）と、取得できた場合は電池残量（`battery_percent`）も含める。[機種別の取得項目](../../services/ble-sensor-manager/README.md)を参照。
- `contact`の`contact_state`は0=閉、1=開で、timeout-not-closeも開に含める。
- `power`は`power_w`と`switch_state`（0=OFF、1=ON）を含む。Pi実機ではPlug Miniの両fieldが日次JSONLにそのまま保存されることを確認した。

## Bルート接続

Bルート通信はUSBシリアル、OS権限、認証、PANA通信に依存するため、当面はホスト上のsystemdサービスで実行し、コンテナ化しない。Bルート値は`omk/<device_id>/power`などへpublishされ、collectorのJSONL保存とlatest状態キャッシュへ反映される。現在は専用CSVへ保存した後、MQTTへbest-effortで送信する。MQTT切断中の値はMQTT再送用に保持しないため、CSVとcollectorのJSONLの件数が常に一致するとは限らない。

## セキュリティと運用

現在のMosquitto設定はOMK専用LAN内の匿名・平文接続である。認証、ACL、TLSは未実装である。MQTTポートをSORACOM側または他のホストインターフェースに公開してはならない。
