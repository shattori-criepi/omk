#include "switchbot_relay.h"
#include "mesh_diag.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include "esp_timer.h"
#include "esp_rom_crc.h"
#include "freertos/FreeRTOS.h"

#define DEVICE_SLOTS 16
#define MAX_KEYS 64
#define JOIN_US INT64_C(2000000)
#define MAX_AGE_MS INT64_C(30000)
#define PERIOD_US INT64_C(60000000)

typedef struct {
    uint8_t manufacturer_data[31];
    uint8_t service_data[31];
    uint8_t manufacturer_length;
    uint8_t service_length;
    uint8_t state_kind; /* scheduling hint only: 0 unknown, 1 motion, 2 contact */
    uint8_t state;
    int rssi;
    int64_t observed_us;
} relay_sample_t;

typedef struct {
    relay_sample_t best;
    relay_sample_t changes[2];
    uint8_t count;
    bool dirty;
} relay_window_t;

typedef struct {
    bool used;
    uint8_t key[6], address[6];
    relay_sample_t fragments;
    int64_t manufacturer_us, service_us, state_report_us;
    uint8_t kind, state;
    relay_window_t window;
} relay_slot_t;

static portMUX_TYPE lock = portMUX_INITIALIZER_UNLOCKED;
static relay_slot_t slots[DEVICE_SLOTS];
static uint8_t keys[MAX_KEYS][6];
static size_t key_count;
static uint32_t list_digest, link_epoch;
static bool synced, connected;

static int contact_state(uint8_t hal) {
    return hal == 0 ? 0 : (hal == 1 || hal == 2 ? 1 : -1);
}
/* These are priority hints, not a second public device decoder. Raw bytes
 * remain unchanged; the Gateway validates the actual model/schema. Field
 * mappings mirror omk_ble/switchbot.py. Counters/RSSI never trigger events. */
static void state_hint(relay_sample_t *sample) {
    sample->state_kind = 0;
    const uint8_t *service = sample->service_data;
    const uint8_t *manufacturer = sample->manufacturer_data;
    size_t sl = sample->service_length, ml = sample->manufacturer_length;
    int state = -1;
    if (sl) {
        if (sl < 3 || (service[2] & 0x7f) > 100) return;
        uint8_t type = service[0] & 0x7f;
        if (type == 0x64) {
            /* Contact encrypted service data is intentionally not decoded. */
            if (sl != 9 || service[0] != 0x64) return;
            state = contact_state((service[3] >> 1) & 3);
            if (state >= 0) sample->state_kind = 2;
        } else if (type == 0x73) {
            if (sl != 6 || (service[1] & 0x3f) || (service[5] & 0x40) ||
                (service[5] & 0x0c) == 0x0c ||
                ((service[5] & 3) != 1 && (service[5] & 3) != 2)) return;
            state = !!(service[1] & 0x40);
            sample->state_kind = 1;
        } else if ((type == 0x70 || (service[0] == 0x00 && service[1] == 0x20)) &&
                   sl == 7 && ml == 12 && !(manufacturer[7] & ~0xcc)) {
            /* Also prioritize the Gateway's supported, manually confirmed
             * 00/20 Presence layout. This hint never assigns a device model. */
            state = !!(manufacturer[7] & 0x40);
            sample->state_kind = 1;
        }
        /* An explicit non-state/unknown model must not fall through into a
         * coincidentally matching manufacturer payload shape. */
    } else if (ml == 10 && (manufacturer[7] & 0x3f) == 0x2c) {
        state = !!(manufacturer[7] & 0x40);
        sample->state_kind = 1;
    } else if (ml == 13 && (manufacturer[7] & 0x0f) == 0x0c) {
        state = contact_state((manufacturer[7] >> 4) & 3);
        if (state >= 0) sample->state_kind = 2;
    }
    /* Match Gateway preference: known manufacturer Motion/Contact snapshots
     * can be newer than the service snapshot included by active scanning. */
    if (sample->state_kind == 1 && ml == 10 && (manufacturer[7] & 0x3f) == 0x2c)
        state = !!(manufacturer[7] & 0x40);
    if (sample->state_kind == 2 && ml == 13 && (manufacturer[7] & 0x0f) == 0x0c) {
        int manufacturer_state = contact_state((manufacturer[7] >> 4) & 3);
        if (manufacturer_state >= 0) state = manufacturer_state;
    }
    if (sample->state_kind) sample->state = (uint8_t)state;
}
static int nibble(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

static bool registered(const uint8_t key[6]) {
    for (size_t i = 0; i < key_count; ++i)
        if (memcmp(keys[i], key, 6) == 0) return true;
    return false;
}

bool switchbot_relay_apply(const char *ids) {
    size_t length = strlen(ids);
    if (length % 12 || length > MAX_KEYS * 12) return false;
    uint8_t parsed[MAX_KEYS][6];
    size_t count = length / 12;
    for (size_t i = 0; i < count; ++i) {
        for (size_t j = 0; j < 6; ++j) {
            int hi = nibble(ids[i * 12 + j * 2]), lo = nibble(ids[i * 12 + j * 2 + 1]);
            if (hi < 0 || lo < 0) return false;
            parsed[i][j] = (uint8_t)((hi << 4) | lo);
        }
        if (i && memcmp(parsed[i-1], parsed[i], 6) >= 0) return false;
    }
    uint32_t digest = esp_rom_crc32_le(0, (const uint8_t *)ids, length);
    portENTER_CRITICAL(&lock);
    memcpy(keys, parsed, count * 6);
    key_count = count;
    list_digest = digest;
    synced = true;
    for (size_t i = 0; i < DEVICE_SLOTS; ++i)
        if (slots[i].used && !registered(slots[i].key)) slots[i].used = false;
    portEXIT_CRITICAL(&lock);
    return true;
}

bool switchbot_relay_digest(uint32_t *digest) {
    portENTER_CRITICAL(&lock);
    *digest = list_digest;
    bool valid = synced;
    portEXIT_CRITICAL(&lock);
    return valid;
}

void switchbot_relay_link(bool active, uint32_t epoch) {
    portENTER_CRITICAL(&lock);
    if (epoch != link_epoch || connected != active) {
        for (size_t i = 0; i < DEVICE_SLOTS; ++i) slots[i].used = false;
        link_epoch = epoch;
        connected = active;
    }
    portEXIT_CRITICAL(&lock);
}

static relay_slot_t *find_slot(const uint8_t key[6], const uint8_t address[6], int64_t now) {
    relay_slot_t *available = NULL;
    for (size_t i = 0; i < DEVICE_SLOTS; ++i) {
        relay_slot_t *slot = &slots[i];
        if (slot->used && !memcmp(slot->key, key, 6)) {
            if (!memcmp(slot->address, address, 6)) return slot;
            available = slot;
            break;
        }
        if (!available && (!slot->used || now - slot->fragments.observed_us >= PERIOD_US))
            available = slot;
    }
    if (available) {
        memset(available, 0, sizeof(*available));
        memcpy(available->key, key, 6);
        memcpy(available->address, address, 6);
        available->used = true;
    }
    return available;
}

/* A short service fragment (e.g. Plug or CO2) may carry only model
 * evidence. Keep both fields when available, then manufacturer, then service. */
static unsigned evidence(const relay_sample_t *sample) {
    return (sample->manufacturer_length ? 2U : 0U) + (sample->service_length ? 1U : 0U);
}

/* Caller holds lock. A differing company ID supersedes the old BDA binding.
 * Service-only fragments can borrow a physical ID only while its actual
 * manufacturer bytes are still available for the Gateway's decoder. */
static void observe(const uint8_t address[6], int rssi, const uint8_t *md, size_t ml,
                    const uint8_t *sd, size_t sl, int64_t now) {
    if (!synced || !connected) return;
    const uint8_t *key = ml >= 6 ? md : address;
    for (size_t i = 0; i < DEVICE_SLOTS; ++i) {
        relay_slot_t *other = &slots[i];
        if (!other->used || memcmp(other->address, address, 6)) continue;
        if (ml && memcmp(other->key, key, 6)) other->used = false;
        else if (!ml && other->fragments.manufacturer_length >= 6 && now - other->manufacturer_us <= JOIN_US)
            key = other->key;
    }
    if (!registered(key)) return;
    relay_slot_t *slot = find_slot(key, address, now);
    if (!slot) return;
    relay_sample_t *sample = &slot->fragments;
    if (now - slot->manufacturer_us > JOIN_US) sample->manufacturer_length = 0;
    if (now - slot->service_us > JOIN_US) sample->service_length = 0;
    if (ml) {
        memcpy(sample->manufacturer_data, md, ml);
        sample->manufacturer_length = ml;
        slot->manufacturer_us = now;
    }
    if (sl) {
        memcpy(sample->service_data, sd, sl);
        sample->service_length = sl;
        slot->service_us = now;
    }
    sample->rssi = rssi;
    sample->observed_us = now;
    state_hint(sample);
    relay_window_t *w = &slot->window;
    if (sample->state_kind) {
        bool changed = sample->state_kind != slot->kind || sample->state != slot->state;
        if (changed && w->count < 2) w->changes[w->count++] = *sample;
        else if (!changed && w->count) {
            relay_sample_t *tail = &w->changes[w->count-1];
            if (tail->state_kind == sample->state_kind && tail->state == sample->state &&
                now - tail->observed_us <= JOIN_US) {
                int64_t original = tail->observed_us;
                *tail = *sample;
                tail->observed_us = original;
            }
        }
        slot->kind = sample->state_kind;
        slot->state = sample->state;
        if (w->count || now - slot->state_report_us >= PERIOD_US) {
            w->best = *sample;
            w->dirty = true;
        }
    } else if (!w->dirty || (!w->best.state_kind &&
               evidence(sample) >= evidence(&w->best))) {
        w->best = *sample;
        w->dirty = true;
    }
}

void switchbot_relay_handle_observation(const uint8_t address[6], int rssi,
        const uint8_t *md, size_t ml, const uint8_t *sd, size_t sl) {
    if (!address || ml > 31 || sl > 31 || (!ml && !sl) || (ml && !md) || (sl && !sd) ||
        rssi < -127 || rssi > 20) return;
    int64_t now = esp_timer_get_time();
    portENTER_CRITICAL(&lock);
    observe(address, rssi, md, ml, sd, sl, now);
    portEXIT_CRITICAL(&lock);
}

static void hex_bytes(char *out, const uint8_t *data, size_t length) {
    static const char digits[] = "0123456789abcdef";
    for (size_t i = 0; i < length; ++i) {
        *out++ = digits[data[i] >> 4];
        *out++ = digits[data[i] & 15];
    }
    *out = 0;
}

static size_t format_row(char *row, size_t capacity, const uint8_t *address,
                         const relay_sample_t *s, int64_t now) {
    int64_t age_ms = now > s->observed_us ? (now - s->observed_us) / 1000 : 0;
    if (age_ms > MAX_AGE_MS) return 0;
    char addr[13], md[63], sd[63];
    hex_bytes(addr, address, 6);
    hex_bytes(md, s->manufacturer_data, s->manufacturer_length);
    hex_bytes(sd, s->service_data, s->service_length);
    int n = snprintf(row, capacity, "[\"%s\",%d,%" PRId64 ",\"%s\",\"%s\"]",
                     addr, s->rssi, age_ms, md, sd);
    return n > 0 && (size_t)n < capacity ? (size_t)n : 0;
}

/* Sole state-task consumer. Copy bounded observations, never format under the
 * GAP lock. When the group does not fit, make room for its final transition. */
size_t switchbot_relay_collect(char *out, size_t capacity, int64_t now) {
    static struct {
        uint8_t address[6];
        relay_window_t window;
    } snapshot[DEVICE_SLOTS];
    static unsigned first[3];
    portENTER_CRITICAL(&lock);
    for (size_t i = 0; i < DEVICE_SLOTS; ++i) {
        relay_slot_t *slot = &slots[i];
        snapshot[i].window.dirty = slot->used && slot->window.dirty;
        if (!snapshot[i].window.dirty) continue;
        snapshot[i].window = slot->window;
        memcpy(snapshot[i].address, slot->address, 6);
        if (slot->window.best.state_kind) slot->state_report_us = now;
        slot->window.count = 0;
        slot->window.dirty = false;
    }
    portEXIT_CRITICAL(&lock);
    size_t used = 0;
    for (unsigned priority = 0; priority < 3; ++priority) {
        unsigned next = first[priority];
        bool full = false;
        for (size_t j = 0; j < DEVICE_SLOTS; ++j) {
            size_t i = (first[priority] + j) % DEVICE_SLOTS;
            relay_window_t *w = &snapshot[i].window;
            if (!w->dirty) continue;
            unsigned rank = w->count ? 0 : w->best.state_kind ? 1 : 2;
            if (rank != priority) continue;
            const relay_sample_t *samples[3];
            unsigned count = 0;
            for (unsigned k = 0; k < w->count; ++k) samples[count++] = &w->changes[k];
            if (!count || samples[count-1]->state != w->best.state ||
                samples[count-1]->state_kind != w->best.state_kind) samples[count++] = &w->best;
            static char rows[3][168];
            size_t lengths[3], remaining = capacity - used;
            for (unsigned k = count; k-- > 0;) {
                size_t n = format_row(rows[k], sizeof(rows[k]), snapshot[i].address, samples[k], now);
                lengths[k] = n && n + 1 <= remaining ? n : 0;
                if (lengths[k]) remaining -= n + 1;
                else if (n && !full) {
                    next = (unsigned)i;
                    full = true;
                }
#if OMK_DIAGNOSTICS
                const relay_sample_t *entry = samples[k];
                unsigned type = entry->state_kind == 1 && entry->manufacturer_length == 12 &&
                    entry->service_length == 7 ? 3 : entry->state_kind;
                mesh_diag_ble(type, rank == 0, false, lengths[k] == 0);
#endif
            }
            for (unsigned k = 0; k < count; ++k) {
                if (!lengths[k]) continue;
                if (used) out[used++] = ',';
                memcpy(out + used, rows[k], lengths[k]);
                used += lengths[k];
            }
        }
        first[priority] = next;
    }
    return used;
}
