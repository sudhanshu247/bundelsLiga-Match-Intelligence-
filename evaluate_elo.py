import math
import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()
engine = create_engine(os.environ["DATABASE_URL"])

TEST_START_SEASON = 2019
TEST_END_SEASON = 2025
HOME_BONUS = 60.0

DRAW_BASE = 0.25
DRAW_SCALE = 200.0


def three_way_probabilities(home_rating, away_rating):
    adjusted_difference = home_rating + HOME_BONUS - away_rating

    p_home_or_away = 1.0 / (
        1.0 + 10 ** (-adjusted_difference / 400.0)
    )

    p_draw = DRAW_BASE * math.exp(
        -abs(adjusted_difference) / DRAW_SCALE
    )
    p_draw = min(max(p_draw, 0.05), 0.35)

    p_home = p_home_or_away * (1.0 - p_draw)
    p_away = (1.0 - p_home_or_away) * (1.0 - p_draw)

    total = p_home + p_draw + p_away
    return p_home / total, p_draw / total, p_away / total


with engine.connect() as connection:
    matches = connection.execute(
        text("""
            SELECT
                m.match_id,
                m.season_start_year,
                home.rating_before AS home_rating,
                away.rating_before AS away_rating,
                m.home_goals_ft,
                m.away_goals_ft
            FROM fact_match AS m
            JOIN elo_rating AS home
              ON home.match_id = m.match_id
             AND home.team_id = m.home_team_id
            JOIN elo_rating AS away
              ON away.match_id = m.match_id
             AND away.team_id = m.away_team_id
            WHERE m.season_start_year BETWEEN :start_season AND :end_season
              AND m.is_finished = TRUE
              AND m.home_goals_ft IS NOT NULL
              AND m.away_goals_ft IS NOT NULL
            ORDER BY m.kickoff_utc, m.match_id
        """),
        {
            "start_season": TEST_START_SEASON,
            "end_season": TEST_END_SEASON,
        },
    ).mappings().all()

if not matches:
    raise SystemExit("No test-season matches found.")

outcomes = ("home_win", "draw", "away_win")
bucket_labels = ("0.0-0.2", "0.2-0.4", "0.4-0.6", "0.6-0.8", "0.8-1.0")

calibration = {
    outcome: {label: [0, 0] for label in bucket_labels}
    for outcome in outcomes
}

brier_sum = 0.0
correct_predictions = 0

for match in matches:
    probabilities = three_way_probabilities(
        float(match["home_rating"]),
        float(match["away_rating"]),
    )

    if match["home_goals_ft"] > match["away_goals_ft"]:
        actual_values = (1, 0, 0)
        actual_outcome = "home_win"
    elif match["home_goals_ft"] == match["away_goals_ft"]:
        actual_values = (0, 1, 0)
        actual_outcome = "draw"
    else:
        actual_values = (0, 0, 1)
        actual_outcome = "away_win"

    brier_sum += sum(
        (probability - actual) ** 2
        for probability, actual in zip(probabilities, actual_values)
    )

    predicted_index = max(
        range(3),
        key=lambda index: probabilities[index],
    )
    if outcomes[predicted_index] == actual_outcome:
        correct_predictions += 1

    # Calibrate each outcome separately:
    # predicted probability bucket vs actual frequency of that outcome.
    for index, outcome in enumerate(outcomes):
        probability = probabilities[index]
        bucket_index = min(int(probability * 5), 4)
        label = bucket_labels[bucket_index]

        calibration[outcome][label][0] += 1
        calibration[outcome][label][1] += actual_values[index]

n = len(matches)

print(f"Test matches: {n}")
print(f"Three-class Brier score: {brier_sum / n:.4f}")
print(
    "Most-likely-outcome accuracy: "
    f"{100.0 * correct_predictions / n:.2f}%"
)

for outcome in outcomes:
    print(f"\nCalibration for {outcome}:")
    print("Probability bucket | Matches | Actual frequency")
    for label in bucket_labels:
        count, observed = calibration[outcome][label]
        frequency = 100.0 * observed / count if count else 0.0
        print(f"{label:>16} | {count:>7} | {frequency:>14.2f}%")

engine.dispose()