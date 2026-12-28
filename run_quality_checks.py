import os
from datetime import datetime, timezone

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()
engine = create_engine(os.environ["DATABASE_URL"])

CHECKS = [
    {
        "name": "match_id_is_unique",
        "table": "fact_match",
        "severity": "ERROR",
        "sql": """
            SELECT COUNT(*) FROM (
                SELECT match_id
                FROM fact_match
                GROUP BY match_id
                HAVING COUNT(*) > 1
            ) duplicates
        """,
    },
    {
        "name": "home_and_away_teams_differ",
        "table": "fact_match",
        "severity": "ERROR",
        "sql": """
            SELECT COUNT(*)
            FROM fact_match
            WHERE home_team_id = away_team_id
        """,
    },
    {
        "name": "no_negative_full_time_scores",
        "table": "fact_match",
        "severity": "ERROR",
        "sql": """
            SELECT COUNT(*)
            FROM fact_match
            WHERE home_goals_ft < 0 OR away_goals_ft < 0
        """,
    },
    {
        "name": "no_negative_half_time_scores",
        "table": "fact_match",
        "severity": "ERROR",
        "sql": """
            SELECT COUNT(*)
            FROM fact_match
            WHERE home_goals_ht < 0 OR away_goals_ht < 0
        """,
    },
    {
        "name": "match_teams_exist",
        "table": "fact_match",
        "severity": "ERROR",
        "sql": """
            SELECT COUNT(*)
            FROM fact_match m
            LEFT JOIN dim_team h ON h.team_id = m.home_team_id
            LEFT JOIN dim_team a ON a.team_id = m.away_team_id
            WHERE h.team_id IS NULL OR a.team_id IS NULL
        """,
    },
    {
        "name": "match_league_exists",
        "table": "fact_match",
        "severity": "ERROR",
        "sql": """
            SELECT COUNT(*)
            FROM fact_match m
            LEFT JOIN dim_league l
              ON l.league_shortcut = m.league_shortcut
            WHERE l.league_shortcut IS NULL
        """,
    },
    {
        "name": "goals_reference_existing_matches",
        "table": "fact_goal",
        "severity": "ERROR",
        "sql": """
            SELECT COUNT(*)
            FROM fact_goal g
            LEFT JOIN fact_match m ON m.match_id = g.match_id
            WHERE m.match_id IS NULL
        """,
    },
    {
        "name": "goal_scores_are_nonnegative",
        "table": "fact_goal",
        "severity": "ERROR",
        "sql": """
            SELECT COUNT(*)
            FROM fact_goal
            WHERE score_home_after < 0 OR score_away_after < 0
        """,
    },
    {
        "name": "finished_matches_have_final_scores",
        "table": "fact_match",
        "severity": "WARN",
        "sql": """
            SELECT COUNT(*)
            FROM fact_match
            WHERE is_finished = TRUE
              AND (home_goals_ft IS NULL OR away_goals_ft IS NULL)
        """,
    },
    {
        "name": "complete_seasons_have_306_matches",
        "table": "fact_match",
        "severity": "WARN",
        "sql": """
            SELECT COUNT(*)
            FROM (
                SELECT league_shortcut, season_start_year
                FROM fact_match
                GROUP BY league_shortcut, season_start_year
                HAVING COUNT(*) <> 306
            ) incomplete_seasons
        """,
    },
    {
        "name": "validation_points_match_when_no_difference",
        "table": "table_validation",
        "severity": "WARN",
        "sql": """
            SELECT COUNT(*)
            FROM table_validation
            WHERE points_diff <> computed_points - official_points
        """,
    },
    {
        "name": "elo_ratings_within_expected_range",
        "table": "elo_rating",
        "severity": "WARN",
        "sql": """
            SELECT COUNT(*)
            FROM elo_rating
            WHERE rating_before < 1000 OR rating_before > 2200
               OR rating_after < 1000 OR rating_after > 2200
        """,
    },
]


with engine.begin() as connection:
    connection.execute(text("""
        CREATE TABLE IF NOT EXISTS etl_run_log (
            run_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            pipeline_step VARCHAR(100) NOT NULL,
            started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            finished_at TIMESTAMPTZ,
            status VARCHAR(20) NOT NULL
                CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED')),
            rows_extracted INT,
            rows_loaded INT,
            watermark TEXT,
            error_message TEXT
        )
    """))

    connection.execute(text("""
        CREATE TABLE IF NOT EXISTS dq_results (
            check_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            run_id BIGINT REFERENCES etl_run_log(run_id),
            rule_name VARCHAR(150) NOT NULL,
            table_name VARCHAR(100) NOT NULL,
            severity VARCHAR(10) NOT NULL
                CHECK (severity IN ('ERROR', 'WARN')),
            passed BOOLEAN NOT NULL,
            failed_rows INT NOT NULL DEFAULT 0,
            checked_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """))

    run_id = connection.execute(
        text("""
            INSERT INTO etl_run_log (pipeline_step, status)
            VALUES ('data_quality_checks', 'RUNNING')
            RETURNING run_id
        """)
    ).scalar_one()

    error_failures = 0

    try:
        for check in CHECKS:
            failed_rows = connection.execute(
                text(check["sql"])
            ).scalar_one()

            passed = failed_rows == 0

            connection.execute(
                text("""
                    INSERT INTO dq_results (
                        run_id, rule_name, table_name, severity,
                        passed, failed_rows
                    )
                    VALUES (
                        :run_id, :rule_name, :table_name, :severity,
                        :passed, :failed_rows
                    )
                """),
                {
                    "run_id": run_id,
                    "rule_name": check["name"],
                    "table_name": check["table"],
                    "severity": check["severity"],
                    "passed": passed,
                    "failed_rows": failed_rows,
                },
            )

            print(
                f"{'PASS' if passed else 'FAIL'} "
                f"{check['name']}: {failed_rows} failing rows "
                f"({check['severity']})"
            )

            if not passed and check["severity"] == "ERROR":
                error_failures += 1

        status = "FAILED" if error_failures else "SUCCESS"
        connection.execute(
            text("""
                UPDATE etl_run_log
                SET finished_at = :finished_at,
                    status = :status,
                    rows_loaded = :checks_count,
                    error_message = :error_message
                WHERE run_id = :run_id
            """),
            {
                "finished_at": datetime.now(timezone.utc),
                "status": status,
                "checks_count": len(CHECKS),
                "error_message": (
                    f"{error_failures} ERROR check(s) failed"
                    if error_failures
                    else None
                ),
                "run_id": run_id,
            },
        )
    except Exception as error:
        connection.execute(
            text("""
                UPDATE etl_run_log
                SET finished_at = :finished_at,
                    status = 'FAILED',
                    error_message = :error_message
                WHERE run_id = :run_id
            """),
            {
                "finished_at": datetime.now(timezone.utc),
                "error_message": str(error),
                "run_id": run_id,
            },
        )
        raise

engine.dispose()
print(f"Recorded {len(CHECKS)} checks in dq_results for run {run_id}.")