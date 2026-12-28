# BLE direct / ESP32 Node relayの経路選択

- **決定日:** 2026-08-17
- **ステータス:** 採用
- **対象:** SwitchBot BLE sensorをGateway direct BLEとESP32 Node relayの両方で受信する経路

## 背景

OMKでは、BLEセンサを次の二つの経路で受信できる。

1. Gateway Raspberry PiがBlueZで直接BLEアドバタイズを受信する経路
2. 非RootのNodeがBLEアドバタイズを受信し、Mesh経由でRootへ渡し、RootがMQTTでGatewayへ送る経路（[現行配布版の役割分担](esp-wifi-mesh-node-networking.md)）

これはBLE到達範囲の拡大と通信冗長化に有効である。一方、同じ物理センサを両方が受信すると、同じ測定値がJSONL一次保存とHarvestの1分集約へ二重に入る。特にHarvestでは、二つの経路をそのまま平均に加えると値の重み付けが変わり、データの信頼性を損なう。

## 決定

BLEアドバタイズ単位で「同じBLE受信データか」を厳密に照合しない。OMKではすべてのBLE受信データを保存することより、最終的な1分集約値を安定させることを優先する。そのため、測定値の同一性ではなく、deviceごとに現在採用する受信経路を選択する。

- Gateway direct BLEを主系とする。
- ESP32 Node relayをfallbackとする。
- 有効なdirect observationを受信したら、通常のsensor topicへのpublishのrate limitや値変化と独立してdeviceごとの`last_direct_seen`を更新する。
- direct受信から30秒**未満**のrelayは破棄する。
- direct受信から30秒**以上**経過したrelayは採用する。
- directが復帰したら、その最初のdirectから即時に主系へ戻す。
- freshness判定はwall clockではなくmonotonic時刻で行う。
- 状態はdeviceごとに独立させる。

採用時は約10秒ごとに受信する機器を想定し、1〜2回の受信漏れで経路が切り替わらないよう30秒を選んだ。実際のアドバタイズ間隔は機器や状態によって異なる。

## Gatewayでのsensor特定とrelay入力

現行配布版の非Root Nodeは、SwitchBotのmanufacturer data（company ID 0x0969）の先頭6バイト、取得できない場合はBDAでGatewayの有効登録一覧と照合する。照合後に最大16台を追跡し、同一BDAのmanufacturerとfd3d service断片を2秒以内で結合する。異なるBDAと物理IDの対応はmanufacturerで確認できた間だけ使う。機種の復号と論理IDへの対応付けはGatewayが担当する。

```text
switchbot:<12桁lowercase hex>
```

例:

```text
switchbot:020000000001
```

NodeからGatewayへの入力は、通常のsensor topicではなく次の内部topicである。

```text
omk-relay/<relay_node_id>/ble/raw
```

現行配布版はNative v2の共通フィールドと`relay_node_id`に`batch_v: 1`と`rows`を加える。各行は`[BDA, RSSI, age_ms, manufacturer_hex, service_hex]`。欠けたデータは空文字列とする。`age_ms`はNodeでの観測からバッチ作成までの経過ミリ秒で、30秒を超える観測は送らない。

接続と有効登録一覧の同期が済んだ非Rootは、10秒ごとに最大1,024バイトの1パケットを組み立てる。人感・在不在・開閉と判定できた観測は状態変化を優先し、同一機器でも窓内の変化を最大2件と、必要に応じて最後の状態を収める。変化がない場合は前回の状態報告から60秒以上経過した観測を対象とする。次に環境・電力などの代表観測を収める。送る観測がなければ送信しない。容量を超えた変化や窓内のすべての観測の配送は保証しない。

以下は現行配布版の温湿度計の例である。Gatewayは旧版の単発v1/v2にも対応する。

```json
{
  "protocol_version": 2,
  "node_id": "112233445566",
  "boot_id": "0123456789abcdef",
  "seq": 1,
  "revision": 0,
  "relay_node_id": "112233445566",
  "batch_v": 1,
  "rows": [["020000000001", -45, 9000, "0200000000013903069838", "540064069838"]]
}
```

`omk-relay/...`は`sensor-collector`と`harvest-uploader`が購読する`omk/#`の外に置く。したがって、Gatewayでsensorを特定する前のrelay入力はJSONL保存・Harvest集約へ入らない。

GatewayのBLE Sensor Managerは既存registryで`device_key`に対応するsensorを特定する。登録済みかつenabledなenvironment、motion、contact、power sensorを、それぞれの通常topicへ再publishする。バッチ内では`age_ms`の大きい順に処理する。人感・在不在・開閉では、中継Nodeに関係なく直前に採用した中継観測より推定観測時刻が古い状態を破棄する。directの優先判定と機器の鮮度判定には受信時刻を使う。[通常トピックへの配信と保存・集約](../developer/data-and-mqtt.md#bleセンサ)を参照。

上のバッチを2026年12月1日12時00分05秒（JST）に受信し、`switchbot:020000000001`を`th-001`に対応付けた例を示す。`age_ms`が9,000なので、推定観測時刻は9秒前の11時59分56秒（JST）となる。現行のバッチ中継では、同じ時刻を02時59分56秒（UTC）として`measured_at`に出力する。

```text
omk/th-001/environment
```

```json
{
  "device_id": "th-001",
  "measured_at": "2026-12-01T02:59:56.000+00:00",
  "quality": "normal",
  "temperature_c": 24.6,
  "relative_humidity_percent": 56,
  "battery_percent": 100,
  "source": "relay",
  "relay_node_id": "112233445566"
}
```

未登録またはdisabledの`device_key`は通常のsensor topicへpublishしない。自動登録もしない。direct側も同じ`omk/th-001/environment`へ`source: "direct"`を付けてpublishするため、後段は経路に関係なく同じ`device_id`単位で判定できる。

Node自身の`logical_id`（例: `sen66-001`）と、NodeがrelayするBLE sensorの`device_key`およびGatewayの`sensor_id`は別概念である。Nodeのlogical IDをBLE sensor IDへ流用しない。

## selectorの適用位置

BLE Sensor Managerは、登録済みsensorの有効なdirect observationを受信するたびにfreshnessを更新し、directが新しい間はrelayを通常topicへpublishしない。direct復帰時は通常のrate limitにかかわらず最初のdirectをpublishする。

MQTT broker上でdirectとrelayが同じ`omk/<sensor_id>/{environment,motion,contact,power}`へ届いた場合にも備え、独立したsinkでも同じ30秒境界の選択を行う。

- `sensor-collector`: JSONL append直前
- `harvest-uploader`: `MinuteAggregator.ingest()`直前

両サービスは独立したMQTT clientとして`omk/#`を購読し、各clientが受信したdirectメッセージの時刻を基準に選択する。BLE Sensor Managerが持つBLE受信ごとの時刻は共有しない。`source`がない旧payloadは移行互換のため従来どおり通過させる。SEN66、Bルート、住宅用PV・蓄電池・PCS profileの`power-flow`などBLE sensorの通常topic以外は対象外である。

## 採用時の実機E2E確認

以下は採用時の試験記録である。現在は上記のとおりBLE Sensor Managerでもrelayを抑止するため、direct正常時に両sourceがbrokerへ流れることは通常動作の要件ではない。

- **direct + relay同時動作:** broker上で`omk/th-001/environment`の`source=direct`と`source=relay`を確認した。collector JSONLにはdirectだけが保存され、relayは抑止された。
- **direct停止:** Gateway Bluetoothを`rfkill`でsoft blockし、BLE Sensor Managerを動作させたままdirectを途絶させた。30秒以上経過後、collector JSONLへ`source=relay`が保存された。
- **direct復帰:** Gateway Bluetoothを復帰させてBLE scanを再開すると、最初のdirectから即時に`source=direct`へ戻り、以降のrelayは再びJSONLから抑止された。

したがって、`direct正常 → direct断 → relay fallback → direct復帰`のE2E動作を確認済みである。

Presence Sensor Proでは、Node relayがmanufacturer dataとfd3d service dataを結合して送信できることを確認した。Gateway内蔵Bluetoothでは同機器のScan Responseを取得できない実機差があるため、Node relayとは別のdirect BLE側制約として扱う。SEN66とraw relayの同時動作では、不要なraw publishを発生源で抑えることで、SEN66 telemetry、Mesh status、MQTTが継続することを確認した。

## 制約と今後

採用時の試験では、Gateway Bluetoothを`rfkill block bluetooth`後に`rfkill unblock bluetooth`してもBlueZ scanは自動復帰せず、BLE Sensor Managerの再起動が必要だった。これはroute selectorとは別の復旧上の制約である。

Node relayには次の現時点の制約がある。

- Meter / Meter Plus、Meter Pro CO2、防水温湿度計、人感、Presence Sensor Pro、開閉、Plug MiniをGateway decoderと同じ経路で扱う。
- 非Rootの追跡枠と送信容量には上限がある。登録一覧の上限と同期条件は[ファームウェアのBLE中継と再接続](../../firmware/esp32/omk-node/README.md#ble中継と再接続)を参照。

長期運用では、SEN66の欠測、relay経由の異常、`parent_disconnect_count`、`mqtt_disconnect_count`、Mesh parent変更、root交代、意図しない再起動、heapの継続的低下を確認する。
