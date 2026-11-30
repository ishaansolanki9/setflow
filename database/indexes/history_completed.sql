CREATE INDEX idx_dj_set_completed_recent ON public.dj_set (performed_at DESC, set_id DESC)
WHERE status = 'COMPLETED';
