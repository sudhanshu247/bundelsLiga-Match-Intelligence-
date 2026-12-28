import os

import numpy as np
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()
engine = create_engine(os.environ["DATABASE_URL"])

LEAGUE = "bl1"
SEASON = 2024
AS_OF_MATCHDAY = 24
N_SIMS = 10_000

BASE_GOALS_PER_TEAM = 1.35
ELO_SCALE = 400.0
HOME_ADVANTAGE = 60.0
RANDOM_SEED = 42


def expected_goals(home_rating, away_rating):
    """Estimate expected home and away goals from Elo ratings."""
    rating_difference = home_rating + HOME_ADVANTAGE - away_rating

    home_mean = BASE_GOALS_PER_TEAM * 10 ** (
        rating_difference / (2 * ELO_SCALE)
    )
    away_mean = BASE_GOALS_PER_TEAM * 10 ** (
        -rating_difference / (2 * ELO_SCALE)
    )

    return min(home_mean, 4.5), min(away_mean, 4.5)


with engine.connect() as connection:
    all_matches = connection.execute(
        text("""
            SELECT
                match_id,
                matchday,
                kickoff_utc,
                home_team_id,
                away_team_id,
                home_goals_ft,
                away_goals_ft,
                is_finished
            FROM fact_match
            WHERE league_shortcut = :league
              AND season_start_year = :season
            ORDER BY kickoff_utc, match_id
        """),
        {"league": LEAGUE, "season": SEASON},
    ).mappings().all()

if not all_matches:
    raise SystemExit(f"No matches found for {LEAGUE} season {SEASON}.")

teams = sorted({
    team_id
    for match in all_matches
    for team_id in (match["home_team_id"], match["away_team_id"])
    if team_id is not None
})

if len(teams) != 18:
    raise SystemExit(
        f"Expected 18 teams, found {len(teams)}. "
        "Check the selected league and season."
    )

with engine.connect() as connection:
    name_rows = connection.execute(
        text("""
            SELECT team_id, team_name
            FROM dim_team
            WHERE team_id = ANY(:team_ids)
        """),
        {"team_ids": teams},
    ).mappings().all()

team_names = {row["team_id"]: row["team_name"] for row in name_rows}

played_matches = [
    match for match in all_matches
    if match["is_finished"]
    and match["matchday"] is not None
    and match["matchday"] <= AS_OF_MATCHDAY
    and match["home_goals_ft"] is not None
    and match["away_goals_ft"] is not None
]

remaining_matches = [
    match for match in all_matches
    if match["matchday"] is not None
    and match["matchday"] > AS_OF_MATCHDAY
]

if not remaining_matches:
    raise SystemExit(
        "No remaining fixtures found after this matchday. "
        "Choose an earlier AS_OF_MATCHDAY."
    )

points_now = {team_id: 0 for team_id in teams}

for match in played_matches:
    home_id = match["home_team_id"]
    away_id = match["away_team_id"]
    home_goals = match["home_goals_ft"]
    away_goals = match["away_goals_ft"]

    if home_goals > away_goals:
        points_now[home_id] += 3
    elif home_goals < away_goals:
        points_now[away_id] += 3
    else:
        points_now[home_id] += 1
        points_now[away_id] += 1

# Get each team's latest rating from a match played on or before
# the selected matchday.
with engine.connect() as connection:
    elo_rows = connection.execute(
        text("""
            SELECT DISTINCT ON (er.team_id)
                er.team_id,
                er.rating_after
            FROM elo_rating AS er
            JOIN fact_match AS m ON m.match_id = er.match_id
            WHERE m.league_shortcut = :league
              AND m.season_start_year = :season
              AND m.matchday <= :matchday
            ORDER BY er.team_id, m.kickoff_utc DESC, m.match_id DESC
        """),
        {
            "league": LEAGUE,
            "season": SEASON,
            "matchday": AS_OF_MATCHDAY,
        },
    ).mappings().all()

ratings = {team_id: 1500.0 for team_id in teams}
for row in elo_rows:
    ratings[row["team_id"]] = float(row["rating_after"])

# Prepare fixture-specific goal means.
fixtures = []
for match in remaining_matches:
    home_id = match["home_team_id"]
    away_id = match["away_team_id"]

    if home_id not in ratings or away_id not in ratings:
        continue

    home_mean, away_mean = expected_goals(
        ratings[home_id],
        ratings[away_id],
    )
    fixtures.append((home_id, away_id, home_mean, away_mean))

if not fixtures:
    raise SystemExit("No usable remaining fixtures found.")

rng = np.random.default_rng(RANDOM_SEED)
team_index = {team_id: index for index, team_id in enumerate(teams)}

# Each row is one simulation; each column is one team's final points.
final_points = np.zeros((N_SIMS, len(teams)), dtype=np.int16)

for team_id, points in points_now.items():
    final_points[:, team_index[team_id]] = points

# Simulate each remaining fixture for all simulations at once.
for home_id, away_id, home_mean, away_mean in fixtures:
    home_goals = rng.poisson(home_mean, size=N_SIMS)
    away_goals = rng.poisson(away_mean, size=N_SIMS)

    home_index = team_index[home_id]
    away_index = team_index[away_id]

    final_points[:, home_index] += np.where(
        home_goals > away_goals,
        3,
        np.where(home_goals == away_goals, 1, 0),
    )

    final_points[:, away_index] += np.where(
        away_goals > home_goals,
        3,
        np.where(away_goals == home_goals, 1, 0),
    )

# Randomly break teams tied on points in each simulated season.
# This assigns exactly one champion, four top-four places, and three
# bottom-three places per simulation.
tie_breakers = rng.random(final_points.shape)
ranked_team_indices = np.lexsort(
    (tie_breakers, final_points),
    axis=1,
)

title_counts = np.zeros(len(teams), dtype=np.int64)
top4_counts = np.zeros(len(teams), dtype=np.int64)
relegation_counts = np.zeros(len(teams), dtype=np.int64)

for simulation_index in range(N_SIMS):
    order = ranked_team_indices[simulation_index]  # lowest to highest

    relegated_indices = order[:3]
    champion_index = order[-1]
    top4_indices = order[-4:]

    title_counts[champion_index] += 1
    top4_counts[top4_indices] += 1
    relegation_counts[relegated_indices] += 1

p_title = title_counts / N_SIMS
p_top4 = top4_counts / N_SIMS
p_relegation = relegation_counts / N_SIMS

results = []
for index, team_id in enumerate(teams):
    results.append({
        "league": LEAGUE,
        "season": SEASON,
        "matchday": AS_OF_MATCHDAY,
        "team_id": team_id,
        "expected_points": float(final_points[:, index].mean()),
        "p_title": float(p_title[index]),
        "p_top4": float(p_top4[index]),
        "p_relegation": float(p_relegation[index]),
        "n_sims": N_SIMS,
    })

with engine.begin() as connection:
    for result in results:
        connection.execute(
            text("""
                INSERT INTO sim_results (
                    league_shortcut,
                    season_start_year,
                    as_of_matchday,
                    team_id,
                    expected_points,
                    p_title,
                    p_top4,
                    p_relegation,
                    n_sims,
                    run_at
                )
                VALUES (
                    :league,
                    :season,
                    :matchday,
                    :team_id,
                    :expected_points,
                    :p_title,
                    :p_top4,
                    :p_relegation,
                    :n_sims,
                    now()
                )
                ON CONFLICT (
                    league_shortcut,
                    season_start_year,
                    as_of_matchday,
                    team_id
                ) DO UPDATE SET
                    expected_points = EXCLUDED.expected_points,
                    p_title = EXCLUDED.p_title,
                    p_top4 = EXCLUDED.p_top4,
                    p_relegation = EXCLUDED.p_relegation,
                    n_sims = EXCLUDED.n_sims,
                    run_at = EXCLUDED.run_at
            """),
            result,
        )

engine.dispose()

print(
    f"Saved {len(results)} team simulation results for "
    f"{LEAGUE} season {SEASON}, after matchday {AS_OF_MATCHDAY}, "
    f"using {N_SIMS} simulations."
)