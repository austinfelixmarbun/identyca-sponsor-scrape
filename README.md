cat << 'EOF' > README.md
# Identyca Sponsor Scraper & Scorer

A command-line tool that finds sponsor pages on a conference website, collects sponsor details, downloads their logos, and scores each sponsor.

## What's Inside

- `run.py` — Main script that visits the site, finds sponsors, downloads logos, and saves the results
- `schema.py` — Checks that the saved data matches the required format
- `scorer.py` — Calculates how reliable each record is and how valuable each sponsor is
- `requirements.txt` — List of Python packages needed to run the tool
- `.env.example` — Example settings file (copy to `.env` if adding an optional Gemini API key)

## How to Set Up

1. Create and activate a virtual environment:
   python -m venv .venv
   source .venv/Scripts/activate

2. Install required packages:
   pip install -r requirements.txt

3. (Optional) Copy `.env.example` to `.env` and add a `GEMINI_API_KEY` if you want AI vision backup for logos without text. The tool works without it.

## How to Run

Run the tool with one command:

python run.py --url "https://www.arena-international.com/event/octkorea2025/#sponsors" --out output_conf_a/
python run.py --url "https://www.ssiem2026.org" --out output_conf_b/

## Output

Each run creates an output folder containing:
- `sponsors.json` — Clean list of extracted sponsors and their scores
- `logos/` — Folder with each sponsor's logo image
EOF