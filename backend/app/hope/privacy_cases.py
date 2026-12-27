"""Per-purchase privacy operations. Never delete another writer's copy or financial evidence."""
import json

from fastapi import HTTPException
from .experiences import _acquire_user_privacy_barrier, require_participant_experience


def scoped_delete(c, *, uid, eid, request_no, now, actor, replay=False):
    _acquire_user_privacy_barrier(c,uid)
    exp=require_participant_experience(c,eid,uid)
    c.execute("SELECT id FROM seats WHERE experience_id=%s ORDER BY id FOR UPDATE",(eid,))
    r=c.execute("SELECT * FROM deletion_requests WHERE request_no=%s FOR UPDATE",(request_no,)).fetchone()
    if not r or (r["user_id"],r["experience_id"],r["scope"],r["impact_acknowledged"])!=(uid,eid,"EXPERIENCE_PRIVATE_CONTENT",True):
        raise HTTPException(409,"删除回执与本人的该笔申请不符")
    if r["status"]=="COMPLETED": return {"request_no":request_no,"status":"COMPLETED"}
    content=c.execute("""SELECT id,seat_id,updated_at FROM wish_drafts WHERE owner_user_id=%s AND experience_id=%s FOR UPDATE""",(uid,eid)).fetchall()
    if replay and (any(x["updated_at"]>now for x in content) or c.execute("""
      SELECT 1 WHERE EXISTS(SELECT 1 FROM sealed_wishes WHERE owner_user_id=%s AND experience_id=%s AND sealed_at>%s)
        OR EXISTS(SELECT 1 FROM wish_outcomes wo JOIN sealed_wishes w ON w.id=wo.sealed_wish_id WHERE w.owner_user_id=%s AND w.experience_id=%s AND wo.updated_at>%s)
        OR EXISTS(SELECT 1 FROM wish_openings wo JOIN sealed_wishes w ON w.id=wo.sealed_wish_id WHERE w.owner_user_id=%s AND w.experience_id=%s AND wo.updated_at>%s)
      """,(uid,eid,now)*3).fetchone()):
        raise HTTPException(409,"存在确认后产生的内容，维持隔离")
    if replay:
        # An older completion receipt cannot erase a newer memo, pending gift
        # or re-consent. Keep the restore isolated and the transaction intact.
        predicates = [
            ("seats s JOIN experiences ex ON ex.id=s.experience_id", "ex.buyer_user_id=%s AND s.experience_id=%s AND (s.buyer_private_memo_encrypted<>'' OR s.invitation_draft_encrypted<>'') AND s.updated_at>%s"),
            ("ai_turns a JOIN wish_drafts d ON d.id=a.draft_id", "d.owner_user_id=%s AND d.experience_id=%s AND a.created_at>%s"),
            ("seat_invites i JOIN sealed_notes n ON n.attached_invite_id=i.id", "i.sender_user_id=%s AND i.experience_id=%s AND n.status='PENDING_CLAIM' AND i.updated_at>%s"),
            ("sealed_notes n", "n.sender_user_id=%s AND n.experience_id=%s AND n.status='PENDING_CLAIM' AND n.updated_at>%s"),
            ("gifted_wishes g", "g.author_user_id=%s AND g.experience_id=%s AND g.recipient_user_id IS NULL AND g.updated_at>%s"),
            ("gift_claim_requests q JOIN gifted_wishes g ON g.id=q.gifted_wish_id", "g.author_user_id=%s AND g.experience_id=%s AND g.recipient_user_id IS NULL AND q.status='PENDING' AND q.updated_at>%s"),
            ("shared_sentences v", "v.author_user_id=%s AND v.experience_id=%s AND v.status IN ('ACTIVE','INVALIDATED') AND v.sentence_encrypted<>'' AND v.updated_at>%s"),
            ("shared_responses a", "a.responder_user_id=%s AND a.experience_id=%s AND a.status IN ('ACTIVE','INVALIDATED') AND a.body_encrypted<>'' AND a.updated_at>%s"),
            ("shared_responses a JOIN shared_sentences v ON v.id=a.shared_sentence_id", "v.author_user_id=%s AND v.experience_id=%s AND v.status IN ('ACTIVE','INVALIDATED') AND a.status='ACTIVE' AND a.updated_at>%s"),
        ]
        if c.execute("SELECT 1 WHERE "+" OR ".join("EXISTS(SELECT 1 FROM "+tbl+" WHERE "+where+")" for tbl,where in predicates),
                     (uid,eid,now)*len(predicates)).fetchone():
            raise HTTPException(409,"存在确认后写入的本笔内容，保持隔离")
    seats=[x["seat_id"] for x in content]
    c.execute("DELETE FROM ai_turns WHERE seat_id=ANY(%s)",(seats,))
    c.execute("""UPDATE wish_drafts SET status='EXPIRED_PURGED',unsent_encrypted='',reply_encrypted='',original_input_encrypted='',
      current_wish_encrypted='',ai_analysis_encrypted='',ai_candidate_encrypted='',slots_encrypted='',
      ai_cited_turn_ids='[]',revisit_question_turn_id=NULL,updated_at=%s WHERE seat_id=ANY(%s)""",(now,seats))
    wishes=c.execute("""UPDATE sealed_wishes SET deleted_by_owner=TRUE,deleted_at=coalesce(deleted_at,%s),original_input_encrypted='',
      qa_history_encrypted='',ai_analysis_encrypted='',revisit_question_encrypted='',revisit_old_answer_encrypted='',
      final_wish_encrypted='' WHERE owner_user_id=%s AND experience_id=%s RETURNING id""",(now,uid,eid)).fetchall()
    ids=[x["id"] for x in wishes]
    c.execute("UPDATE wish_openings SET revisit_new_answer_encrypted='',updated_at=%s WHERE sealed_wish_id=ANY(%s) AND owner_user_id=%s",(now,ids,uid))
    c.execute("DELETE FROM wish_outcomes WHERE sealed_wish_id=ANY(%s) AND owner_user_id=%s",(ids,uid))
    c.execute("""UPDATE seats s SET buyer_private_memo_encrypted='',invitation_draft_encrypted='',invitation_draft_revision=invitation_draft_revision+1,updated_at=%s FROM experiences e WHERE s.experience_id=%s AND s.experience_id=e.id AND e.buyer_user_id=%s""",(now,eid,uid))
    if exp["product_version"]==2:
        # Only unclaimed cards whose own unbound message is being erased.
        # The seat locks above serialize a concurrent claim. A claimed seat
        # or existing pair, another order, and independent drafts are untouched.
        revoked=c.execute("""UPDATE seat_invites i SET status='REVOKED',revoked_at=%s,updated_at=%s
          FROM sealed_notes n WHERE i.id=n.attached_invite_id AND n.experience_id=%s
            AND n.sender_user_id=%s AND n.status='PENDING_CLAIM' AND i.status='ACTIVE'
            AND i.sender_user_id=n.sender_user_id AND i.experience_id=n.experience_id
          RETURNING i.seat_id,i.seat_version""",(now,now,eid,uid)).fetchall()
        for inv in revoked:
            c.execute("""UPDATE seats SET mode='UNASSIGNED',status=%s,version=version+1,updated_at=%s
                WHERE id=%s AND version=%s AND status='INVITED'""",
                ('AVAILABLE' if now<exp['write_deadline_at'] else 'EXPIRED',now,inv['seat_id'],inv['seat_version']))
    c.execute("""UPDATE sealed_notes SET status='UNDELIVERED_VOID',void_reason='OWNER_DELETED',body_encrypted='',sender_display_name='',updated_at=%s WHERE experience_id=%s AND sender_user_id=%s AND status='PENDING_CLAIM'""",(now,eid,uid))
    gifts=c.execute("""UPDATE gifted_wishes SET body_encrypted='',author_display_name='',recipient_label='',active_card_token=NULL,active_card_expires_at=NULL,updated_at=%s WHERE experience_id=%s AND author_user_id=%s AND recipient_user_id IS NULL RETURNING id""",(now,eid,uid)).fetchall()
    if gifts:
        c.execute("""UPDATE gift_claim_requests SET status='INVALIDATED',card_token='',verify_code='',verify_code_encrypted='',updated_at=%s WHERE gifted_wish_id=ANY(%s) AND status='PENDING'""",(now,[g["id"] for g in gifts]))
    invalid=c.execute("""UPDATE shared_sentences SET status='INVALIDATED',invalidated_reason='OWNER_DELETED',sentence_encrypted='',updated_at=%s WHERE experience_id=%s AND author_user_id=%s AND status IN ('ACTIVE','INVALIDATED') RETURNING id""",(now,eid,uid)).fetchall()
    c.execute("""UPDATE shared_responses SET status='INVALIDATED',updated_at=%s WHERE shared_sentence_id=ANY(%s) AND status='ACTIVE'""",(now,[x['id'] for x in invalid]))
    c.execute("""UPDATE shared_responses SET status='INVALIDATED',body_encrypted='',updated_at=%s WHERE experience_id=%s AND responder_user_id=%s AND status IN ('ACTIVE','INVALIDATED')""",(now,eid,uid))
    # Bound notes and independent copies already received by others are not ours to erase.
    # Reminders may still be wanted for a received, still-readable letter.
    from .sms import _user_has_unlockable_content
    if not _user_has_unlockable_content(c,eid,uid):
        if replay and c.execute("""SELECT 1 WHERE EXISTS(SELECT 1 FROM sms_subscriptions WHERE
               user_id=%s AND experience_id=%s AND status='ACTIVE' AND consented_at>%s)
               OR EXISTS(SELECT 1 FROM wechat_unlock_reminders WHERE
               user_id=%s AND experience_id=%s AND status='ACTIVE' AND consent_at>%s)""",(uid,eid,now)*2).fetchone():
            raise HTTPException(409,"存在后续新授权，保持隔离")
        c.execute("""UPDATE sms_subscriptions SET status='CANCELLED',version=version+1,phone_encrypted='',phone_purged_at=%s,cancelled_at=%s,updated_at=%s WHERE experience_id=%s AND user_id=%s AND status='ACTIVE'""",(now,now,now,eid,uid))
        c.execute("""UPDATE wechat_unlock_reminders SET status='CANCELLED',cancelled_at=%s,updated_at=%s WHERE experience_id=%s AND user_id=%s AND status='ACTIVE'""",(now,now,eid,uid))
    summary={"own_drafts":len(seats),"own_seals":len(ids),"retained_delivered_content":True}
    c.execute("UPDATE deletion_requests SET status='COMPLETED',executed_at=%s,deleted_summary_json=%s::jsonb WHERE id=%s",(now,json.dumps(summary),r['id']))
    c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
       VALUES('ADMIN',%s,'SCOPED_DELETION_COMPLETED','DELETION_REQUEST',%s,'OWN_CONTENT_ONLY',%s)""",(actor,request_no,now))
    return {"request_no":request_no,"status":"COMPLETED",**summary}


def register_privacy_cases(app,pg,clock,current,admin):
    from fastapi import Depends
    from .request_text import DatabaseTextModel
    from pydantic import Field
    from typing import Literal

    class Disposition(DatabaseTextModel):
        status:Literal["REVIEWED","DISMISSED","RESOLVED"]
        decision_note:str=Field(min_length=1,max_length=300)
    class Approved(DatabaseTextModel):
        impact_reviewed:Literal[True]

    @app.get("/api/hope/experiences/{eid}/privacy-request")
    def progress(eid:int,user=Depends(current)):
        with pg.transaction() as c:
            require_participant_experience(c,eid,int(user['uid']))
            row=c.execute("SELECT request_no,status,created_at,executed_at FROM deletion_requests WHERE experience_id=%s AND user_id=%s ORDER BY id DESC LIMIT 1",(eid,int(user['uid']))).fetchone()
            return row or {"status":"NONE"}

    @app.get("/api/hope/admin/privacy-requests")
    def pending(operator=Depends(admin)):
        with pg.transaction() as c:
            return {"items":c.execute("""SELECT request_no,experience_id,created_at FROM deletion_requests WHERE status='PENDING' AND scope='EXPERIENCE_PRIVATE_CONTENT' ORDER BY created_at LIMIT 100""").fetchall()}

    @app.post("/api/hope/admin/privacy-requests/{ref}/complete")
    def complete(ref:str,req:Approved,operator=Depends(admin)):
        with pg.transaction() as c:
            r=c.execute("SELECT user_id,experience_id FROM deletion_requests WHERE request_no=%s AND scope='EXPERIENCE_PRIVATE_CONTENT'",(ref,)).fetchone()
            if not r: raise HTTPException(404,"未找到按笔申请")
            return scoped_delete(c,uid=r['user_id'],eid=r['experience_id'],request_no=ref,now=clock.now_utc(),actor=operator['sub'])

    @app.get("/api/hope/admin/content-reports")
    def list_reports(operator=Depends(admin)):
        with pg.transaction() as c:
            return {"items":c.execute("""SELECT id,target_type,target_id,reason,status,created_at FROM content_reports WHERE status IN ('OPEN','REVIEWED') ORDER BY created_at LIMIT 100""").fetchall()}

    @app.post("/api/hope/admin/content-reports/{rid}/disposition")
    def disposition(rid:int,req:Disposition,operator=Depends(admin)):
        note=req.decision_note.strip()
        if not note:raise HTTPException(422,"请填写处理结论")
        with pg.transaction() as c:
            r=c.execute("SELECT id,status,reviewer_note FROM content_reports WHERE id=%s FOR UPDATE",(rid,)).fetchone()
            if not r: raise HTTPException(404,"未找到举报")
            if (r['status'],r['reviewer_note'])==(req.status,note): return {"report_id":rid,"status":req.status}
            if r['status'] not in ('OPEN','REVIEWED'):raise HTTPException(409,"该举报已结案")
            c.execute("UPDATE content_reports SET status=%s,reviewer_note=%s,updated_at=%s WHERE id=%s",(req.status,note,clock.now_utc(),rid))
            c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
              VALUES('ADMIN',%s,'REPORT_DISPOSITION','REPORT',%s,%s,%s)""",(operator['sub'],str(rid),req.status,clock.now_utc()))
            return {"report_id":rid,"status":req.status}
