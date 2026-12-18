-- Apply after database/schema.sql.
-- The report counter is internal state, not an authenticated user table.

ALTER TABLE public.camera_report_sequence ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.camera_report_sequence FROM PUBLIC, anon, authenticated;
