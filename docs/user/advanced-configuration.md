# 標準構成以外・高度な構成

[「1-1. OMK導入ガイド」](getting-started.md)の標準構成を理解した後で、表示端末や外部通信を変更する際の参照ページです。以下の標準構成以外の組み合わせは、OMKでは実機で動作確認していません。

## PCやタブレット等からDashboardを使う場合

[「4-1. Dashboardの使い方」](dashboard.md#omk-apの接続情報を見る)に従い、Touch Display 2の「OMKアクセスポイント参照」でSSIDとパスワードを表示し、PCやタブレット等をそのWi-Fiへ接続します。ブラウザで`http://192.168.50.1:8000/`を開いてください。OMK APはGateway・Node・管理端末を結ぶローカルネットワークです。接続したPC等の外部通信はGateway経由では転送せず、外部通信が必要なGateway自身はOnyxを使います。

SSID・パスワードの入力の代わりに、端末が対応していれば接続用QRコードも使えます。

## 別のディスプレイ・ディスプレイなし

ディスプレイなしで構築する場合は、`setup-omk-gateway.sh`に`--no-kiosk`を追加します。別のディスプレイを使う場合も、標準kioskはTouch Display 2（DSI-1）の回転・タッチ設定を含むため、そのままの適合を前提にせず、表示環境を個別に調整してください。

画面からAP接続情報を見られない場合は、AP切り替え前にSSIDとパスワードを控えます。既存Wi-Fi（`wlan0`）経由のSSH接続では、セットアップ中の`Show the OMK AP password now?`に`y`と答えます。有線LAN経由や本体の端末ではこの質問が出ません。代わりに、`Activate omk-ap now?`が表示されたら、切り替え前にGatewayの別の端末画面で次を実行します。

```bash
nmcli -g 802-11-wireless.ssid connection show omk-ap
sudo nmcli --show-secrets -g 802-11-wireless-security.psk connection show omk-ap
```

PCをOMK APへ接続したら、`ssh omkdev@192.168.50.1`でGatewayを操作できます。AP接続情報は第三者へ共有しないでください。

## Onyxなし・有線LANで外部通信する

Onyxを使わない場合は、初回・再開・更新の`setup-omk-gateway.sh`コマンドから`--with-soracom`を外します。OMK APは標準どおり有効にし、外部通信が必要なGatewayをインターネットに接続できる有線LANへ接続します。

初回セットアップ、AP切り替え後のBLE・Bルートサービス導入、更新にはダウンロードが必要です。APへ接続したPCからインターネットを共有できるわけではありません。Gateway自身の通信経路を確保してください。構築後のローカル計測・保存・表示は外部通信なしでも利用できます。

DashboardやMQTTは、標準ではGateway本体とOMK AP向けに公開されます。有線LANや家庭内Wi-Fiへ接続しただけでは、そのネットワーク上からDashboardへアクセスできません。

## plan-DUのSIMを使う

初回・再開・更新のいずれも、`--with-soracom`付きのGatewayセットアップコマンドの先頭に`SORACOM_APN=du.soracom.io`を付けます。接続中の`soracom`は維持されますが、未接続時に指定を省くと既存のAPNも既定の`soracom.io`に変更される場合があります。Onyxの個別設定なら次を使います。

```bash
./scripts/setup-soracom-onyx.sh --apn du.soracom.io
```

接続中のOnyxを保持する処理があるため、既存接続のAPN変更まで自動反映されるとは限りません。[「Gatewayソフトウェアを更新・保守する」](gateway-maintenance.md#soracom-onyxを追加再設定する)と設定結果を確認してください。

## 家庭内Wi-Fiを使う構成について

標準のOMK APを家庭内Wi-Fiに置き換えるには、ネットワーク設計と設定の変更が必要です。Nodeの接続先SSIDだけを変える手順では完了しません。

- DashboardからのNode初回設定は、Gatewayの`omk-ap`プロファイルからWi-Fi情報を取得します。
- DashboardとMQTTのコンテナはIPv4ループバックにだけ公開され、OMK AP用の中継口は`192.168.50.1`・`wlan0`に制限されています。
- OMK APから外部インターフェースへの転送は遮断し、AP側のIPv6と上流DNS問い合わせも無効にしています。
- Raspberry Piの内蔵Wi-Fiは標準構成ではAP専用です。同じ内蔵Wi-Fiを既存Wi-Fiへの外部接続にも使う手順は提供していません。

変更を検討する場合は、[「Gatewayネットワーク設計」](../developer/networking.md)と[「OMK ESP32 Node」](../../firmware/esp32/omk-node/README.md)で、Gatewayへの到達性、provisioning、管理画面の公開範囲を確認してください。

## 高度なNode構成とクラウド連携

- [「OMK Nodeで計測範囲を拡張する」](node-and-sensors.md)：BLE中継とNode間Mesh中継の使い分け・詳細図。
- [「OMK ESP32 Node」](../../firmware/esp32/omk-node/README.md)：手動設定、Mesh、診断の技術情報。
- [「データ経路とMQTT仕様」](../developer/data-and-mqtt.md)：Gateway内部の受信・保存・送信。
- [「harvest-uploader」](../../services/harvest-uploader/README.md)：SORACOM Harvestへの送信項目・集約方法・再送条件。

## 計測データをローカルだけに保存する

標準セットアップにはHarvest送信を無効にするオプションがありません。`--with-soracom`を外してもOnyxの設定を省くだけで、`harvest-uploader`は起動します。既定の送信先は`http://harvest.soracom.io`です。

既設機器がある場合などは、起動から停止までの間にも送信を試みることがあります。導入・更新中も外部へデータを出せない場合は、ダウンロードに必要な通信を確保しつつ、あらかじめネットワーク側で送信先への通信を制限し、**停止を確認するまで制限を維持してください。**

- 新規導入では、Gatewayセットアップの手順6が完了したら、センサやBルートの設定を始める前に次の操作を行います。
- 更新やセットアップの再実行では、`harvest-uploader`が再び起動します。**成功・失敗・中断を問わず、処理終了後に毎回、次の操作で停止し、状態を確認してください。** 通常の`docker compose up`を実行した後も同様です。

```bash
cd ~/projects/omk
docker compose stop harvest-uploader
docker compose ps -a harvest-uploader
```

状態が`Exited`になったことを確認してください。この操作で停止するのはHarvest送信だけです。ローカルでの計測・保存・表示や、Gatewayのほかの外部通信は続きます。

再開時に停止中の計測分を保存ファイルから読み出して送ることはありません。ただし、停止前の未送信分がキューに残っていると、起動時に期限内の分が再送される場合があります。

## 機器を追加した構成の費用例

Gateway、ディスプレイ、OnyxとSIM、Bルート、SEN66 Nodeを含む複数のOMK NodeやBLEセンサを含む購入例では、**約10万円**です（2026年8月時点）。通信費・送料・3Dプリント費用は含みません。選ぶ構成によって総額は変わるため、購入時の価格は各販売元で確認してください。
