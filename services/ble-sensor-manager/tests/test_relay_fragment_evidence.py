"""Pass split, captured Plug advertisements through the production C relay and Python decoder."""
import json
import subprocess
from pathlib import Path

from omk_ble.service import BleManager
from omk_ble.switchbot import decode


def test_real_relay_fragment_join_and_gap_expiry_preserve_model_evidence(tmp_path):
    src = Path(__file__).resolve().parents[3] / "firmware/esp32/omk-node/src"
    (tmp_path / "freertos").mkdir()
    (tmp_path / "freertos/FreeRTOS.h").write_text("""
typedef int portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(p) ((void)(p))
#define portEXIT_CRITICAL(p) ((void)(p))
""")
    (tmp_path / "esp_rom_crc.h").write_text('#include <zlib.h>\n#define esp_rom_crc32_le crc32\n')
    (tmp_path / "esp_timer.h").write_text('#include <stdint.h>\nint64_t esp_timer_get_time(void);\n')
    (tmp_path / "harness.c").write_text(r'''
#include <stdio.h>
#include "switchbot_relay.h"
static int64_t now;
int64_t esp_timer_get_time(void) { return now; }
static void flush(void) {
    char buf[1025]; size_t n=switchbot_relay_collect(buf,1024,now);
    buf[n]=0; printf("[%s]\n",buf);
}
int main(void) {
    uint8_t md[]={2,0,0,0,0,64,0x7f,0x80,0x10,0x96,0,0}, sd[]={0x6a,0,100};
    switchbot_relay_apply("020000000040"); switchbot_relay_link(true,1);
    switchbot_relay_handle_observation(md,-50,NULL,0,sd,sizeof(sd));
    now=200000; switchbot_relay_handle_observation(md,-50,md,sizeof(md),NULL,0);
    now=10000000; flush();
    now+=100000; switchbot_relay_handle_observation(md,-50,md,sizeof(md),NULL,0);
    now=20000000; flush();
}
''')
    binary = tmp_path / "relay"
    subprocess.run(["cc", "-std=c11", "-I", str(tmp_path), "-I", str(src), str(tmp_path/"harness.c"),
                    str(src/"switchbot_relay.c"), "-lz", "-o", str(binary)], check=True)
    decoded = []
    for row in subprocess.check_output([binary], text=True).splitlines():
        [(age, observation)] = BleManager._parse_batch(json.loads(row))
        decoded.append(decode(*observation, "now"))
    assert [item.model for item in decoded] == ["plug_sensor", "unknown_switchbot"]
    assert decoded[0].values == {"switch_state": 1, "power_w": 0.0}
    assert len({item.device_key for item in decoded}) == 1
