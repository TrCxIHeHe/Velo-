-- Read-only database login for Metabase: the five metric views, nothing else.
-- Run once as the database owner, after `alembic upgrade head`:
--   psql -v pw="choose-a-long-password" -U velo -d velo -f metabase_readonly.sql
CREATE ROLE metabase_reader LOGIN PASSWORD :'pw';
GRANT USAGE ON SCHEMA public TO metabase_reader;
GRANT SELECT ON v_analytics_quality, v_analytics_retention, v_analytics_churn,
                v_analytics_unprompted, v_analytics_referral TO metabase_reader;
-- Views call these functions as the querying role, so EXECUTE is needed too.
GRANT EXECUTE ON FUNCTION
    analytics_today(),
    analytics_retention(uuid, date),
    analytics_churn(uuid, date),
    analytics_unprompted(uuid, date),
    analytics_referral(uuid),
    analytics_quality(uuid, date)
TO metabase_reader;
