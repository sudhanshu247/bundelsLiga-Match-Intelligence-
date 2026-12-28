# Bundesliga Match Intelligence

A football analytics project for Germany’s 1. Bundesliga and 2. Bundesliga. It collects OpenLigaDB match data, stores it in PostgreSQL, analyzes results, builds Elo ratings, simulates a season, and displays results in Streamlit.

## Tools

- Python
- OpenLigaDB API
- PostgreSQL and pgAdmin
- pandas, NumPy, SQLAlchemy, requests
- Streamlit and Plotly
- pytest

## Data

The project stores raw JSON under `data/raw/` and processes match data for `bl1` and `bl2`, with season start years 2010–2025.

Known data limitations:

- The official standings response for `bl2` 2010/11 contains placeholder zero values and is excluded from validation.
- One goal record lacks required score-after values and is skipped.
- The loaded goal-event data does not match full-time scores for 367 of 9,792 scored matches (3.75%).
- Attendance and venue fields are incomplete or inconsistent in the source.

## Setup

1. Install Python and PostgreSQL.
2. Create a PostgreSQL database named `capstone`.
3. Create a `.env` file in the project root:

   ```text
   DATABASE_URL=postgresql+psycopg2://postgres:12345@localhost:5432/capstone