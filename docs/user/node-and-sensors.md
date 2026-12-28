# OMK Nodeで計測範囲を拡張する

Gatewayから離れた部屋や別の階でも計測したいときに、OMK Nodeを追加する必要があるかを判断するページです。OMK Nodeは、AtomS3 LiteにOMK用ファームウェアと設定を導入した端末です。SEN66を接続して計測するほか、センサや別のNodeから届いたデータをGatewayへ送る役割も担えます。

## Gatewayへ直接届く場合は、そのまま使う

BLEセンサの電波がGatewayへ届き、計測値が更新されていれば、そのセンサのためにNodeを追加する必要はありません。SEN66 NodeもGatewayと通信できていれば、1台で計測を続けられます。

```mermaid
flowchart LR
    ble["BLEセンサ"] -->|BLE| gw["Gateway"]
    sen["SEN66 Node"] -->|Wi-Fi| gw
```

## BLEセンサの電波が届かない場合

Gatewayへ直接届かないBLEセンサの電波をNodeで受け、Gatewayへ届けるのが「BLE中継」です。現行のNative Meshでは、**既設のSEN66 Nodeを含めて最低2台のNode**が必要です。GatewayとWi-Fiでつながる1台（Root）はBLEをスキャンしません。センサの電波を受けるのはほかのNode（非Root）です。

```mermaid
flowchart LR
    ble["離れた場所のBLEセンサ"] -->|BLE| receiver["非RootのNode"]
    receiver -->|Mesh| root["RootのNode"]
    root -->|Wi-Fi| gw["Gateway"]
```

Rootは自動で選ばれるため、2台あってもセンサの近くのNodeがRootになると、もう1台に電波が届かなければ中継できません。非RootのNode 1台が同時に追跡できるSwitchBot機器は16台までです。

初回登録はGatewayの近くで行い、設置場所へ戻してから「機器管理」でセンサの「最終受信」が更新されるか確認します。中継でしか受信できない未登録センサは探索候補に表示されません。

## 離れたNodeの通信が届かない場合

SEN66 NodeなどがGatewayと直接通信できないときは、その間に別のNodeを置き、Node同士でデータを運べます。これが「Mesh中継」です。間に置くNodeには、離れたNodeとGatewayの両方へ通信できる位置を選びます。

```mermaid
flowchart LR
    far["離れたSEN66 Node"] -->|Mesh| middle["間に置くOMK Node"]
    middle -->|Wi-Fi| gw["Gateway"]
```

BLE中継とMesh中継は併用できます。非RootのNodeは、BLEセンサの電波を受けながら、別のNodeから届いたデータも中継できます。

図は通信経路の例です。実際のNode間通信にはESP-WIFI-MESHを使い、配置や電波の状態に応じて経路が選ばれます。すべてのNode同士が直接つながる必要はありません。

## SEN66 Nodeと中継専用Nodeを選ぶ

SEN66 Nodeも計測しながらMeshに参加し、非RootならBLE中継もできます。既に設置したSEN66 Nodeで届くなら、専用のNodeを増やす必要はありません。

その場所でSEN66を計測する必要がなく、通信範囲を広げたい場合は、センサを接続しない「中継専用Node」を置きます。どちらのNodeも設置場所でUSB電源から常時給電するため、電源を確保できる場所を選びます。壁や階、金属によって電波の届き方が変わるので、設置後に通信を確認して位置を調整します。

中継専用Nodeが必要と判断したら、[「中継専用OMK Nodeをセットアップする」](relay-node-setup.md)で準備・設定・設置を行います。SEN66の計測も追加する場合は、[「3-1. SEN66 Nodeの組み立て」](sen66-node-assembly.md)を参照してください。
