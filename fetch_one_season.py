import json
import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()
engine = create_engine(os.environ["DATABASE_URL"])

RAW_DIR = Path("data/raw")


def get_result_type(result):
    """Convert resultTypeID to an integer when possible."""
    try:
        return int(result.get("resultTypeID"))
    except (TypeError, ValueError):
        return None


def get_named_result(match, type_id, accepted_names):
    """Find a match result by its type ID or result name."""
    for result in match.get("matchResults") or []:
        result_name = (result.get("resultName") or "").lower()
        if (
            get_result_type(result) == type_id
            or result_name in accepted_names
        ):
            return result
    return None


with engine.begin() as connection:
    for raw_file in sorted(RAW_DIR.glob("*.json")):
        # Ignore official standings files.
        if "_table_" in raw_file.name:
            continue

        # Match files are named bl1_2010.json, bl2_2024.json, etc.
        try:
            league, season_text = raw_file.stem.split("_", maxsplit=1)
            season = int(season_text)
        except ValueError:
            print(f"Skipping unrecognized file name: {raw_file.name}")
            continue

        matches = json.loads(raw_file.read_text(encoding="utf-8"))

        for match in matches:
            match_id = match.get("matchID")
            if match_id is None:
                continue

            # Insert or update both teams.
            for team_key in ("team1", "team2"):
                team = match.get(team_key) or {}
                team_id = team.get("teamId")
                if team_id is None:
                    continue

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
                        "team_name": team.get("teamName") or "Unknown",
                        "short_name": team.get("shortName"),
                        "icon_url": team.get("teamIconUrl"),
                    },
                )

            # Insert or update the venue when the API provides one.
            location = match.get("location") or {}
            venue_id = location.get("locationID")

            if venue_id is not None:
                connection.execute(
                    text("""
                        INSERT INTO dim_venue (venue_id, city, stadium)
                        VALUES (:venue_id, :city, :stadium)
                        ON CONFLICT (venue_id) DO UPDATE SET
                            city = EXCLUDED.city,
                            stadium = EXCLUDED.stadium
                    """),
                    {
                        "venue_id": venue_id,
                        "city": location.get("locationCity"),
                        "stadium": location.get("locationStadium"),
                    },
                )

            # OpenLigaDB uses resultTypeID 1 for halftime and 2 for final.
            halftime = get_named_result(
                match,
                type_id=1,
                accepted_names={"halbzeit", "halbzeitergebnis"},
            )
            final = get_named_result(
                match,
                type_id=2,
                accepted_names={"endergebnis"},
            )

            # Use the last result as final only if no type-2 final was found.
            results = match.get("matchResults") or []
            if final is None and results:
                final = results[-1]

            group = match.get("group") or {}
            home = match.get("team1") or {}
            away = match.get("team2") or {}

            connection.execute(
                text("""
                    INSERT INTO fact_match (
                        match_id,
                        league_shortcut,
                        season_start_year,
                        matchday,
                        kickoff_utc,
                        home_team_id,
                        away_team_id,
                        home_goals_ht,
                        away_goals_ht,
                        home_goals_ft,
                        away_goals_ft,
                        is_finished,
                        attendance,
                        venue_id,
                        last_update_utc
                    )
                    VALUES (
                        :match_id,
                        :league,
                        :season,
                        :matchday,
                        :kickoff,
                        :home_id,
                        :away_id,
                        :home_ht,
                        :away_ht,
                        :home_ft,
                        :away_ft,
                        :finished,
                        :attendance,
                        :venue_id,
                        :last_update
                    )
                    ON CONFLICT (match_id) DO UPDATE SET
                        league_shortcut = EXCLUDED.league_shortcut,
                        season_start_year = EXCLUDED.season_start_year,
                        matchday = EXCLUDED.matchday,
                        kickoff_utc = EXCLUDED.kickoff_utc,
                        home_team_id = EXCLUDED.home_team_id,
                        away_team_id = EXCLUDED.away_team_id,
                        home_goals_ht = EXCLUDED.home_goals_ht,
                        away_goals_ht = EXCLUDED.away_goals_ht,
                        home_goals_ft = EXCLUDED.home_goals_ft,
                        away_goals_ft = EXCLUDED.away_goals_ft,
                        is_finished = EXCLUDED.is_finished,
                        attendance = EXCLUDED.attendance,
                        venue_id = EXCLUDED.venue_id,
                        last_update_utc = EXCLUDED.last_update_utc
                """),
                {
                    "match_id": match_id,
                    "league": league,
                    "season": season,
                    "matchday": group.get("groupOrderID"),
                    "kickoff": (
                        match.get("matchDateTimeUTC")
                        or match.get("matchDateTime")
                    ),
                    "home_id": home.get("teamId"),
                    "away_id": away.get("teamId"),
                    "home_ht": (
                        halftime.get("pointsTeam1") if halftime else None
                    ),
                    "away_ht": (
                        halftime.get("pointsTeam2") if halftime else None
                    ),
                    "home_ft": (
                        final.get("pointsTeam1") if final else None
                    ),
                    "away_ft": (
                        final.get("pointsTeam2") if final else None
                    ),
                    "finished": bool(match.get("matchIsFinished", False)),
                    "attendance": match.get("numberOfViewers"),
                    "venue_id": venue_id,
                    "last_update": match.get("lastUpdateDateTime"),
                },
            )

        print(f"Processed {len(matches)} matches from {raw_file.name}")

engine.dispose()
print("Loaded teams, venues, and matches into PostgreSQL.")