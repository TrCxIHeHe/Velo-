"""Metric definitions (formula version 1.0). This file is the single source of
truth; the migration executes it, and Metabase reads the views.

Shared rules
* Times are stored as naive UTC; days and weeks are Asia/Kolkata.
* Pilot week 1 starts on ``start_date``; each week is 7 days.
* A ride belongs to the day and week in which it STARTED.
* A rate is NULL whenever it cannot be measured. It is never shown as 0.
"""

FORMULA_VERSION = "1.0"

FUNCTIONS = [
    # ── helpers ──────────────────────────────────────────────────────────
    """
CREATE FUNCTION analytics_local_date(ts timestamp) RETURNS date
LANGUAGE sql STABLE SET search_path = public, pg_temp AS $$
  SELECT ((ts AT TIME ZONE 'UTC') AT TIME ZONE 'Asia/Kolkata')::date
$$
""",
    """
CREATE FUNCTION analytics_today() RETURNS date
LANGUAGE sql STABLE SET search_path = public, pg_temp AS $$
  SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date
$$
""",
    # A week is mature when all 7 of its days are over and inside the pilot.
    """
CREATE FUNCTION analytics_week_mature(p_start date, p_end date, p_week int, p_as_of date)
RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
  SELECT p_as_of >= p_start + 7 * p_week
     AND (p_end IS NULL OR p_end >= p_start + 7 * p_week - 1)
$$
""",
    # Last pilot week that has begun (0 before the pilot starts).
    """
CREATE FUNCTION analytics_last_week(p_start date, p_end date, p_as_of date)
RETURNS int LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN LEAST(p_as_of, COALESCE(p_end, p_as_of)) < p_start THEN 0
              ELSE (LEAST(p_as_of, COALESCE(p_end, p_as_of)) - p_start) / 7 + 1 END
$$
""",
    # ── the one definition of an eligible ride ───────────────────────────
    """
CREATE FUNCTION analytics_eligible_rides(p_pilot uuid)
RETURNS TABLE (ride_id uuid, user_id uuid, started_at timestamp, local_date date, week_no int)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT r.id, r.user_id, r.started_at, analytics_local_date(r.started_at),
         (analytics_local_date(r.started_at) - p.start_date) / 7 + 1
  FROM analytics_pilots p
  JOIN rides r
    ON ((r.start_dock_id = p.dock_a_id AND r.end_dock_id = p.dock_b_id)
     OR (r.start_dock_id = p.dock_b_id AND r.end_dock_id = p.dock_a_id))
  JOIN analytics_riders a ON a.pilot_id = p.id AND a.user_id = r.user_id
  JOIN users u ON u.id = r.user_id
  JOIN docks s ON s.id = r.start_dock_id
  JOIN docks e ON e.id = r.end_dock_id
  LEFT JOIN vehicles v ON v.id = r.vehicle_id
  WHERE p.id = p_pilot
    AND r.status = 'COMPLETED'
    AND r.activation_source = 'HARDWARE'
    AND r.started_at IS NOT NULL
    AND r.ended_at >= r.started_at
    AND a.verification = 'VERIFIED' AND NOT a.is_test
    AND u.role = 'USER'
    AND NOT s.is_demo AND NOT e.is_demo AND NOT COALESCE(v.is_demo, false)
    AND analytics_local_date(r.started_at) >= p.start_date
    AND (p.end_date IS NULL OR analytics_local_date(r.started_at) <= p.end_date)
$$
""",
    # ── 1. week-over-week retention of the Week 1 cohort ────────────────
    """
CREATE FUNCTION analytics_retention(p_pilot uuid, p_as_of date)
RETURNS TABLE (week_no int, cohort_size bigint, retained bigint, retention_pct numeric, status text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH p AS (SELECT * FROM analytics_pilots WHERE id = p_pilot),
  rides AS (SELECT * FROM analytics_eligible_rides(p_pilot)),
  cohort AS (SELECT DISTINCT user_id FROM rides WHERE rides.week_no = 1),
  weeks AS (
    SELECT g AS wk, analytics_week_mature(p.start_date, p.end_date, g, p_as_of) AS mature
    FROM p, generate_series(1, GREATEST(4, analytics_last_week(p.start_date, p.end_date, p_as_of))) g
  )
  SELECT w.wk, (SELECT count(*) FROM cohort),
         (SELECT count(DISTINCT r.user_id) FROM rides r JOIN cohort c USING (user_id) WHERE r.week_no = w.wk),
         CASE WHEN w.mature AND (SELECT count(*) FROM cohort) > 0 THEN round(
           100.0 * (SELECT count(DISTINCT r.user_id) FROM rides r JOIN cohort c USING (user_id)
                    WHERE r.week_no = w.wk) / (SELECT count(*) FROM cohort), 2) END,
         CASE WHEN NOT w.mature THEN 'NOT_YET_MEASURABLE'
              WHEN (SELECT count(*) FROM cohort) = 0 THEN 'NO_COHORT' ELSE 'OK' END
  FROM weeks w ORDER BY w.wk
$$
""",
    # ── 2. weekly rider bridge and net churn ────────────────────────────
    """
CREATE FUNCTION analytics_churn(p_pilot uuid, p_as_of date)
RETURNS TABLE (week_no int, previous_active bigint, continuing bigint, new_riders bigint,
               reactivated bigint, lapsed bigint, current_active bigint, net_new_riders bigint,
               net_churn_pct numeric, gross_lapse_pct numeric, status text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH p AS (SELECT * FROM analytics_pilots WHERE id = p_pilot),
  active AS (SELECT DISTINCT e.user_id, e.week_no FROM analytics_eligible_rides(p_pilot) e),
  first_week AS (SELECT user_id, min(active.week_no) AS wk FROM active GROUP BY user_id),
  weeks AS (
    SELECT g AS wk, analytics_week_mature(p.start_date, p.end_date, g, p_as_of) AS mature
    FROM p, generate_series(1, analytics_last_week(p.start_date, p.end_date, p_as_of)) g
  ),
  counts AS (
    SELECT w.wk, w.mature,
      (SELECT count(*) FROM active a WHERE a.week_no = w.wk - 1) AS prev,
      (SELECT count(*) FROM active a JOIN active b ON b.user_id = a.user_id AND b.week_no = w.wk - 1
        WHERE a.week_no = w.wk) AS cont,
      (SELECT count(*) FROM first_week f WHERE f.wk = w.wk) AS fresh,
      (SELECT count(*) FROM active a WHERE a.week_no = w.wk) AS cur
    FROM weeks w
  )
  SELECT wk, prev, cont, fresh, cur - cont - fresh, prev - cont, cur, fresh - (prev - cont),
         CASE WHEN mature AND prev > 0 THEN round(100.0 * (prev - cont - fresh) / prev, 2) END,
         CASE WHEN mature AND prev > 0 THEN round(100.0 * (prev - cont) / prev, 2) END,
         CASE WHEN NOT mature THEN 'NOT_YET_MEASURABLE'
              WHEN prev = 0 THEN 'NO_PREVIOUS_RIDERS' ELSE 'OK' END
  FROM counts ORDER BY wk
$$
""",
    # ── 3. prompt attribution, one row per repeat ride ──────────────────
    """
CREATE FUNCTION analytics_repeat_rides(p_pilot uuid)
RETURNS TABLE (ride_id uuid, user_id uuid, week_no int, later_day boolean,
               bucket text, delivered_bucket text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH p AS (SELECT * FROM analytics_pilots WHERE id = p_pilot),
  ordered AS (
    SELECT e.*,
      row_number() OVER (PARTITION BY e.user_id ORDER BY e.started_at, e.ride_id) AS n,
      min(e.local_date) OVER (PARTITION BY e.user_id) AS first_date
    FROM analytics_eligible_rides(p_pilot) e
  ),
  flagged AS (
    SELECT o.ride_id, o.user_id, o.week_no, o.local_date > o.first_date AS later_day,
      EXISTS (SELECT 1 FROM analytics_prompts m, p
               WHERE m.pilot_id = p.id AND (m.user_id IS NULL OR m.user_id = o.user_id)
                 AND m.sent_at >= o.started_at - make_interval(hours => p.lookback_hours)
                 AND m.sent_at < o.started_at) AS prompted,
      EXISTS (SELECT 1 FROM analytics_prompts m, p
               WHERE m.pilot_id = p.id AND (m.user_id IS NULL OR m.user_id = o.user_id)
                 AND m.evidence IN ('DELIVERED', 'READ')
                 AND m.sent_at >= o.started_at - make_interval(hours => p.lookback_hours)
                 AND m.sent_at < o.started_at) AS delivered,
      -- every IST date touched by [start - lookback, start) must be attested
      NOT EXISTS (
        SELECT 1 FROM p, generate_series(
            analytics_local_date(o.started_at - make_interval(hours => p.lookback_hours))::timestamp,
            analytics_local_date(o.started_at - interval '1 microsecond')::timestamp,
            interval '1 day') d
         WHERE NOT EXISTS (SELECT 1 FROM analytics_attested_days t
                            WHERE t.pilot_id = p.id AND t.local_date = d::date)) AS covered
    FROM ordered o WHERE o.n > 1
  )
  SELECT ride_id, user_id, week_no, later_day,
         CASE WHEN prompted THEN 'PROMPTED' WHEN covered THEN 'UNPROMPTED' ELSE 'UNKNOWN' END,
         CASE WHEN delivered THEN 'PROMPTED' WHEN covered THEN 'UNPROMPTED' ELSE 'UNKNOWN' END
  FROM flagged
$$
""",
    # week_no NULL is the whole-pilot row. LATER_DAY is the headline rule.
    """
CREATE FUNCTION analytics_unprompted(p_pilot uuid, p_as_of date)
RETURNS TABLE (repeat_rule text, week_no int, repeat_rides bigint, prompted bigint,
               unprompted bigint, unknown bigint, unprompted_ride_pct numeric,
               delivered_only_unprompted_pct numeric, repeat_riders bigint,
               unprompted_riders bigint, unprompted_rider_pct numeric, status text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  -- Only rides from finished days: today cannot be attested yet, so counting
  -- it would leave the share blank throughout a running pilot.
  WITH x AS (
    SELECT rr.* FROM analytics_repeat_rides(p_pilot) rr
    JOIN analytics_eligible_rides(p_pilot) e USING (ride_id)
    WHERE e.local_date < p_as_of
  ),
  scoped AS (
    SELECT 'LATER_DAY'::text AS rule, x.* FROM x WHERE x.later_day
    UNION ALL SELECT 'ALL_REPEATS'::text, x.* FROM x
  ),
  agg AS (
    SELECT rule, scoped.week_no AS wk,
      count(*) AS total,
      count(*) FILTER (WHERE bucket = 'PROMPTED') AS pr,
      count(*) FILTER (WHERE bucket = 'UNPROMPTED') AS un,
      count(*) FILTER (WHERE bucket = 'UNKNOWN') AS unk,
      count(*) FILTER (WHERE delivered_bucket = 'UNPROMPTED') AS d_un,
      count(*) FILTER (WHERE delivered_bucket = 'UNKNOWN') AS d_unk,
      count(DISTINCT user_id) AS riders,
      count(DISTINCT user_id) FILTER (WHERE bucket = 'UNPROMPTED') AS un_riders
    FROM scoped GROUP BY GROUPING SETS ((rule, scoped.week_no), (rule))
  )
  -- A share is published only with no UNKNOWN rides: prompted rides are always
  -- known, so dropping unknowns would bias the share downwards.
  SELECT rule, wk, total, pr, un, unk,
         CASE WHEN unk = 0 THEN round(100.0 * un / total, 2) END,
         CASE WHEN d_unk = 0 THEN round(100.0 * d_un / total, 2) END,
         riders, un_riders,
         CASE WHEN unk = 0 THEN round(100.0 * un_riders / riders, 2) END,
         CASE WHEN unk = 0 THEN 'OK' ELSE 'INCOMPLETE_PROMPT_LOG' END
  FROM agg ORDER BY rule, wk NULLS LAST
$$
""",
    # ── 4. organic referral among new verified BMSCE signups ────────────
    # week_no NULL is the whole-pilot row; 0 is signup before pilot start.
    """
CREATE FUNCTION analytics_referral(p_pilot uuid)
RETURNS TABLE (week_no int, verified_signups bigint, via_referral_code bigint,
               via_dock_observed bigint, via_paid_ad bigint, via_other bigint,
               organic_peer_pct numeric, code_referral_pct numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH s AS (
    SELECT CASE WHEN a.source = 'PEER_REFERRAL'
                 AND (ref.verification = 'REJECTED' OR ref.is_test) THEN 'OTHER'
                ELSE a.source END AS source,
      CASE WHEN analytics_local_date(u.created_at) < p.start_date THEN 0
           ELSE (analytics_local_date(u.created_at) - p.start_date) / 7 + 1 END AS wk
    FROM analytics_pilots p
    JOIN analytics_riders a ON a.pilot_id = p.id
    JOIN users u ON u.id = a.user_id
    LEFT JOIN analytics_riders ref ON ref.pilot_id = p.id AND ref.user_id = a.referred_by
    WHERE p.id = p_pilot AND a.campus = 'BMSCE' AND a.verification = 'VERIFIED'
      AND NOT a.is_test AND u.role = 'USER'
      AND analytics_local_date(u.created_at) >= p.signup_open_date
      AND (p.end_date IS NULL OR analytics_local_date(u.created_at) <= p.end_date)
  )
  SELECT s.wk, count(*),
    count(*) FILTER (WHERE source = 'PEER_REFERRAL'),
    count(*) FILTER (WHERE source = 'DOCK_OBSERVED'),
    count(*) FILTER (WHERE source = 'PAID_AD'),
    count(*) FILTER (WHERE source NOT IN ('PEER_REFERRAL', 'DOCK_OBSERVED', 'PAID_AD')),
    round(100.0 * count(*) FILTER (WHERE source IN ('PEER_REFERRAL', 'DOCK_OBSERVED'))
          / NULLIF(count(*), 0), 2),
    round(100.0 * count(*) FILTER (WHERE source = 'PEER_REFERRAL') / NULLIF(count(*), 0), 2)
  FROM s GROUP BY GROUPING SETS ((s.wk), ()) ORDER BY s.wk NULLS LAST
$$
""",
    # ── data quality: read this before reading any metric ───────────────
    """
CREATE FUNCTION analytics_quality(p_pilot uuid, p_as_of date)
RETURNS TABLE (check_name text, value bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH p AS (SELECT * FROM analytics_pilots WHERE id = p_pilot),
  route AS (
    SELECT r.* FROM rides r, p
    WHERE ((r.start_dock_id = p.dock_a_id AND r.end_dock_id = p.dock_b_id)
        OR (r.start_dock_id = p.dock_b_id AND r.end_dock_id = p.dock_a_id))
      AND r.status = 'COMPLETED' AND analytics_local_date(r.started_at) >= p.start_date
      AND (p.end_date IS NULL OR analytics_local_date(r.started_at) <= p.end_date)
  )
  SELECT 'eligible_rides'::text, count(*) FROM analytics_eligible_rides(p_pilot)
  UNION ALL SELECT 'route_rides_not_hardware', count(*) FROM route
    WHERE activation_source IS DISTINCT FROM 'HARDWARE'
  UNION ALL SELECT 'riders_on_route_not_enrolled', count(DISTINCT route.user_id) FROM route
    WHERE NOT EXISTS (SELECT 1 FROM analytics_riders a
                       WHERE a.pilot_id = p_pilot AND a.user_id = route.user_id)
  UNION ALL SELECT 'riders_awaiting_verification', count(*) FROM analytics_riders a
    WHERE a.pilot_id = p_pilot AND a.verification = 'PENDING'
  UNION ALL SELECT 'signups_not_enrolled', count(*) FROM users u, p
    WHERE u.role = 'USER' AND analytics_local_date(u.created_at) >= p.signup_open_date
      AND (p.end_date IS NULL OR analytics_local_date(u.created_at) <= p.end_date)
      AND NOT EXISTS (SELECT 1 FROM analytics_riders a WHERE a.pilot_id = p.id AND a.user_id = u.id)
  UNION ALL SELECT 'source_captured_after_first_ride', count(*) FROM analytics_riders a
    WHERE a.pilot_id = p_pilot AND a.captured_at >
      (SELECT min(e.started_at) FROM analytics_eligible_rides(p_pilot) e WHERE e.user_id = a.user_id)
  UNION ALL SELECT 'route_rides_still_active', count(*) FROM rides r, p
    WHERE r.status = 'ACTIVE' AND r.start_dock_id IN (p.dock_a_id, p.dock_b_id)
  UNION ALL SELECT 'past_days_without_prompt_attestation', count(*) FROM p,
    generate_series(p.start_date::timestamp,
                    LEAST(p_as_of - 1, COALESCE(p.end_date, p_as_of - 1))::timestamp,
                    interval '1 day') d
    WHERE NOT EXISTS (SELECT 1 FROM analytics_attested_days t
                       WHERE t.pilot_id = p.id AND t.local_date = d::date)
$$
""",
]

_VIEW = """
CREATE VIEW v_analytics_{name} AS
SELECT p.id AS pilot_id, p.name AS pilot_name, p.is_active,
       '""" + FORMULA_VERSION + """'::text AS formula_version, f.*
FROM analytics_pilots p CROSS JOIN LATERAL {call} f
"""

VIEWS = {
    "retention": "analytics_retention(p.id, analytics_today())",
    "churn": "analytics_churn(p.id, analytics_today())",
    "unprompted": "analytics_unprompted(p.id, analytics_today())",
    "referral": "analytics_referral(p.id)",
    "quality": "analytics_quality(p.id, analytics_today())",
}

SIGNATURES = [
    "analytics_local_date(timestamp)", "analytics_today()",
    "analytics_week_mature(date, date, int, date)", "analytics_last_week(date, date, date)",
    "analytics_eligible_rides(uuid)", "analytics_retention(uuid, date)",
    "analytics_churn(uuid, date)", "analytics_repeat_rides(uuid)", "analytics_unprompted(uuid, date)",
    "analytics_referral(uuid)", "analytics_quality(uuid, date)",
]


def upgrade_statements() -> list[str]:
    revoke = [f"REVOKE ALL ON FUNCTION {s} FROM PUBLIC" for s in SIGNATURES]
    views = [_VIEW.format(name=n, call=c) for n, c in VIEWS.items()]
    return FUNCTIONS + revoke + views


def downgrade_statements() -> list[str]:
    return [f"DROP VIEW v_analytics_{n}" for n in VIEWS] + [
        f"DROP FUNCTION {s}" for s in reversed(SIGNATURES)
    ]
