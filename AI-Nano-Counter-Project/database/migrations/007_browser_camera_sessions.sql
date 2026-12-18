-- Apply after database/schema.sql.
-- Existing session records are retained; each user may have at most one running session.
CREATE UNIQUE INDEX IF NOT EXISTS idx_camera_sessions_user_active
    ON public.camera_sessions(user_id)
    WHERE status = 'running';
