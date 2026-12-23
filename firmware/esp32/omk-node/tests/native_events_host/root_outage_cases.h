/* Drive the real Mesh/MQTT callbacks, policy and executor with a virtual clock. */
static void root_stop(void) { event(MESH_EVENT_STOPPED,NULL); }
static void root_vote(void) { event(MESH_EVENT_VOTE_STARTED,NULL); }

static void test_root_ap_storm(const char *mode) {
    native_recovery_t r; mqtt_context_t c={0};
    uint32_t jitter=strstr(mode,"jitter") ? 30000 : 0;
    uint64_t start=jitter ? UINT64_C(4294900000) : 0;
    at_ms(start);
    native_recovery_init(&r,jitter);
    connected(true);
    if(strstr(mode,"error")) connect_error=ESP_FAIL;
    /* This relay is not authorized for a child stuck-send restart. */
    assert(!native_restart_allowed(start));
    mesh_event_disconnected_t failed={.reason=205,.rssi=-85,.bssid={2,0,0,0,0,20}};
    unsigned losses=0;
    uint32_t first=120000+jitter, second=first+300000+jitter, deadline=600000+jitter;
    for(uint32_t t=0;t<=deadline;t+=1000) {
        at_ms(start+t);
        while(t>=UINT64_C(925000)*losses/303) {
            event(MESH_EVENT_PARENT_DISCONNECTED,&failed);
            ++losses;
        }
        if(t==first) self_organized_hook=disconnect_parent; /* one more epoch inside API */
        recovery_tick(&r,&c);
        unsigned attempts=(t>=first)+(t>=second);
        assert(connect_calls==attempts && state.status.recovery_ok==(connect_error ? 0 : attempts));
        assert(!vote_calls && !reselect_calls && !disable_calls && ble_root);
        assert(state.root_outage && state.root_outage_since_ms==start);
        assert(restart_calls==(unsigned)(t==deadline));
    }
    assert(state.status.recovery_action==REC_NODE_RESTART && state.status.recovery_requests==3);
}

static void test_root_broker_down(void) {
    native_recovery_t r; mqtt_context_t c={0};
    prepare_mqtt(&r,&c,true); puback(&c,1);
    assert(!state.root_outage && !state.qos1_pending);
    /* Brief Wi-Fi loss, same lease immediately, then no MQTT connection.
     * No new QoS1 demand can be enqueued by the disconnected bridge. */
    at_ms(10000); router_loss(-80,true); stop_client(&c);
    connected(true); sdk_acquire(lease().ip_info);
    assert(start_client(&c,state.session.epoch));
    mqtt_context_t old=c;
    for(unsigned t=0;t<=600;++t) {
        at_ms(10000+t*1000);
        if(t%60==0) {
            ip_event_got_ip_t e=lease(); got_ip(&e);
            disconnect_mqtt();
            offer_publication(&c,MESH_MESSAGE_REGISTRATION_STATUS);
        }
        recovery_tick(&r,&c);
        if(t==300) {
            assert(!c.client && state.status.recovery_action==REC_MQTT_RECREATE);
            assert(state.status.recovery_ok==1 && !state.status.recovery_error);
            assert(start_client(&c,state.session.epoch));
            puback(&old,1); puback(&c,1); /* obsolete and disconnected */
        }
        assert(state.session.has_ip && !state.qos1_pending && state.status.mqtt_pubacks==1);
        assert(state.root_outage_since_ms==10000 && state.root_outage);
        assert(restart_calls==(unsigned)(t==600));
    }
    assert(mqtt_destroys==2 && !vote_calls && !connect_calls && !reselect_calls);
}

static void test_root_restart_limit(void) {
    native_recovery_t r; mqtt_context_t c={0};
    native_recovery_init(&r,0);
    connected(true); sdk_acquire(lease().ip_info);
    recovery_tick(&r,&c); /* client creation never succeeds */
    at_ms(601000); recovery_tick(&r,&c); assert(restart_calls==1);
    reset_reason=ESP_RST_SW; native_restart_init(own_id);
    assert(!strcmp(native_restart_previous_reason(),"root_outage"));
    sen66_running=true;
    assert(!native_restart_allowed(3599999) && native_restart_allowed(3600000));
    reset_reason=ESP_RST_TASK_WDT; native_restart_init(own_id);
    assert(!native_restart_previous_reason());
    /* New boot with Gateway still down. Normal recovery remains available. */
    at_ms(1000); root_stop(); event(MESH_EVENT_STARTED,NULL); recovery_gate=false;
    prepare_mqtt(&r,&c,false);
    at_ms(301000); recovery_tick(&r,&c); assert(mqtt_destroys==1);
    assert(start_client(&c,state.session.epoch));
    at_ms(601000); recovery_tick(&r,&c);
    at_ms(1201000); recovery_tick(&r,&c); assert(mqtt_destroys==2);
    at_ms(3599999); recovery_tick(&r,&c); assert(restart_calls==1);
    at_ms(3600000); recovery_tick(&r,&c); assert(restart_calls==2);
}

static void test_root_outage(const char *mode) {
    if(strstr(mode,"_ap_")) { test_root_ap_storm(mode); return; }
    if(strstr(mode,"_broker")) { test_root_broker_down(); return; }
    if(strstr(mode,"_limit")) { test_root_restart_limit(); return; }
    native_recovery_t r; mqtt_context_t c={0};
    prepare_mqtt(&r,&c,true);
    mqtt_context_t old=c;
    at_ms(121000); recovery_tick(&r,&c); assert(mqtt_disconnects==1);
    at_ms(241000); recovery_tick(&r,&c); assert(mqtt_destroys==1);
    assert(state.status.recovery_ok==2);
    client_ready(&c); puback(&old,1); puback(&c,0);
    at_ms(350000); disconnect_mqtt(); mqtt_connected();
    offer_publication(&c,MESH_MESSAGE_REGISTRATION_STATUS);
    at_ms(600999); recovery_tick(&r,&c);
    assert(state.root_outage && state.root_outage_since_ms==1000 && !restart_calls);
    if(strstr(mode,"_ack")) {
        state.status.mqtt_pubacks=UINT16_MAX;
        log_hook=puback_during_selection;
    } else if(strstr(mode,"_role")) log_hook=demote_event;
    else if(strstr(mode,"_sdk")) log_hook=demote_sdk;
    else if(strstr(mode,"_stop")) log_hook=root_stop;
    else if(strstr(mode,"_vote")) log_hook=root_vote;
    at_ms(601000); recovery_tick(&r,&c);
    assert(state.status.recovery_action==REC_NODE_RESTART);
    if(!strcmp(mode,"rec_uplink_stall")) { assert(restart_calls==1); return; }
    assert(!restart_calls && !recovery_gate && native_restart_budget_available(now_ms()));
    if(strstr(mode,"_vote")) {
        event(MESH_EVENT_VOTE_STOPPED,NULL);
        at_ms(720999); recovery_tick(&r,&c); assert(!restart_calls);
        at_ms(721000); recovery_tick(&r,&c); assert(restart_calls==1);
    } else if(strstr(mode,"_ack")) {
        assert(!state.root_outage && state.status.mqtt_pubacks==UINT16_MAX);
        at_ms(1800000); recovery_tick(&r,&c); assert(!restart_calls);
        disconnect_mqtt(); assert(state.root_outage_since_ms==1800000);
    } else if(!strstr(mode,"_sdk")) {
        assert(!state.root_outage);
        if(!state.session.started) event(MESH_EVENT_STARTED,NULL);
        connected(true); recovery_tick(&r,&c);
        assert(state.root_outage_since_ms==601000 && !restart_calls);
    }
}
