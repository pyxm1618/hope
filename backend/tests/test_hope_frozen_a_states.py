"""Independent audit fixture: local real DB/routes, no actual AI/payment/WeChat/SMS traffic."""
from datetime import datetime
import os
import pytest
from app.hope.clock import BJ_TZ
from app.hope.ai_guide import AIProviderResult, MockAIGuideProvider
from tests.test_hope_h5_browser_smoke import local_browser_server
from tests.test_hope_wechat_once import attach

class ExactReferenceProvider(MockAIGuideProvider):
    """Freeze representative synthetic *responses*, not application DOM or code."""
    def next_step(self, *, turns, slots, followup_count, force_draft, question_only=False):
        questions = [
            ('最近，是什么让你特别想换工作？', ['周末又被叫去加班了', '工作越来越没意思了', '付出和回报不成正比']),
            ('如果周末不用加班，你还想换工作吗？', ['那我倒愿意留下', '还是想换，还有别的原因', '我也说不准']),
            ('如果周末能自己安排，你最想做什么？', ['陪妈妈出去走走', '睡到自然醒', '去见老朋友']),
            ('你最想和妈妈去哪儿？', ['去海边', '回老家', '去山里走走']),
        ]
        if force_draft or followup_count >= len(questions):
            return super().next_step(turns=turns, slots=slots, followup_count=followup_count, force_draft=force_draft, question_only=question_only)
        self.call_count += 1
        question, options = questions[followup_count]
        return AIProviderResult({'type':'ask','question':question,'options':options,'slots':{}}, 'mock', 'audit-reference-fixture', 600, 120, 15)

@pytest.mark.skipif(os.getenv('HOPE_BROWSER_SMOKE') != '1', reason='requires local Chromium')
def test_frozen_matching_a_states():
    with local_browser_server() as (clock, run):
        clock.set(datetime(2026,12,25,20,0,tzinfo=BJ_TZ))
        state=run.app.state
        calls={}
        attach(state, calls)
        state.hope_ai.provider=ExactReferenceProvider()
        run('hope_frozen_a_states.cjs')
        assert not calls.get('sent')
        with state.hope_pg.transaction() as conn:
            assert conn.execute('select count(*) as n from orders').fetchone()['n']==1
            assert conn.execute('select count(*) as n from sealed_wishes').fetchone()['n']==1
