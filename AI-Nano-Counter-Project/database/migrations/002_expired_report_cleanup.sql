CREATE OR REPLACE FUNCTION public.delete_expired_reports()
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    deleted_count integer;
BEGIN
    WITH expired AS (
        DELETE FROM public.reports
        WHERE expires_at <= now()
        RETURNING *
    )
    SELECT count(*) INTO deleted_count FROM expired;
    RETURN deleted_count;
END;
$$;

REVOKE ALL ON FUNCTION public.delete_expired_reports() FROM PUBLIC;
