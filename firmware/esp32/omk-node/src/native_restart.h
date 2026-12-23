#pragma once
#include <stdbool.h>
#include <stdint.h>

#define NATIVE_RESTART_HOLDOFF_MS UINT64_C(3600000)
typedef enum { RESTART_TX_CALL_STALL = 1, RESTART_ROOT_OUTAGE = 2 } native_restart_reason_t;
/* Initialize the relay inventory match and retained budget before transport starts. */
void native_restart_init(const char *node_id);
/* Any elected Root can use the budget. Child send stalls additionally require
 * the configured relay ID or an active SEN66. */
bool native_restart_budget_available(uint64_t uptime_ms);
bool native_restart_allowed(uint64_t uptime_ms);
const char *native_restart_previous_reason(void);
/* Plain RTC writes only. Caller commits under its final transport-state guard. */
void native_restart_record(native_restart_reason_t reason, uint32_t call_id, uint32_t age_ms, bool reselected);
