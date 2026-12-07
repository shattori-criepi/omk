/* Reproduce the SEN66-002 outage through production callbacks and recovery.
 * The closed SDK and RF are doubled; no alternative timeout policy is used. */
static void test_outage(const char *mode) {
    sen66_running=true;
    delivery_init(strstr(mode,"jitter") ? 30000 : 0);
    if(!strcmp(mode,"outage_busy")) {
        router_loss(0,true);
        recovery_tick(&tx_controller,&tx_context);
        at_ms(121000); sdk_busy=true;
        recovery_tick(&tx_controller,&tx_context);
        assert(!state.status.recovery_requests && !tx_controller.mesh_after);
        at_ms(122000); sdk_busy=false;
        recovery_tick(&tx_controller,&tx_context);
        assert(reselect_calls==1 && state.status.recovery_ok==1 && !restart_calls);
        return;
    }
    if(!strcmp(mode,"outage_receipt_age")) {
        delivery_run(1000,181000,true,false);
        assert(reselect_calls==1 && state.child_outage);
        /* Accepted proof from before this outage cannot close it at arrival. */
        at_ms(182000);
        assert(delivery_ack(delivery_seq-4,151) && state.child_outage);
        recovery_request_t old={.action=REC_CHILD_RESELECT,.epoch=state.session.epoch,
            .child_outage=true,.child_outage_id=state.child_outage_id};
        assert(recovery_valid(&old));
        child_receipt_recovered();
        assert(!state.child_outage);
        /* Even at the same millisecond, a new outage cannot revive an old request. */
        router_loss(0,true); connected(false);
        assert(!recovery_valid(&old));
        child_receipt_recovered();
        delivery_run(183000,900000,true,true);
        assert(reselect_calls==1 && !restart_calls);
        return;
    }
    if(!strcmp(mode,"outage_natural") || strstr(mode,"_race")) {
        at_ms(10000); router_loss(0,true);
        at_ms(40000); connected(false);
        if(!strcmp(mode,"outage_natural")) {
            at_ms(50000); child_receipt_recovered();
            assert(!state.child_outage);
            delivery_run(51000,900000,true,true);
            assert(!reselect_calls && !restart_calls);
        } else {
            at_ms(130000);
            if(!strcmp(mode,"outage_receipt_race")) log_hook=child_receipt_recovered;
            else if(!strcmp(mode,"outage_event_race")) log_hook=disconnect_parent;
            else role_query_hook=reconnect_root;
            recovery_tick(&tx_controller,&tx_context);
            if(!strcmp(mode,"outage_event_race")) {
                assert(reselect_calls==1 && state.status.recovery_ok==1 && state.child_outage);
                assert(state.status.parent_disconnect_count==2 && !restart_calls);
                return;
            }
            assert(state.status.recovery_requests==1 && !state.status.recovery_ok && !reselect_calls);
            assert(!state.child_outage && !restart_calls);
        }
        return;
    }
    bool flap=!strcmp(mode,"outage_flap");
    bool failure=!strcmp(mode,"outage_api_failure");
    reselect_error=failure ? ESP_FAIL : ESP_OK;
    unsigned losses=0;
    uint64_t first=120000+tx_controller.jitter_ms;
    uint64_t interval=300000+tx_controller.jitter_ms;
    for(uint64_t t=0;t<=22170000;t+=1000) {
        at_ms(1000+t);
        if(flap) {
            if(t && t%10000==0) {
                connected(false);
                delivery_offer(delivery_seq,now_ms()/1000,true);
                delivery_seq+=2; /* SDK success without any Root receipt. */
            }
            if(!t || t%10000==5000) { router_loss(0,true); ++losses; }
        } else {
            while(losses<6858 && t>=UINT64_C(22170000)*losses/6858) {
                router_loss(-83,true); ++losses;
            }
        }
        recovery_tick(&tx_controller,&tx_context);
        unsigned expected=t<first ? 0 : 1+(t-first)/interval;
        assert(reselect_calls==expected && state.status.recovery_requests==expected);
        assert(state.status.recovery_ok==(failure ? 0 : expected));
        assert(!restart_calls && !disconnect_calls && !disable_calls && !ble_root && sen66_running);
    }
    assert(state.status.parent_disconnect_count==losses && state.child_outage);
    assert(state.child_outage_since_ms==1000);
    if(!flap) assert(losses==6858 && state.parent_losses<=1);
}
