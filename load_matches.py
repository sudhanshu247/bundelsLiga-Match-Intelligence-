import argparse
import hashlib
import json
import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

PROJECT_DIR = Path(__file__).resolve().parent
RAW_DIR = PROJECT_DIR / "data" / "raw"

load_dotenv(PROJECT_DIR / ".env")
engine = create_engine(os.environ["DATABASE_URL"])


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_file_state_table(connection):
    connection.execute(text("""
        CREATE TABLE IF NOT EXISTS etl_file_state (
            file_name TEXT PRIMARY KEY,
            sha256 CHAR(64) NOT NULL,
            loaded_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """))


def match_file_paths():
    return sorted(
        path for path in RAW_DIR.glob("*.json")
        if "_table_" not in path.name
        and path.stem.count("_") == 1
        and path.stem.split("_")[0] in {"bl1", "bl2"}
        and path.stem.split("_")[1].isdigit()
    )


def load_file(path, digest):
    matches = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(matches, list):
        raise ValueError(f"{path.name} did not contain a JSON list.")

    loaded_count = 0
    skipped_count = 0

    with engine.begin() as connection:
        for match in matches:
            match_id = match.get("matchID")
            if match_id is None:
                continue

            # Replace this match's goals as a set, so removed or edited
            # goal events in the raw file are reflected in the database.
            connection.execute(
                text("DELETE FROM fact_goal WHERE match_id = :match_id"),
                {"match_id": match_id},
            )

            for goal in match.get("goals") or []:
                goal_id = goal.get("goalID")
                home_after = goal.get("scoreTeam1")
                away_after = goal.get("scoreTeam2")

                if (
                    goal_id is None
                    or home_after is None
                    or away_after is None
                ):
                    skipped_count += 1
                    continue

                connection.execute(
                    text("""
                        INSERT INTO fact_goal (
                            goal_id, match_id, minute, scorer_id,
                            scorer_name, score_home_after, score_away_after,
                            is_penalty, is_own_goal, is_overtime
                        )
                        VALUES (
                            :goal_id, :match_id, :minute, :scorer_id,
                            :scorer_name, :score_home_after,
                            :score_away_after, :is_penalty,
                            :is_own_goal, :is_overtime
                        )
                        ON CONFLICT (goal_id) DO UPDATE SET
                            match_id = EXCLUDED.match_id,
                            minute = EXCLUDED.minute,
                            scorer_id = EXCLUDED.scorer_id,
                            scorer_name = EXCLUDED.scorer_name,
                            score_home_after = EXCLUDED.score_home_after,
                            score_away_after = EXCLUDED.score_away_after,
                            is_penalty = EXCLUDED.is_penalty,
                            is_own_goal = EXCLUDED.is_own_goal,
                            is_overtime = EXCLUDED.is_overtime
                    """),
                    {
                        "goal_id": goal_id,
                        "match_id": match_id,
                        "minute": goal.get("matchMinute"),
                        "scorer_id": goal.get("goalGetterID"),
                        "scorer_name": goal.get("goalGetterName"),
                        "score_home_after": home_after,
                        "score_away_after": away_after,
                        "is_penalty": bool(goal.get("isPenalty", False)),
                        "is_own_goal": bool(goal.get("isOwnGoal", False)),
                        "is_overtime": bool(goal.get("isOvertime", False)),
                    },
                )
                loaded_count += 1

        connection.execute(
            text("""
                INSERT INTO etl_file_state (file_name, sha256, loaded_at)
                VALUES (:file_name, :sha256, now())
                ON CONFLICT (file_name) DO UPDATE SET
                    sha256 = EXCLUDED.sha256,
                    loaded_at = now()
            """),
            {"file_name": path.name, "sha256": digest},
        )

    return loaded_count, skipped_count


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        choices=("full", "incremental"),
        default="incremental",
    )
    args = parser.parse_args()

    if not RAW_DIR.exists():
        raise SystemExit(f"Raw data folder not found: {RAW_DIR}")

    with engine.begin() as connection:
        ensure_file_state_table(connection)

    files = match_file_paths()
    processed_files = 0
    skipped_files = 0
    loaded_goals = 0
    skipped_goals = 0

    for path in files:
        digest = file_hash(path)

        if args.mode == "incremental":
            with engine.connect() as connection:
                previous_hash = connection.execute(
                    text("""
                        SELECT sha256
                        FROM etl_file_state
                        WHERE file_name = :file_name
                    """),
                    {"file_name": path.name},
                ).scalar()

            if previous_hash == digest:
                skipped_files += 1
                print(f"Unchanged, skipped: {path.name}")
                continue

        loaded_count, missing_count = load_file(path, digest)
        processed_files += 1
        loaded_goals += loaded_count
        skipped_goals += missing_count

        print(f"Processed {path.name}: loaded {loaded_count} goals.")

    print(
        f"Mode: {args.mode}. Processed {processed_files} files; "
        f"skipped {skipped_files} unchanged files."
    )
    print(
        f"Loaded {loaded_goals} goals; skipped "
        f"{skipped_goals} records with missing required fields."
    )


if __name__ == "__main__":
    try:
        main()
    finally:
        engine.dispose()