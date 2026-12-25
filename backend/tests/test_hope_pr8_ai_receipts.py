"""Read-only V2 companion and exact AI operation receipt regressions."""
import pytest
from fastapi import HTTPException
from app.hope import experiences as ex
from app.hope.auth import resolve_or_create_user
from app.hope.privacy_cases import scoped_delete
from app.hope.ai_guide import AIGuideService, MockAIGuideProvider, AIProviderError
from tests.test_hope_financial_state import START,_env,_buyer
from tests.test_hope_m4_ai_sms_ops import _buy_paid

@pytest.fixture
def family():
    with _env(START) as (pg,gw,cfg,clock):
        assert cfg.mock_mode
        cipher=cfg.build_cipher(); b,_=_buyer(pg,gw,cfg,clock)
        with pg.transaction() as c: f=resolve_or_create_user(c,cfg,openid='receipt-synthetic-friend',now=clock.now_utc())
        eid=_buy_paid(pg,gw,cfg,clock,b)['experience_id']
        s=ex.list_sent_seats(pg,clock,buyer_user_id=b['id'],experience_id=eid)['seats'][0]
        i=ex.create_self_write_invite(pg,cipher,clock,buyer_user_id=b['id'],seat_id=s['seat_id'],expected_seat_version=s['seat_version'],sender_display_name='测试购买者',recipient_label='测试朋友',attached_note_body='合成祝福',confirmed_explicitly=True)
        ex.confirm_claim_invite(pg,cipher,clock,token=i['token'],claimer_user_id=f['id'],claimer_display_name='测试朋友')
        who=dict(user_id=f['id'],seat_id=s['seat_id'])
        def erase():
            req=ex.delete_own_private_content(pg,clock,user_id=b['id'],impact_acknowledged=True,experience_id=eid)
            with pg.transaction() as c: assert scoped_delete(c,uid=b['id'],eid=eid,request_no=req['request_no'],now=clock.now_utc(),actor='synthetic-admin')['status']=='COMPLETED'
        yield pg,cfg,clock,cipher,who,erase

@pytest.mark.parametrize('action',['save','restart'])
def test_open_editor_cannot_change_preserved_draft_after_gift_unavailable(family,action):
    pg,cfg,clock,cipher,who,erase=family
    svc=AIGuideService(pg,cipher,cfg,clock,provider=MockAIGuideProvider())
    svc.submit_turn(**who,request_id='first',user_input='希望一起吃早餐',finish_now=True)
    before=ex.get_or_init_draft(pg,cipher,clock,**who)
    erase()
    after=ex.get_or_init_draft(pg,cipher,clock,**who)
    assert after['status']=='PAIR_UNAVAILABLE' and before['current_wish']==after['current_wish']
    with pytest.raises(HTTPException) as e:
        if action=='save': ex.save_wish_draft(pg,cipher,clock,**who,wish_text='旧标签页继续编辑',expected_draft_version=before['draft_version'])
        else: ex.restart_wish_topic(pg,clock,**who,expected_draft_version=before['draft_version'],expected_step=before['guide_step'],confirmed_explicitly=True,guide_day_budget=cfg.ai_day_attempt_budget)
    assert e.value.status_code==409 and e.value.headers['X-Hope-Error']=='PAIR_UNAVAILABLE'
    final=ex.get_or_init_draft(pg,cipher,clock,**who)
    assert final['current_wish']==after['current_wish'], (action, after['current_wish'], final['current_wish'])

def test_inflight_mock_response_does_not_modify_a_now_readonly_draft(family):
    pg,cfg,clock,cipher,who,erase=family
    p=MockAIGuideProvider()
    def returning(**kw):
        erase()
        return MockAIGuideProvider().next_step(**kw)
    p.next_step=returning
    svc=AIGuideService(pg,cipher,cfg,clock,provider=p)
    with pytest.raises(HTTPException) as e:
        svc.submit_turn(**who,request_id='reply-while-gift-available',user_input='希望一起吃早餐',finish_now=True)
    assert e.value.status_code==409 and e.value.headers['X-Hope-Error']=='PAIR_UNAVAILABLE'
    with pg.transaction() as c:
        rows=c.execute("SELECT role FROM ai_turns WHERE seat_id=%s ORDER BY step_no",(who['seat_id'],)).fetchall()
    assert [x['role'] for x in rows]==['USER_INITIAL']

@pytest.mark.parametrize('variant',['unchanged','changed_text','intervening_edit'])
def test_completed_ai_lost_reply_still_respects_exact_original_and_current_draft(family,variant):
    pg,cfg,clock,cipher,who,_=family
    before=ex.get_or_init_draft(pg,cipher,clock,**who)
    p=MockAIGuideProvider(); ai=AIGuideService(pg,cipher,cfg,clock,provider=p)
    args=dict(**who,request_id='same-transport-request',user_input='希望一起吃早餐',finish_now=True,
              observed_step=before['guide_step'],observed_draft_version=before['draft_version'])
    result=ai.submit_turn(**args)
    if variant=='unchanged':
        assert ai.submit_turn(**args)['idempotent'] and p.call_count==1
        return
    if variant=='intervening_edit':
        ex.save_wish_draft(pg,cipher,clock,**who,wish_text='改为隔周一起晚餐',expected_draft_version=result['draft_version'])
    else:
        args['user_input']='新的想法：一起做晚饭'
    with pytest.raises(HTTPException) as error: ai.submit_turn(**args)
    assert error.value.status_code==409 and p.call_count==1


@pytest.mark.parametrize("operation",["guide_failure","guide_retryable","tone_success","tone_failure","tone_after_delete"])
def test_late_or_new_ai_cannot_modify_or_reopen_pair(family,operation):
    pg,cfg,clock,cipher,who,erase=family
    ai=AIGuideService(pg,cipher,cfg,clock,provider=MockAIGuideProvider())
    ai.submit_turn(**who,request_id="existing",user_input="希望一起吃早餐",finish_now=True)
    before=ex.get_or_init_draft(pg,cipher,clock,**who)
    with pg.transaction() as c:
        draft=c.execute("SELECT * FROM wish_drafts WHERE seat_id=%s",(who["seat_id"],)).fetchone()
        budget=c.execute("SELECT guide_attempts,tone_attempts FROM ai_seat_budgets WHERE seat_id=%s",(who["seat_id"],)).fetchone()
    calls=[]
    provider=MockAIGuideProvider()
    if operation=="tone_after_delete":
        erase()
    def late(**kw):
        calls.append(operation)
        erase()
        if operation=="tone_success": return MockAIGuideProvider().rewrite_tone(**kw)
        raise AIProviderError("MODEL_BAD_OUTPUT","synthetic",retryable=operation=="guide_retryable")
    if operation.startswith("tone"): provider.rewrite_tone=late
    else: provider.next_step=late
    ai=AIGuideService(pg,cipher,cfg,clock,provider=provider)
    with pytest.raises(HTTPException) as e:
        if operation.startswith("tone"):
            ai.switch_tone_once(**who,request_id="blocked-tone",target_tone="gentle",observed_draft_version=before["draft_version"])
        else:
            ai.submit_turn(**who,request_id="blocked-guide",user_input="晚些时候",finish_now=True,
                           observed_step=before["guide_step"],observed_draft_version=before["draft_version"])
    assert e.value.status_code==409 and e.value.headers["X-Hope-Error"]=="PAIR_UNAVAILABLE"
    assert calls==([] if operation=="tone_after_delete" else [operation])
    with pg.transaction() as c:
        after=c.execute("SELECT * FROM wish_drafts WHERE seat_id=%s",(who["seat_id"],)).fetchone()
        used=c.execute("SELECT guide_attempts,tone_attempts,lease_token FROM ai_seat_budgets WHERE seat_id=%s",(who["seat_id"],)).fetchone()
        count=c.execute("SELECT count(*) n FROM ai_usage_ledger WHERE seat_id=%s",(who["seat_id"],)).fetchone()["n"]
        assert after["current_wish_encrypted"]==draft["current_wish_encrypted"] and after["tone_switch_used"]==draft["tone_switch_used"]
        assert not used["lease_token"] and count==1+len(calls)
        assert used["guide_attempts"]==budget["guide_attempts"]+int(operation.startswith("guide"))
        assert used["tone_attempts"]==budget["tone_attempts"]+int(operation in ("tone_success","tone_failure"))
        assert not c.execute("SELECT 1 FROM ai_turns WHERE seat_id=%s AND request_id IN ('ai:blocked-guide','tone:blocked-tone')",(who["seat_id"],)).fetchone()
    assert ex.get_or_init_draft(pg,cipher,clock,**who)["status"]=="PAIR_UNAVAILABLE"


@pytest.mark.parametrize("op",["guide","finish_without_text","tone"])
@pytest.mark.parametrize("later",["same","different_intent","edit","newer_turn","legacy_receipt"])
def test_successful_exact_result_replays_only_current_bound_receipt(family,op,later):
    pg,cfg,clock,cipher,who,_=family
    p=MockAIGuideProvider()
    svc=AIGuideService(pg,cipher,cfg,clock,provider=p)
    if op!="guide":
        svc.submit_turn(**who,request_id="seed",user_input="想有自己的周末")
    before=ex.get_or_init_draft(pg,cipher,clock,**who)
    if op=="tone":
        fn=svc.switch_tone_once
        args=dict(**who,request_id="exact",target_tone="gentle",observed_draft_version=before["draft_version"])
        key="tone:exact"
    else:
        fn=svc.submit_turn
        args=dict(**who,request_id="exact",user_input="希望准时回家" if op=="guide" else "",
                  finish_now=True,observed_step=before["guide_step"],observed_draft_version=before["draft_version"])
        key="ai:exact"
    result=fn(**args)
    assert "_request_intent" not in result
    if later=="different_intent":
        if op=="tone": args["target_tone"]="firm"
        elif op=="finish_without_text": args["user_input"]="原先没有的补充"
        else: args["user_input"]="另一句话"
    elif later=="edit":
        ex.save_wish_draft(pg,cipher,clock,**who,wish_text="这份已经改过",expected_draft_version=result["draft_version"])
    elif later=="newer_turn":
        current=ex.get_or_init_draft(pg,cipher,clock,**who)
        svc.submit_turn(**who,request_id="newer",user_input="我想早点到家",finish_now=True,
                        observed_step=current["guide_step"],observed_draft_version=current["draft_version"])
    elif later=="legacy_receipt":
        # Pre-change results may have historical content but no evidence of
        # every transport parameter. They remain available from the draft GET.
        aad=f"ai_turns:{who['seat_id']}:{key}:meta"
        with pg.transaction() as c:
            row=c.execute("SELECT metadata_encrypted FROM ai_turns WHERE seat_id=%s AND request_id=%s",(who["seat_id"],key)).fetchone()
            meta=cipher.decrypt_json(row["metadata_encrypted"],default={},aad=aad)
            meta.pop("_request_intent")
            c.execute("UPDATE ai_turns SET metadata_encrypted=%s WHERE seat_id=%s AND request_id=%s",(cipher.encrypt_json(meta,aad=aad),who["seat_id"],key))
        assert ex.get_or_init_draft(pg,cipher,clock,**who)["current_wish"]
    with pg.transaction() as c:
        count=c.execute("SELECT count(*) n FROM ai_usage_ledger WHERE seat_id=%s",(who["seat_id"],)).fetchone()["n"]
    if later=="same":
        again=fn(**args)
        assert again=={**result,"idempotent":True}
    else:
        with pytest.raises(HTTPException) as e:fn(**args)
        assert e.value.status_code==409
    with pg.transaction() as c:
        assert c.execute("SELECT count(*) n FROM ai_usage_ledger WHERE seat_id=%s",(who["seat_id"],)).fetchone()["n"]==count


def test_unprovable_no_text_failure_requires_new_deliberate_retry(family):
    pg,cfg,clock,cipher,who,_=family
    ai=AIGuideService(pg,cipher,cfg,clock,provider=MockAIGuideProvider())
    ai.submit_turn(**who,request_id="seed",user_input="想有自己的周末")
    before=ex.get_or_init_draft(pg,cipher,clock,**who)
    p=MockAIGuideProvider(fail_mode="timeout")
    ai=AIGuideService(pg,cipher,cfg,clock,provider=p)
    args=dict(**who,request_id="no-text",user_input="",finish_now=True,
              observed_step=before["guide_step"],observed_draft_version=before["draft_version"])
    failed=ai.submit_turn(**args)
    assert failed["type"]=="fallback_handwritten" and failed["retryable"] and failed["retry_new_request"]
    calls=p.call_count
    with pytest.raises(HTTPException) as e:ai.submit_turn(**args)
    assert e.value.status_code==409 and p.call_count==calls
    ai.provider=MockAIGuideProvider()
    result=ai.submit_turn(**{**args,"request_id":"fresh-no-text"})
    assert result["type"]=="draft"


def test_original_ai_receipt_lookup_is_indexed_in_fresh_schema(family):
    pg,cfg,clock,_,who,_=family
    with pg.transaction() as c:
        index=c.execute("""SELECT indexdef FROM pg_indexes WHERE schemaname=current_schema()
             AND tablename='ai_usage_ledger' AND indexname='idx_ai_usage_ledger_seat_request'""").fetchone()
        assert index and '(seat_id, request_id)' in index["indexdef"]
        eid=c.execute("SELECT experience_id FROM seats WHERE id=%s",(who["seat_id"],)).fetchone()["experience_id"]
        # Worst-case absent receipt in a historical ledger; local synthetic
        # records only. No time-sensitive benchmark assertion.
        c.execute("""INSERT INTO ai_usage_ledger(experience_id,seat_id,request_id,provider,model_name,attempt_no,success,created_at)
                     SELECT %s,%s,'synthetic-index-'||n,'mock','synthetic',1,true,%s
                     FROM generate_series(1,100000) n""",(eid,who["seat_id"],clock.now_utc()))
        c.execute("ANALYZE ai_usage_ledger")
        query="SELECT 1 FROM ai_usage_ledger WHERE seat_id=%s AND request_id=%s LIMIT 1"
        args=(who["seat_id"],"missing")
        plan=c.execute("EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) "+query,args).fetchone()["QUERY PLAN"][0]
        def nodes(node):
            yield node
            for child in node.get("Plans",[]):
                yield from nodes(child)
        assert any(n.get("Index Name")=="idx_ai_usage_ledger_seat_request" for n in nodes(plan["Plan"])),plan
        assert c.execute(query,args).fetchone() is None
