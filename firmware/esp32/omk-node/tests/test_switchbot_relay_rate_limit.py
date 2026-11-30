"""Run the production admission and batching logic with an injected monotonic clock."""
import json
from pathlib import Path
import subprocess

SRC = Path(__file__).parents[1] / "src"


def test_filter_window_events_and_capacity(tmp_path):
    (tmp_path / "freertos").mkdir()
    (tmp_path / "freertos/FreeRTOS.h").write_text("""
typedef int portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(p) ((void)(p))
#define portEXIT_CRITICAL(p) ((void)(p))
""")
    (tmp_path / "esp_rom_crc.h").write_text('#include <zlib.h>\n#define esp_rom_crc32_le crc32\n')
    (tmp_path / "esp_timer.h").write_text('#include <stdint.h>\nint64_t esp_timer_get_time(void);\n')
    (tmp_path / "test.c").write_text(r'''
#include <assert.h>
#include "switchbot_relay.c"
static int64_t clock_us;
int64_t esp_timer_get_time(void) { return clock_us; }
static char rows[1025];
static size_t flush(size_t limit) {
    size_t n = switchbot_relay_collect(rows, limit, clock_us);
    assert(n <= limit);
    rows[n] = 0;
    return n;
}
static void receive(const uint8_t *addr,const uint8_t *m,size_t ml,const uint8_t *s,size_t sl) {
    clock_us += 100000;
    switchbot_relay_handle_observation(addr,-50,m,ml,s,sl);
}
int main(void) {
    uint8_t md[13] = {2,0,0,0,0,1,0x70,0x5c,0,0x53,0,0x51,0xc1};
    uint8_t addr[6] = {2,0,0,0,0,99}, sd[] = {0x64,0,100,2,0,0,0,0,0};
    uint32_t digest;
    assert(!switchbot_relay_digest(&digest));
    switchbot_relay_link(true,1);
    receive(md,md,13,NULL,0); assert(!slots[0].used && !flush(1024));
    assert(switchbot_relay_apply("020000000001"));
    assert(!switchbot_relay_apply("bad") && switchbot_relay_digest(&digest));
    assert(digest == crc32(0,(const unsigned char*)"020000000001",12));
    receive(md,addr,6,NULL,0); assert(!slots[0].used);
    receive(addr,NULL,0,sd,9); assert(!slots[0].used);
    receive(addr,md,13,NULL,0); receive(addr,NULL,0,sd,9);
    md[7] = 0x4c; receive(addr,md,13,NULL,0);
    md[7] = 0x5c; receive(addr,md,13,NULL,0);
    clock_us += 9950000;  /* State task runs just after the ten-second boundary. */
    assert(flush(1024)); puts(rows); assert(!flush(1024));
    receive(addr,md,13,NULL,0); assert(!flush(1024));
    clock_us += PERIOD_US; receive(addr,md,13,NULL,0); assert(flush(1024));
    switchbot_relay_link(false,2); receive(md,md,13,NULL,0); assert(!flush(1024));
    switchbot_relay_link(true,3); receive(md,NULL,0,sd,9); receive(md,md,13,NULL,0);
    assert(flush(1024)); assert(strstr(rows,"64006402"));
    receive(md,md,13,NULL,0); assert(switchbot_relay_apply("")); assert(!flush(1024));
    assert(switchbot_relay_digest(&digest) && !digest);

    char too_many[65*12+1]; memset(too_many,'0',sizeof(too_many)-1); too_many[sizeof(too_many)-1]=0;
    assert(!switchbot_relay_apply(too_many) && switchbot_relay_digest(&digest) && !digest);
    assert(switchbot_relay_apply("020000000003"));
    uint8_t presence[]={2,0,0,0,0,3,0x20,0x8c,0,4,0,0x8c};
    uint8_t presence_sd[]={0x00,0x20,0x64,1,0x10,0xcc,0xc8};
    receive(presence,presence,12,presence_sd,7);
    presence[7]=0xcc; receive(presence,presence,12,NULL,0);
    presence[7]=0x8c; receive(presence,presence,12,NULL,0);
    assert(flush(1024)); assert(strstr(rows,"20cc") && strstr(rows,"208c"));

    presence[7]=0xcc; receive(presence,presence,12,NULL,0);
    clock_us += 30000000; assert(flush(1024));
    presence[7]=0x8c; receive(presence,presence,12,NULL,0);
    clock_us += 30001000; assert(!flush(1024));

    char keys_text[16*12+1]; uint8_t env[31] = {2};
    for(unsigned i=0;i<16;i++) snprintf(keys_text+12*i,13,"0200000000%02x",i);
    assert(switchbot_relay_apply(keys_text));
    bool covered[15] = {0};
    for(unsigned round=0;round<16;round++) {
        for(unsigned i=0;i<15;i++) {
            env[5]=i;
            receive(env,env,31,NULL,0); receive(env,env,31,NULL,0);
        }
        md[5]=15; md[7]=round%2 ? 0x4c : 0x5c; receive(md,md,13,NULL,0);
        assert(flush(820)); assert(strstr(rows,"02000000000f"));
        assert(strlen(rows)>600 && strlen(rows)<=820);
        for(unsigned i=0;i<15;i++) {
            char address[16]; snprintf(address,sizeof(address),"\"0200000000%02x\"",i);
            covered[i] |= strstr(rows,address)!=NULL;
        }
    }
    for(unsigned i=0;i<15;i++) assert(covered[i]);
    return 0;
}
''')
    binary = tmp_path / "test"
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-fsanitize=undefined",
                    "-I", str(tmp_path), "-I", str(SRC), str(tmp_path / "test.c"), "-lz", "-o", str(binary)], check=True)
    output = subprocess.check_output([binary], text=True)
    rows = json.loads(f"[{output.strip()}]")
    assert [row[3][14:16] for row in rows] == ["5c", "4c", "5c"]
    assert rows[0][2] > 10_000 > rows[-1][2]
    assert all(row[4] == "640064020000000000" for row in rows)
