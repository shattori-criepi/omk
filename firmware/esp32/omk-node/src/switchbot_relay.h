#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Sorted concatenated lower-case physical IDs, six bytes each. */
bool switchbot_relay_apply(const char *keys);
bool switchbot_relay_digest(uint32_t *digest);

void switchbot_relay_handle_observation(const uint8_t address[6], int rssi,
                                        const uint8_t *manufacturer_data, size_t manufacturer_length,
                                        const uint8_t *service_data, size_t service_length);

void switchbot_relay_link(bool active, uint32_t epoch);
/* Comma-separated compact rows. Only the state task calls this function. */
size_t switchbot_relay_collect(char *out, size_t capacity, int64_t now_us);
