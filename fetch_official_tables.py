import json
import os
import time
from pathlib import Path

import requests
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()
engine = create_engine(os.environ["DATABASE_URL"])

RAW_DIR = Path("data/raw")
RAW_DIR.mkdir(parents=True, exist_ok=True)

for league in ("bl1", "bl2"):
    for season in range(2010, 2026):
        raw_file = RAW_DIR / f"{league}_table_{season}.json"

        if raw_file.exists():
            official_table = json.loads(
                raw_file.read_text(encoding="utf-8")
            )
        else:
            url = f"https://api.openligadb.de/getbltable/{league}/{season}"
            try:
                response = requests.get(url, timeout=30)
                response.raise_for_status()
                official_table = response.json()
            except requests.RequestException as error:
                print(f"Failed {league} {season}: {error}")
                time.sleep(1)
                continue

            raw_file.write_text(
                json.dumps(official_table, indent=2),
                encoding="utf-8",
            )
            time.sleep(1)

        if not official_table:
            print(f"No official table for {league} {season}; skipping.")
            continue

        # Some API responses contain placeholder rows with all-zero stats.
        all_zero_table = all(
            (row.get("matches") or 0) == 0
            and (row.get("points") or 0) == 0
            for row in official_table
        )

        if all_zero_table:
            with engine.begin() as connection:
                connection.execute(
                    text("""
                        DELETE FROM table_validation
                        WHERE league_shortcut = :league
                          AND season_start_year = :season
                    """),
                    {"league": league, "season": season},
                )

            print(
                f"Skipped {league} {season}: official table contains "
                "only zero values; removed old validation rows."
            )
            continue

        loaded_count = 0

        with engine.begin() as connection:
            for row in official_table:
                team_id = row.get("teamInfoId")
                official_points = row.get("points")

                if team_id is None or official_points is None:
                    print(
                        f"Skipping incomplete row for {league} {season}: "
                        f"{row}"
                    )
                    continue

                team_name = row.get("teamName") or "Unknown"

                connection.execute(
                    text("""
                        INSERT INTO dim_team (
                            team_id, team_name, short_name, icon_url
                        )
                        VALUES (
                            :team_id, :team_name, :short_name, :icon_url
                        )
                        ON CONFLICT (team_id) DO UPDATE SET
                            team_name = EXCLUDED.team_name,
                            short_name = EXCLUDED.short_name,
                            icon_url = EXCLUDED.icon_url
                    """),
                    {
                        "team_id": team_id,
                        "team_name": team_name,
                        "short_name": row.get("shortName"),
                        "icon_url": row.get("teamIconUrl"),
                    },
                )

                computed_points = connection.execute(
                    text("""
                        SELECT COALESCE(SUM(
                            CASE
                                WHEN team_goals > opponent_goals THEN 3
                                WHEN team_goals = opponent_goals THEN 1
                                ELSE 0
                            END
                        ), 0)
                        FROM (
                            SELECT home_goals_ft AS team_goals,
                                   away_goals_ft AS opponent_goals
                            FROM fact_match
                            WHERE league_shortcut = :league
                              AND season_start_year = :season
                              AND is_finished = TRUE
                              AND home_team_id = :team_id
                              AND home_goals_ft IS NOT NULL
                              AND away_goals_ft IS NOT NULL

                            UNION ALL

                            SELECT away_goals_ft AS team_goals,
                                   home_goals_ft AS opponent_goals
                            FROM fact_match
                            WHERE league_shortcut = :league
                              AND season_start_year = :season
                              AND is_finished = TRUE
                              AND away_team_id = :team_id
                              AND home_goals_ft IS NOT NULL
                              AND away_goals_ft IS NOT NULL
                        ) AS team_games
                    """),
                    {
                        "league": league,
                        "season": season,
                        "team_id": team_id,
                    },
                ).scalar_one()

                connection.execute(
                    text("""
                        INSERT INTO table_validation (
                            league_shortcut,
                            season_start_year,
                            team_id,
                            official_points,
                            computed_points,
                            points_diff
                        )
                        VALUES (
                            :league,
                            :season,
                            :team_id,
                            :official_points,
                            :computed_points,
                            :points_diff
                        )
                        ON CONFLICT (
                            league_shortcut,
                            season_start_year,
                            team_id
                        ) DO UPDATE SET
                            official_points = EXCLUDED.official_points,
                            computed_points = EXCLUDED.computed_points,
                            points_diff = EXCLUDED.points_diff
                    """),
                    {
                        "league": league,
                        "season": season,
                        "team_id": team_id,
                        "official_points": official_points,
                        "computed_points": computed_points,
                        "points_diff": computed_points - official_points,
                    },
                )

                loaded_count += 1

        print(f"Loaded {loaded_count} validation rows for {league} {season}.")

engine.dispose()
print("Finished loading official-table comparisons.")