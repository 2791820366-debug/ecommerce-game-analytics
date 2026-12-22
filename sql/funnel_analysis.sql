USE exercises;

SET NAMES utf8mb4;
SET GLOBAL local_infile = 1;

-- ============================================================
-- 1. Import the current funnel CSV into a raw staging table
-- ============================================================
DROP TABLE IF EXISTS raw_funnel_events;
CREATE TABLE raw_funnel_events (
    user_id VARCHAR(32) NOT NULL,
    event_time_raw VARCHAR(32) NOT NULL,
    behavior_type VARCHAR(32) NOT NULL,
    channel VARCHAR(64) NOT NULL,
    payment_amount_raw VARCHAR(32) NULL,
    reward_type VARCHAR(32) NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

LOAD DATA LOCAL INFILE 'D:/Agent_Projects/ecommerce-game-analytics/data/funnel_events.csv'
INTO TABLE raw_funnel_events
CHARACTER SET utf8mb4
FIELDS TERMINATED BY ','
OPTIONALLY ENCLOSED BY '"'
LINES TERMINATED BY '\n'
IGNORE 1 LINES
(user_id, event_time_raw, behavior_type, channel, payment_amount_raw, reward_type);

-- Type conversion and contract checks:
--   payment_amount is populated only on pay_success;
--   reward_type is populated only on lottery_open.
DROP TABLE IF EXISTS funnel_events;
CREATE TABLE funnel_events (
    event_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    user_id VARCHAR(32) NOT NULL,
    event_time DATETIME NOT NULL,
    behavior_type VARCHAR(32) NOT NULL,
    channel VARCHAR(64) NOT NULL,
    payment_amount DECIMAL(12,2) NULL,
    reward_type VARCHAR(16) NULL,
    PRIMARY KEY (event_id),
    KEY idx_funnel_user_time (user_id, event_time),
    KEY idx_funnel_behavior_time (behavior_type, event_time),
    KEY idx_funnel_channel (channel)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT INTO funnel_events (
    user_id,
    event_time,
    behavior_type,
    channel,
    payment_amount,
    reward_type
)
SELECT
    user_id,
    STR_TO_DATE(event_time_raw, '%Y-%m-%d %H:%i:%s') AS event_time,
    behavior_type,
    channel,
    CAST(NULLIF(TRIM(payment_amount_raw), '') AS DECIMAL(12,2)) AS payment_amount,
    NULLIF(TRIM(TRAILING '\r' FROM TRIM(reward_type)), '') AS reward_type
FROM raw_funnel_events
WHERE STR_TO_DATE(event_time_raw, '%Y-%m-%d %H:%i:%s') IS NOT NULL
  AND (
      (
          behavior_type = 'pay_success'
          AND NULLIF(TRIM(payment_amount_raw), '') IS NOT NULL
          AND CAST(NULLIF(TRIM(payment_amount_raw), '') AS DECIMAL(12,2)) > 0
      )
      OR (
          behavior_type <> 'pay_success'
          AND NULLIF(TRIM(payment_amount_raw), '') IS NULL
      )
  )
  AND (
      (
          behavior_type = 'lottery_open'
          AND NULLIF(TRIM(TRAILING '\r' FROM TRIM(reward_type)), '') IN ('无门槛券', '满减券', '积分', '实物')
      )
      OR (
          behavior_type <> 'lottery_open'
          AND NULLIF(TRIM(TRAILING '\r' FROM TRIM(reward_type)), '') IS NULL
      )
  );

-- ============================================================
-- 2. User-day wide table
--    12 fields actually available from the current data.
--    The previously mentioned 14 fields also required
--    is_reward_get / is_reward_use, but the current event data
--    has no reward_use behavior, so those two are not fabricated.
--    This is a real-time daily table: each row contains only that
--    event_date's flags, click count, reward and GMV. It is not cumulative.
--    No conversion-window maturity filter is applied: every user with an
--    observed funnel event is included on that event's calendar date,
--    even if the user's 7-day observation window has not ended yet.
-- ============================================================
DROP TABLE IF EXISTS dws_user_daily_funnel;
CREATE TABLE dws_user_daily_funnel (
    user_id VARCHAR(32) NOT NULL,
    event_date DATE NOT NULL,
    event_hour TINYINT UNSIGNED NOT NULL,
    reward_type VARCHAR(16) NOT NULL,
    is_exposure TINYINT NOT NULL,
    is_enter TINYINT NOT NULL,
    is_egg_click TINYINT NOT NULL,
    is_lottery_open TINYINT NOT NULL,
    is_order_place TINYINT NOT NULL,
    is_pay_success TINYINT NOT NULL,
    egg_click_times INT UNSIGNED NOT NULL,
    daily_gmv DECIMAL(14,2) NOT NULL,
    PRIMARY KEY (user_id, event_date),
    KEY idx_daily_date (event_date),
    KEY idx_daily_reward (reward_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT INTO dws_user_daily_funnel (
    user_id,
    event_date,
    event_hour,
    reward_type,
    is_exposure,
    is_enter,
    is_egg_click,
    is_lottery_open,
    is_order_place,
    is_pay_success,
    egg_click_times,
    daily_gmv
)
SELECT
    user_id,
    DATE(event_time) AS event_date,
    MIN(HOUR(event_time)) AS event_hour,
    CASE MAX(
        CASE reward_type
            WHEN '积分' THEN 1
            WHEN '满减券' THEN 2
            WHEN '无门槛券' THEN 3
            WHEN '实物' THEN 4
            ELSE 0
        END
    )
        WHEN 4 THEN '实物'
        WHEN 3 THEN '无门槛券'
        WHEN 2 THEN '满减券'
        WHEN 1 THEN '积分'
        ELSE '无激励'
    END AS reward_type,
    MAX(CASE WHEN behavior_type = 'impression' THEN 1 ELSE 0 END) AS is_exposure,
    MAX(CASE WHEN behavior_type = 'activity_enter' THEN 1 ELSE 0 END) AS is_enter,
    MAX(CASE WHEN behavior_type = 'egg_click' THEN 1 ELSE 0 END) AS is_egg_click,
    MAX(CASE WHEN behavior_type = 'lottery_open' THEN 1 ELSE 0 END) AS is_lottery_open,
    MAX(CASE WHEN behavior_type = 'order_place' THEN 1 ELSE 0 END) AS is_order_place,
    MAX(CASE WHEN behavior_type = 'pay_success' THEN 1 ELSE 0 END) AS is_pay_success,
    SUM(CASE WHEN behavior_type = 'egg_click' THEN 1 ELSE 0 END) AS egg_click_times,
    ROUND(
        SUM(
            CASE
                WHEN behavior_type = 'pay_success' THEN COALESCE(payment_amount, 0)
                ELSE 0
            END
        ),
        2
    ) AS daily_gmv
FROM funnel_events
WHERE behavior_type IN (
    'impression',
    'activity_enter',
    'egg_click',
    'lottery_open',
    'order_place',
    'pay_success'
)
GROUP BY user_id, DATE(event_time);

-- ============================================================
-- 3. Daily cumulative egg-click bucket x reward-type conversion snapshot
--
-- base_date        : campaign observation date, Day 1..21
--                    (2026-11-01 through 2026-11-21)
-- reward_type      : highest-priority reward obtained through base_date;
--                    no reward through base_date = 无激励
-- egg_click_bucket : cumulative egg clicks through base_date,
--                    grouped into 1次 / 2次 / 3次以上
-- base_activity_uv : users in this combination through base_date
-- converted_uv     : those users with at least one pay_success anywhere in the
--                    full observation period (not truncated at base_date)
-- conversion_rate  : full-period converted_uv / base_activity_uv
--
-- Users with zero cumulative egg clicks or no obtained reward are excluded.
-- This matches the original conversion-analysis rule that only users who
-- reached lottery_open and received an actual incentive are in the matrix.
-- Only combinations that actually have users on a given date are emitted;
-- missing combinations are not padded with zero rows.
-- ============================================================
DROP TABLE IF EXISTS ads_egg_click_reward_conversion;
CREATE TABLE ads_egg_click_reward_conversion (
    base_date DATE NOT NULL,
    reward_type VARCHAR(16) NOT NULL,
    egg_click_bucket VARCHAR(16) NOT NULL,
    base_activity_uv INT UNSIGNED NOT NULL,
    converted_uv INT UNSIGNED NOT NULL,
    conversion_rate DECIMAL(10,4) NOT NULL,
    PRIMARY KEY (base_date, reward_type, egg_click_bucket)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT INTO ads_egg_click_reward_conversion (
    base_date,
    reward_type,
    egg_click_bucket,
    base_activity_uv,
    converted_uv,
    conversion_rate
)
WITH RECURSIVE campaign_days AS (
    SELECT DATE('2026-11-01') AS observation_date
    UNION ALL
    SELECT DATE_ADD(observation_date, INTERVAL 1 DAY)
    FROM campaign_days
    WHERE observation_date < DATE('2026-11-21')
),
user_cumulative AS (
    SELECT
        c.observation_date,
        d.user_id,
        MAX(
            CASE d.reward_type
                WHEN '积分' THEN 1
                WHEN '满减券' THEN 2
                WHEN '无门槛券' THEN 3
                WHEN '实物' THEN 4
                ELSE 0
            END
        ) AS reward_priority,
        SUM(d.egg_click_times) AS cumulative_egg_clicks
    FROM campaign_days AS c
    INNER JOIN dws_user_daily_funnel AS d
        ON d.event_date <= c.observation_date
    GROUP BY c.observation_date, d.user_id
    HAVING SUM(d.egg_click_times) >= 1
),
all_time_pay AS (
    SELECT
        user_id,
        MAX(is_pay_success) AS is_pay
    FROM dws_user_daily_funnel
    GROUP BY user_id
),
user_snapshot AS (
    SELECT
        u.observation_date,
        CASE reward_priority
            WHEN 4 THEN '实物'
            WHEN 3 THEN '无门槛券'
            WHEN 2 THEN '满减券'
            WHEN 1 THEN '积分'
            ELSE '无激励'
        END AS reward_type,
        CASE
            WHEN u.cumulative_egg_clicks = 1 THEN '1次'
            WHEN u.cumulative_egg_clicks = 2 THEN '2次'
            ELSE '3次以上'
        END AS egg_click_bucket,
        p.is_pay
    FROM user_cumulative AS u
    INNER JOIN all_time_pay AS p
        ON p.user_id = u.user_id
    WHERE u.reward_priority > 0
)
SELECT
    observation_date AS base_date,
    reward_type,
    egg_click_bucket,
    COUNT(*) AS base_activity_uv,
    SUM(is_pay) AS converted_uv,
    ROUND(SUM(is_pay) / COUNT(*), 4) AS conversion_rate
FROM user_snapshot
GROUP BY observation_date, reward_type, egg_click_bucket;

-- ============================================================
-- 4. 7-day revisit retention table
--
-- base_date        : date of the user's first activity_enter
-- reward_type      : highest reward obtained by the user; no reward = 无激励
-- base_activity_uv : number of base activity users in the cohort/reward cell
-- day7_revisit_uv  : users with platform_revisit exactly 7 calendar days later
--
-- The date spine runs through the observation cutoff date. For every date,
-- all five reward-type members are present. base_activity_uv always reflects
-- the real users whose first activity_enter falls on that date and reward
-- category. Only day7_revisit_uv is zero for the most recent seven calendar
-- days because their D7 observation window is not mature yet.
-- Current cutoff 2026-11-21 => base_activity_uv is real for Nov 15-21,
-- while day7_revisit_uv is zero for those seven dates.
-- ============================================================
SET @observation_date := (
    SELECT DATE(MAX(event_time))
    FROM funnel_events
);

DROP TABLE IF EXISTS ads_retention_7d;
CREATE TABLE ads_retention_7d (
    base_date DATE NOT NULL,
    reward_type VARCHAR(16) NOT NULL,
    base_activity_uv INT UNSIGNED NOT NULL,
    day7_revisit_uv INT UNSIGNED NOT NULL,
    PRIMARY KEY (base_date, reward_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT INTO ads_retention_7d (
    base_date,
    reward_type,
    base_activity_uv,
    day7_revisit_uv
)
WITH RECURSIVE date_spine AS (
    SELECT MIN(DATE(event_time)) AS base_date
    FROM funnel_events
    UNION ALL
    SELECT DATE_ADD(base_date, INTERVAL 1 DAY)
    FROM date_spine
    WHERE base_date < @observation_date
),
reward_types AS (
    SELECT '无激励' AS reward_type
    UNION ALL SELECT '积分'
    UNION ALL SELECT '满减券'
    UNION ALL SELECT '无门槛券'
    UNION ALL SELECT '实物'
),
retention_counts AS (
    SELECT
        b.base_date,
        p.reward_type,
        COUNT(DISTINCT b.user_id) AS base_activity_uv,
        COUNT(
            DISTINCT CASE
                WHEN DATEDIFF(r.revisit_date, b.base_date) = 7 THEN r.user_id
                ELSE NULL
            END
        ) AS day7_revisit_uv
    FROM (
        SELECT
            user_id,
            MIN(event_date) AS base_date
        FROM dws_user_daily_funnel
        WHERE is_enter = 1
        GROUP BY user_id
    ) AS b
    INNER JOIN (
        SELECT
            user_id,
            CASE MAX(
                CASE reward_type
                    WHEN '积分' THEN 1
                    WHEN '满减券' THEN 2
                    WHEN '无门槛券' THEN 3
                    WHEN '实物' THEN 4
                    ELSE 0
                END
            )
                WHEN 4 THEN '实物'
                WHEN 3 THEN '无门槛券'
                WHEN 2 THEN '满减券'
                WHEN 1 THEN '积分'
                ELSE '无激励'
            END AS reward_type
        FROM dws_user_daily_funnel
        GROUP BY user_id
    ) AS p
        ON p.user_id = b.user_id
    LEFT JOIN (
        SELECT DISTINCT
            user_id,
            DATE(event_time) AS revisit_date
        FROM funnel_events
        WHERE behavior_type = 'platform_revisit'
    ) AS r
        ON r.user_id = b.user_id
    GROUP BY b.base_date, p.reward_type
)
SELECT
    d.base_date,
    rt.reward_type,
    COALESCE(a.base_activity_uv, 0) AS base_activity_uv,
    CASE
        WHEN d.base_date <= DATE_SUB(@observation_date, INTERVAL 7 DAY)
            THEN COALESCE(a.day7_revisit_uv, 0)
        ELSE 0
    END AS day7_revisit_uv
FROM date_spine AS d
CROSS JOIN reward_types AS rt
LEFT JOIN retention_counts AS a
    ON a.base_date = d.base_date
   AND a.reward_type = rt.reward_type
ORDER BY d.base_date, rt.reward_type;

-- ============================================================
-- 5. Verification
-- ============================================================
SELECT COUNT(*) AS raw_rows FROM raw_funnel_events;
SELECT COUNT(*) AS clean_rows FROM funnel_events;

SELECT behavior_type, COUNT(*) AS rows_count
FROM funnel_events
GROUP BY behavior_type
ORDER BY FIELD(
    behavior_type,
    'impression',
    'activity_enter',
    'egg_click',
    'lottery_open',
    'order_place',
    'pay_success',
    'platform_revisit'
);

SELECT reward_type, COUNT(*) AS lottery_open_rows
FROM funnel_events
WHERE behavior_type = 'lottery_open'
GROUP BY reward_type
ORDER BY lottery_open_rows DESC;

SELECT *
FROM dws_user_daily_funnel
ORDER BY event_date, user_id
LIMIT 20;

SELECT *
FROM ads_egg_click_reward_conversion
ORDER BY
    base_date,
    reward_type,
    FIELD(egg_click_bucket, '1次', '2次', '3次以上');

SELECT *
FROM ads_retention_7d
ORDER BY base_date, reward_type;

SELECT
    MIN(base_date) AS min_base_date,
    MAX(base_date) AS max_base_date,
    COUNT(*) AS rows_count,
    SUM(base_activity_uv) AS total_base_activity_uv,
    SUM(day7_revisit_uv) AS total_day7_revisit_uv
FROM ads_retention_7d;

SELECT *
FROM ads_retention_7d
WHERE base_date >= DATE_SUB(@observation_date, INTERVAL 6 DAY)
ORDER BY base_date, reward_type;
