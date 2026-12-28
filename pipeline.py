import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

PROJECT_DIR = Path(__file__).resolve().parent

load_dotenv(PROJECT_DIR / ".env")
database_url = os.getenv("DATABASE_URL")
if not database_url:
    raise RuntimeError("DATABASE_URL is missing from the project .env file.")

engine = create_engine(database_url)

STEPS = [
    ("extract_matches", "extract_matches.py"),
    ("load_matches", "load_matches.py"),
    ("load_official_tables", "fetch_official_tables.py"),
    ("load_goals", "load_goals.py"),
    ("build_elo", "build_elo.py"),
    ("data_quality_checks", "run_quality_checks.py"),
]


def ensure_log_table():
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


def start_log(step_name, mode):
    with engine.begin() as connection:
        return connection.execute(
            text("""
                INSERT INTO etl_run_log (
                    pipeline_step, status, watermark
                )
                VALUES (:step_name, 'RUNNING', :mode)
                RETURNING run_id
            """),
            {"step_name": step_name, "mode": mode},
        ).scalar_one()


def finish_log(run_id, status, error_message=None):
    with engine.begin() as connection:
        connection.execute(
            text("""
                UPDATE etl_run_log
                SET finished_at = :finished_at,
                    status = :status,
                    error_message = :error_message
                WHERE run_id = :run_id
            """),
            {
                "run_id": run_id,
                "finished_at": datetime.now(timezone.utc),
                "status": status,
                "error_message": error_message,
            },
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        choices=("full", "incremental"),
        default="incremental",
        help="Choose full or incremental processing.",
    )
    args = parser.parse_args()

    ensure_log_table()

    for step_name, script_name in STEPS:
        script_path = PROJECT_DIR / script_name
        if not script_path.exists():
            raise FileNotFoundError(f"Missing script: {script_path}")

        run_id = start_log(step_name, args.mode)
        command = [sys.executable, str(script_path)]

        if step_name in {
            "extract_matches",
            "load_matches",
            "load_goals",
        }:
            command.extend(["--mode", args.mode])

        print(f"\n=== {step_name} ({args.mode}) ===")

        try:
            subprocess.run(
                command,
                cwd=PROJECT_DIR,
                check=True,
            )
        except subprocess.CalledProcessError as error:
            finish_log(run_id, "FAILED", str(error))
            print(f"Pipeline stopped: {step_name} failed.")
            raise
        else:
            finish_log(run_id, "SUCCESS")

    if args.mode == "full":
        print(
            "\nFull pipeline completed. Match data was fetched and "
            "all match and goal files were processed."
        )
    else:
        print(
            "\nIncremental pipeline completed. Extraction and loaders "
            "skipped cached or unchanged match files where applicable. "
            "Official-table checks, Elo ratings, and quality checks ran."
        )


if __name__ == "__main__":
    try:
        main()
    finally:
        engine.dispose()