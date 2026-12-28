import os
from itertools import product

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()
engine = create_engine(os.environ["DATABASE_URL"])

INITIAL_RATING = 1500.0
K_CANDIDATES = [12, 20, 28, 36]
HOME_BONUS_CANDIDATES = [0, 40, 60, 80, 100]
TRAINING_LAST_SEASON = 2018
MIN_RATING = 1000.0
MAX_RATING = 2200.0


def expected_score(rating_a, rating_b):
    return 1.0 / (1.0 + 10 ** ((rating_b - rating_a) / 400.0))


def actual_score(home_goals, away_goals):
    if home_goals > away_goals:
        return 1.0
    if home_goals < away_goals:
        return 0.0
    return 0.5


def goal_difference_multiplier(home_goals, away_goals):
    difference = abs(home_goals - away_goals)
    return 1.0 if difference < 2 else 1.0 + (difference - 1) * 0.25


def run_elo(matches, k_factor, home_bonus, save_rows=False):
    ratings = {}
    saved_rows = []
    squared_errors = []
    training_predictions = 0

    for match in matches:
        home_id = match["home_team_id"]
        away_id = match["away_team_id"]
        home_goals = match["home_goals_ft"]
        away_goals = match["away_goals_ft"]

        home_before = ratings.get(home_id, INITIAL_RATING)
        away_before = ratings.get(away_id, INITIAL_RATING)

        expected_home = expected_score(
            home_before + home_bonus,
            away_before,
        )
        actual_home = actual_score(home_goals, away_goals)

        # Fit parameters only on training seasons.
        if match["season_start_year"] <= TRAINING_LAST_SEASON:
            squared_errors.append((actual_home - expected_home) ** 2)
            training_predictions += 1

        multiplier = goal_difference_multiplier(home_goals, away_goals)
        effective_k = k_factor * multiplier

        home_after = home_before + effective_k * (
            actual_home - expected_home
        )
        away_after = away_before - effective_k * (
            actual_home - expected_home
        )

        if save_rows:
            saved_rows.append({
                "team_id": home_id,
                "match_id": match["match_id"],
                "rating_before": home_before,
                "rating_after": home_after,
                "k_factor": effective_k,
            })
            saved_rows.append({
                "team_id": away_id,
                "match_id": match["match_id"],
                "rating_before": away_before,
                "rating_after": away_after,
                "k_factor": effective_k,
            })

        ratings[home_id] = home_after
        ratings[away_id] = away_after

    mse = (
        sum(squared_errors) / len(squared_errors)
        if squared_errors
        else float("inf")
    )
    return mse, saved_rows, training_predictions


with engine.connect() as connection:
    matches = connection.execute(
        text("""
            SELECT
                match_id,
                season_start_year,
                kickoff_utc,
                home_team_id,
                away_team_id,
                home_goals_ft,
                away_goals_ft
            FROM fact_match
            WHERE is_finished = TRUE
              AND home_goals_ft IS NOT NULL
              AND away_goals_ft IS NOT NULL
              AND home_team_id IS NOT NULL
              AND away_team_id IS NOT NULL
            ORDER BY kickoff_utc, match_id
        """)
    ).mappings().all()

if not matches:
    raise SystemExit("No finished matches found in fact_match.")

best = None

for k_factor, home_bonus in product(
    K_CANDIDATES,
    HOME_BONUS_CANDIDATES,
):
    mse, _, n_predictions = run_elo(
        matches,
        k_factor,
        home_bonus,
        save_rows=False,
    )

    print(
        f"K={k_factor:>2}, home_bonus={home_bonus:>3}, "
        f"training_mse={mse:.6f}, matches={n_predictions}"
    )

    if best is None or mse < best["mse"]:
        best = {
            "k_factor": k_factor,
            "home_bonus": home_bonus,
            "mse": mse,
        }

print(
    f"\nSelected on training seasons through {TRAINING_LAST_SEASON}: "
    f"K={best['k_factor']}, home_bonus={best['home_bonus']}, "
    f"MSE={best['mse']:.6f}"
)

_, rating_rows, _ = run_elo(
    matches,
    best["k_factor"],
    best["home_bonus"],
    save_rows=True,
)

with engine.begin() as connection:
    connection.execute(text("DELETE FROM elo_rating"))

    if rating_rows:
        connection.execute(
            text("""
                INSERT INTO elo_rating (
                    team_id, match_id, rating_before, rating_after, k_factor
                )
                VALUES (
                    :team_id, :match_id, :rating_before,
                    :rating_after, :k_factor
                )
            """),
            rating_rows,
        )

engine.dispose()

print(
    f"Saved {len(rating_rows)} team-match ratings using "
    f"K={best['k_factor']} and home bonus={best['home_bonus']}."
)
print(
    "Note: this starter fit uses home-win squared error on training data. "
    "We still need to evaluate predictions on the held-out test seasons."
)