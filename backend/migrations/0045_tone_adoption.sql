-- Until this migration every completed tone turn was applied immediately.
ALTER TABLE wish_drafts ADD COLUMN tone_adopted BOOLEAN NOT NULL DEFAULT FALSE;
UPDATE wish_drafts d SET tone_adopted=TRUE WHERE d.status='EDITING' AND EXISTS
  (SELECT 1 FROM ai_turns t WHERE t.draft_id=d.id AND t.role='AI_TONE_REWRITE');
