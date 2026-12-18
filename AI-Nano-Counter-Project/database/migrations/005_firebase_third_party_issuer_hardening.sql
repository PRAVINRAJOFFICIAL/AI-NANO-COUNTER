-- Requires Supabase Firebase Third-Party Auth to be deployed with project ID:
-- ai-nano-counter-87b7c

CREATE OR REPLACE FUNCTION public.is_supabase_or_firebase_project_jwt()
RETURNS boolean
LANGUAGE sql
STABLE
AS $$
    SELECT (
        auth.jwt()->>'iss' = 'https://ovoexgsykixwsjjbveyy.supabase.co/auth/v1'
        OR (
            auth.jwt()->>'iss' = 'https://securetoken.google.com/ai-nano-counter-87b7c'
            AND auth.jwt()->>'aud' = 'ai-nano-counter-87b7c'
        )
    );
$$;

DO $$
DECLARE
    table_name text;
    policy_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'profiles',
        'image_uploads',
        'detection_results',
        'image_detection_counts',
        'camera_sessions',
        'camera_detection_records',
        'camera_proof_files',
        'reports'
    ] LOOP
        policy_name := 'Restrict access to AI Nano Counter JWT issuers';
        EXECUTE format(
            'DROP POLICY IF EXISTS %I ON public.%I',
            policy_name,
            table_name
        );
        EXECUTE format(
            'CREATE POLICY %I ON public.%I AS RESTRICTIVE '
            'FOR ALL TO authenticated '
            'USING ((SELECT public.is_supabase_or_firebase_project_jwt()) IS TRUE)'
            ' WITH CHECK ((SELECT public.is_supabase_or_firebase_project_jwt()) IS TRUE)',
            policy_name,
            table_name
        );
    END LOOP;
END;
$$;
