import pytest
from fastapi import HTTPException
from app.hope import experiences as ex
from app.hope.ai_guide import AIGuideService,MockAIGuideProvider
from tests.test_hope_wish_guidance import writer


def test_tone_proposal_requires_adoption_at_observed_version(writer):
    pg,cipher,cfg,clock,who=writer
    svc=AIGuideService(pg,cipher,cfg,clock)
    draft=lambda: ex.get_or_init_draft(pg,cipher,clock,**who)
    svc.submit_turn(**who,request_id='guide',user_input='换工作')
    svc.submit_turn(**who,request_id='finish',user_input='守住周末',finish_now=True)
    before=draft()
    t=svc.switch_tone_once(**who,request_id='tone',target_tone='firm')
    assert draft()['current_wish']==before['current_wish']!=t['candidate_wish']
    assert draft()['draft_version']==t['draft_version']==before['draft_version']
    part=ex.save_wish_draft(pg,cipher,clock,**who,expected_draft_version=t['draft_version'],wish_text=before['current_wish']+'！')
    assert part['analysis_valid'] and draft()['analysis_valid']
    with pytest.raises(HTTPException) as stale:
        ex.save_wish_draft(pg,cipher,clock,**who,expected_draft_version=t['draft_version'],wish_text=t['candidate_wish'],adopt_tone_step=t['guide_step'])
    assert stale.value.status_code==409
    assert draft()['current_wish'].endswith('！')
    svc.submit_turn(**who,request_id='feedback',user_input='写得短一点',editor_feedback=True,finish_now=True)
    assert '写得短一点' not in draft()['my_phrases'] and '守住周末' in draft()['my_phrases']
    changed=ex.save_wish_draft(pg,cipher,clock,**who,wish_text='改成学吉他',expected_draft_version=draft()['draft_version'])
    assert not changed['analysis_valid'] and 'revisit_valid' not in changed


def test_first_timeout_returns_only_real_actions(writer):
    pg,cipher,cfg,clock,who=writer
    svc=AIGuideService(pg,cipher,cfg,clock,provider=MockAIGuideProvider(fail_mode='timeout'))
    r=svc.submit_turn(**who,request_id='error',user_input='想写完这句话')
    assert r['can_save_draft'] and not r['can_confirm'] and not r['guide_received']
    assert ex.get_or_init_draft(pg,cipher,clock,**who)['current_wish']==r['current_wish']
