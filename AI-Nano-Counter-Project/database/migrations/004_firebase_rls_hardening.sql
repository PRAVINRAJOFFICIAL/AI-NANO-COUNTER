-- Apply after database/schema.sql.
-- Supabase must have Firebase configured as a Third-Party Auth provider
-- so auth.jwt()->>'sub' resolves to the Firebase UID.

ALTER TABLE public.image_uploads ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.detection_results ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.image_detection_counts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.camera_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.camera_detection_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.camera_proof_files ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "profiles own row" ON public.profiles;
CREATE POLICY "profiles own row" ON public.profiles
FOR ALL USING (auth.jwt()->>'sub' = user_id)
WITH CHECK (auth.jwt()->>'sub' = user_id);

DROP POLICY IF EXISTS "image uploads own rows" ON public.image_uploads;
CREATE POLICY "image uploads own rows" ON public.image_uploads
FOR ALL USING (auth.jwt()->>'sub' = user_id)
WITH CHECK (auth.jwt()->>'sub' = user_id);

DROP POLICY IF EXISTS "detection results own rows" ON public.detection_results;
CREATE POLICY "detection results own rows" ON public.detection_results
FOR ALL USING (auth.jwt()->>'sub' = user_id)
WITH CHECK (auth.jwt()->>'sub' = user_id);

DROP POLICY IF EXISTS "image counts own rows" ON public.image_detection_counts;
CREATE POLICY "image counts own rows" ON public.image_detection_counts
FOR ALL USING (auth.jwt()->>'sub' = user_id)
WITH CHECK (auth.jwt()->>'sub' = user_id);

DROP POLICY IF EXISTS "camera sessions own rows" ON public.camera_sessions;
CREATE POLICY "camera sessions own rows" ON public.camera_sessions
FOR ALL USING (auth.jwt()->>'sub' = user_id)
WITH CHECK (auth.jwt()->>'sub' = user_id);

DROP POLICY IF EXISTS "camera records own rows" ON public.camera_detection_records;
CREATE POLICY "camera records own rows" ON public.camera_detection_records
FOR ALL USING (auth.jwt()->>'sub' = user_id)
WITH CHECK (auth.jwt()->>'sub' = user_id);

DROP POLICY IF EXISTS "camera proof metadata own rows" ON public.camera_proof_files;
CREATE POLICY "camera proof metadata own rows" ON public.camera_proof_files
FOR ALL USING (auth.jwt()->>'sub' = user_id)
WITH CHECK (auth.jwt()->>'sub' = user_id);

DROP POLICY IF EXISTS "reports own rows" ON public.reports;
CREATE POLICY "reports own rows" ON public.reports
FOR ALL USING (auth.jwt()->>'sub' = user_id)
WITH CHECK (auth.jwt()->>'sub' = user_id);
