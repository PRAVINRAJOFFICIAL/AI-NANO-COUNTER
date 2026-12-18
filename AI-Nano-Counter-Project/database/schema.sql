-- AI Nano Counter normalized Supabase PostgreSQL schema
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS public.profiles (
    user_id text PRIMARY KEY,
    firebase_uid text UNIQUE,
    profile_id text UNIQUE,
    display_name text,
    email text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.image_uploads (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id text NOT NULL REFERENCES public.profiles(user_id) ON DELETE CASCADE,
    original_name text NOT NULL,
    storage_bucket text NOT NULL,
    storage_path text NOT NULL UNIQUE,
    processed_bucket text,
    processed_path text,
    mime_type text NOT NULL,
    size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
    detection_source text,
    detection_message text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.detection_results (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    image_upload_id uuid NOT NULL REFERENCES public.image_uploads(id) ON DELETE CASCADE,
    user_id text NOT NULL REFERENCES public.profiles(user_id) ON DELETE CASCADE,
    class_name text NOT NULL,
    class_id integer,
    confidence double precision,
    x1 double precision,
    y1 double precision,
    x2 double precision,
    y2 double precision,
    detected_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.image_detection_counts (
    image_upload_id uuid NOT NULL REFERENCES public.image_uploads(id) ON DELETE CASCADE,
    user_id text NOT NULL REFERENCES public.profiles(user_id) ON DELETE CASCADE,
    class_name text NOT NULL,
    object_count integer NOT NULL CHECK (object_count >= 0),
    detected_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (image_upload_id, class_name)
);

CREATE TABLE IF NOT EXISTS public.camera_sessions (
    session_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    public_report_id text UNIQUE,
    user_id text NOT NULL REFERENCES public.profiles(user_id) ON DELETE CASCADE,
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    status text NOT NULL CHECK (status IN ('running', 'completed', 'interrupted', 'error')),
    total_detection_events integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.camera_detection_records (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES public.camera_sessions(session_id) ON DELETE CASCADE,
    user_id text NOT NULL REFERENCES public.profiles(user_id) ON DELETE CASCADE,
    detected_at timestamptz NOT NULL,
    class_name text NOT NULL,
    confidence double precision,
    class_id integer,
    x1 double precision,
    y1 double precision,
    x2 double precision,
    y2 double precision,
    tracking_id text,
    unique_counted boolean NOT NULL DEFAULT false
);

CREATE TABLE IF NOT EXISTS public.camera_proof_files (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES public.camera_sessions(session_id) ON DELETE CASCADE,
    user_id text NOT NULL REFERENCES public.profiles(user_id) ON DELETE CASCADE,
    storage_bucket text NOT NULL,
    storage_path text NOT NULL UNIQUE,
    captured_at timestamptz NOT NULL,
    labels_json jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.reports (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id text NOT NULL REFERENCES public.profiles(user_id) ON DELETE CASCADE,
    image_upload_id uuid REFERENCES public.image_uploads(id) ON DELETE SET NULL,
    camera_session_id uuid REFERENCES public.camera_sessions(session_id) ON DELETE SET NULL,
    report_type text NOT NULL CHECK (report_type IN ('image', 'camera')),
    storage_bucket text NOT NULL,
    storage_path text NOT NULL UNIQUE,
    expires_at timestamptz NOT NULL DEFAULT (now() + interval '30 days'),
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.image_uploads
    ADD COLUMN IF NOT EXISTS processed_bucket text,
    ADD COLUMN IF NOT EXISTS processed_path text,
    ADD COLUMN IF NOT EXISTS detection_source text,
    ADD COLUMN IF NOT EXISTS detection_message text;

ALTER TABLE public.reports
    ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN IF NOT EXISTS expires_at timestamptz NOT NULL DEFAULT (now() + interval '30 days');

CREATE INDEX IF NOT EXISTS idx_image_uploads_user_created ON public.image_uploads(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_detection_results_user_upload ON public.detection_results(user_id, image_upload_id);
CREATE INDEX IF NOT EXISTS idx_camera_sessions_user_started ON public.camera_sessions(user_id, started_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_camera_sessions_user_active
    ON public.camera_sessions(user_id)
    WHERE status = 'running';
CREATE INDEX IF NOT EXISTS idx_camera_records_session_time ON public.camera_detection_records(session_id, detected_at);
CREATE INDEX IF NOT EXISTS idx_reports_expiry ON public.reports(expires_at);

CREATE TABLE IF NOT EXISTS public.camera_report_sequence (
    singleton integer PRIMARY KEY CHECK (singleton = 1),
    next_number bigint NOT NULL CHECK (next_number >= 1)
);

INSERT INTO public.camera_report_sequence(singleton, next_number)
SELECT 1, 1
WHERE NOT EXISTS (
    SELECT 1 FROM public.camera_report_sequence WHERE singleton = 1
)
ON CONFLICT (singleton) DO NOTHING;

CREATE OR REPLACE FUNCTION public.next_camera_report_id()
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    report_number bigint;
BEGIN
    UPDATE public.camera_report_sequence
    SET next_number = next_number + 1
    WHERE singleton = 1
    RETURNING next_number - 1 INTO report_number;
    IF report_number IS NULL THEN
        INSERT INTO public.camera_report_sequence(singleton, next_number)
        VALUES (1, 2)
        ON CONFLICT (singleton) DO UPDATE
            SET next_number = public.camera_report_sequence.next_number + 1
        RETURNING next_number - 1 INTO report_number;
    END IF;
    RETURN 'REPORT-' || lpad(report_number::text, 3, '0');
END;
$$;

REVOKE ALL ON FUNCTION public.next_camera_report_id() FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.assign_camera_report_id()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
BEGIN
    IF NEW.public_report_id IS NULL OR btrim(NEW.public_report_id) = '' THEN
        NEW.public_report_id := public.next_camera_report_id();
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS camera_sessions_assign_report_id ON public.camera_sessions;
CREATE TRIGGER camera_sessions_assign_report_id
BEFORE INSERT ON public.camera_sessions
FOR EACH ROW
EXECUTE FUNCTION public.assign_camera_report_id();

ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.image_uploads ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.detection_results ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.image_detection_counts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.camera_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.camera_detection_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.camera_proof_files ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.reports ENABLE ROW LEVEL SECURITY;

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

INSERT INTO storage.buckets (id, name, public)
VALUES
    ('nano-counter-images', 'nano-counter-images', false),
    ('nano-counter-camera', 'nano-counter-camera', false),
    ('nano-counter-reports', 'nano-counter-reports', false)
ON CONFLICT (id) DO UPDATE SET public = false;

DROP POLICY IF EXISTS "users read own image storage" ON storage.objects;
CREATE POLICY "users read own image storage"
ON storage.objects FOR SELECT TO authenticated
USING (bucket_id = 'nano-counter-images' AND (storage.foldername(name))[1] = auth.jwt()->>'sub');

DROP POLICY IF EXISTS "users upload own image storage" ON storage.objects;
CREATE POLICY "users upload own image storage"
ON storage.objects FOR INSERT TO authenticated
WITH CHECK (bucket_id = 'nano-counter-images' AND (storage.foldername(name))[1] = auth.jwt()->>'sub');

DROP POLICY IF EXISTS "users delete own image storage" ON storage.objects;
CREATE POLICY "users delete own image storage"
ON storage.objects FOR DELETE TO authenticated
USING (bucket_id = 'nano-counter-images' AND (storage.foldername(name))[1] = auth.jwt()->>'sub');

DROP POLICY IF EXISTS "users read own camera storage" ON storage.objects;
CREATE POLICY "users read own camera storage"
ON storage.objects FOR SELECT TO authenticated
USING (bucket_id = 'nano-counter-camera' AND (storage.foldername(name))[1] = auth.jwt()->>'sub');

DROP POLICY IF EXISTS "users delete own camera storage" ON storage.objects;
CREATE POLICY "users delete own camera storage"
ON storage.objects FOR DELETE TO authenticated
USING (bucket_id = 'nano-counter-camera' AND (storage.foldername(name))[1] = auth.jwt()->>'sub');

DROP POLICY IF EXISTS "users read own report storage" ON storage.objects;
CREATE POLICY "users read own report storage"
ON storage.objects FOR SELECT TO authenticated
USING (bucket_id = 'nano-counter-reports' AND (storage.foldername(name))[1] = auth.jwt()->>'sub');

DROP POLICY IF EXISTS "users delete own report storage" ON storage.objects;
CREATE POLICY "users delete own report storage"
ON storage.objects FOR DELETE TO authenticated
USING (bucket_id = 'nano-counter-reports' AND (storage.foldername(name))[1] = auth.jwt()->>'sub');

GRANT USAGE ON SCHEMA public TO authenticated, anon;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO authenticated;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO authenticated;

ALTER TABLE public.camera_report_sequence ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.camera_report_sequence FROM PUBLIC, anon, authenticated;

CREATE OR REPLACE FUNCTION public.enforce_image_upload_ownership()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
DECLARE
    owner text;
BEGIN
    SELECT i.user_id INTO owner
    FROM public.image_uploads i
    WHERE i.id = NEW.image_upload_id;
    IF owner IS NULL OR owner <> NEW.user_id THEN
        RAISE EXCEPTION 'image detection record owner mismatch';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS detection_results_ownership ON public.detection_results;
CREATE TRIGGER detection_results_ownership
BEFORE INSERT OR UPDATE ON public.detection_results
FOR EACH ROW EXECUTE FUNCTION public.enforce_image_upload_ownership();

DROP TRIGGER IF EXISTS image_detection_counts_ownership ON public.image_detection_counts;
CREATE TRIGGER image_detection_counts_ownership
BEFORE INSERT OR UPDATE ON public.image_detection_counts
FOR EACH ROW EXECUTE FUNCTION public.enforce_image_upload_ownership();

CREATE OR REPLACE FUNCTION public.enforce_camera_ownership()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
DECLARE
    owner text;
BEGIN
    SELECT s.user_id INTO owner
    FROM public.camera_sessions s
    WHERE s.session_id = NEW.session_id;
    IF owner IS NULL OR owner <> NEW.user_id THEN
        RAISE EXCEPTION 'camera record owner mismatch';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS camera_detection_records_ownership ON public.camera_detection_records;
CREATE TRIGGER camera_detection_records_ownership
BEFORE INSERT OR UPDATE ON public.camera_detection_records
FOR EACH ROW EXECUTE FUNCTION public.enforce_camera_ownership();

DROP TRIGGER IF EXISTS camera_proof_files_ownership ON public.camera_proof_files;
CREATE TRIGGER camera_proof_files_ownership
BEFORE INSERT OR UPDATE ON public.camera_proof_files
FOR EACH ROW EXECUTE FUNCTION public.enforce_camera_ownership();

CREATE OR REPLACE FUNCTION public.enforce_report_ownership()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
DECLARE
    image_owner text;
    camera_owner text;
BEGIN
    IF NEW.image_upload_id IS NOT NULL THEN
        SELECT i.user_id INTO image_owner
        FROM public.image_uploads i
        WHERE i.id = NEW.image_upload_id;
        IF image_owner IS NULL OR image_owner <> NEW.user_id THEN
            RAISE EXCEPTION 'report image owner mismatch';
        END IF;
    END IF;
    IF NEW.camera_session_id IS NOT NULL THEN
        SELECT s.user_id INTO camera_owner
        FROM public.camera_sessions s
        WHERE s.session_id = NEW.camera_session_id;
        IF camera_owner IS NULL OR camera_owner <> NEW.user_id THEN
            RAISE EXCEPTION 'report camera owner mismatch';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS reports_ownership ON public.reports;
CREATE TRIGGER reports_ownership
BEFORE INSERT OR UPDATE ON public.reports
FOR EACH ROW EXECUTE FUNCTION public.enforce_report_ownership();
