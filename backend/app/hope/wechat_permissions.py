"""Read-only PostgreSQL checks for the opted-in template transport, per actual service role."""
_CONTENT = {
    "sealed_wishes": "experience_id owner_user_id deleted_by_owner",
    "sealed_notes": "experience_id recipient_user_id status",
    "gifted_wishes": "experience_id recipient_user_id author_user_id body_encrypted",
    "shared_sentences": "experience_id target_user_id author_user_id status",
}

def ready(conn, role, *, once=False):
    columns = dict(_CONTENT)
    tables = {}
    if role == "api":
        columns.update(orders="id product_version", seats="experience_id holder_user_id",
                       experiences="id order_id buyer_user_id paid_at unlock_date write_deadline_at",
                       wechat_reminder_workers="profile verified_at")
        tables["wechat_unlock_reminders"] = ("SELECT", "INSERT", "UPDATE")
        if once: tables["wechat_once_requests"] = ("SELECT", "INSERT", "UPDATE")
    elif role == "worker":
        columns.update(users="id openid appid", experiences="id paid_at unlock_date")
        tables.update(wechat_unlock_reminders=("SELECT", "UPDATE"),
                      wechat_reminder_workers=("SELECT", "INSERT", "UPDATE"))
    elif role == "alerts":
        columns = {"wechat_unlock_reminders": "experience_id status profile unlock_date",
                   "wechat_reminder_workers": "profile verified_at"}
    else:
        raise ValueError("unknown reminder role")
    pairs = [(name,verb) for name,verbs in tables.items() for verb in verbs]
    refs = [(name,col) for name,fields in columns.items() for col in fields.split()]
    row = conn.execute("""SELECT NOT EXISTS (
        SELECT 1 FROM unnest(%s::text[],%s::text[]) t(rel,verb)
        WHERE has_table_privilege(current_user,to_regclass(rel),verb) IS NOT TRUE
        UNION ALL SELECT 1 FROM unnest(%s::text[],%s::text[]) c(rel,col)
        WHERE has_column_privilege(current_user,to_regclass(rel),col,'SELECT') IS NOT TRUE) AS ready""",
        ([x for x,_ in pairs],[y for _,y in pairs],[x for x,_ in refs],[y for _,y in refs])).fetchone()
    return row['ready'] if isinstance(row,dict) else row[0]
