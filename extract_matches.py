import argparse
import json
import time
from pathlib import Path

import requests

PROJECT_DIR = Path(__file__).resolve().parent
RAW_DIR = PROJECT_DIR / "data" / "raw"
BASE_URL = "https://api.openligadb.de"
LEAGUES = ("bl1", "bl2")
SEASONS = range(2010, 2026)
REQUEST_DELAY_SECONDS = 1


def fetch_season(session, league, season):
    url = f"{BASE_URL}/getmatchdata/{league}/{season}"
    response = session.get(url, timeout=30)
    response.raise_for_status()
    data = response.json()

    if not isinstance(data, list):
        raise ValueError(f"Unexpected API response for {league} {season}")

    return data


def has_unfinished_matches(matches):
    return any(not match.get("matchIsFinished", False) for match in matches)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        choices=("full", "incremental"),
        default="incremental",
    )
    args = parser.parse_args()

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    downloaded = 0
    skipped = 0
    failures = 0

    for league in LEAGUES:
        for season in SEASONS:
            raw_file = RAW_DIR / f"{league}_{season}.json"
            should_download = args.mode == "full"

            if args.mode == "incremental":
                if not raw_file.exists():
                    should_download = True
                else:
                    try:
                        cached = json.loads(raw_file.read_text(encoding="utf-8"))
                        should_download = has_unfinished_matches(cached)
                    except (json.JSONDecodeError, OSError) as error:
                        print(f"Unreadable cache {raw_file.name}: {error}")
                        should_download = True

            if not should_download:
                skipped += 1
                print(f"Complete cached season, skipped: {raw_file.name}")
                continue

            try:
                matches = fetch_season(session, league, season)
                raw_file.write_text(
                    json.dumps(matches, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
                downloaded += 1
                print(f"Saved {len(matches)} matches to {raw_file.name}")
            except (requests.RequestException, ValueError, OSError) as error:
                failures += 1
                print(f"Failed {league} {season}: {error}")
            finally:
                time.sleep(REQUEST_DELAY_SECONDS)

    print(
        f"Extraction finished in {args.mode} mode: "
        f"{downloaded} downloaded, {skipped} skipped, {failures} failed."
    )

    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()