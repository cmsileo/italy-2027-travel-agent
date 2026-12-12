# Italy Family Travel Agent (June 2027)

An automated flight + ground-transport monitor and shared family dashboard designed for a family of four (**2 adults + 2 kids ages 6 & 9**) traveling from **Lancaster, PA** to **Italy in June 2027**.

## What It Does
1. **True Door-to-Door Cost Modeling from Lancaster, PA**:
   - **PHL (Philadelphia)**: Compares **Amtrak Keystone (`LNC` → 30th St) + SEPTA Airport Line** (no parking!) vs. driving + economy parking.
   - **MDT (Harrisburg)**: Models the easy 45-minute drive + long-term parking.
   - **BWI (Baltimore)**: Models the 90-minute drive + $12/day long-term parking.
   - **EWR (Newark)**: Models Amtrak to Newark Airport Station vs. driving + PA/NJ Turnpike tolls + EWR parking, with an effort penalty so it only wins when the savings or nonstop convenience truly justify the extra trek.
2. **Italy Gateway & Open-Jaw Optimization**:
   - Evaluates round-trip and open-jaw (multi-city) itineraries across Rome (`FCO`), Milan (`MXP`), Venice (`VCE`), Naples (`NAP`), and Florence (`FLR`), factoring in Italian high-speed rail (Frecciarossa/Italo) transfers.
3. **Family Comfort Scoring (Kids Ages 6 & 9)**:
   - Balances door-to-door price (60%) and family comfort (40% — favoring nonstop flights, Amtrak/short drives, comfortable layovers, and open-jaw routes that avoid backtracking).
4. **Automated Daily Monitoring + Shared Family Dashboard**:
   - Runs automatically every morning via **GitHub Actions** (`.github/workflows/monitor.yml`).
   - Publishes a mobile-friendly **Shared Web Dashboard** to **GitHub Pages** (`dashboard/index.html`) where you and your wife can filter deals, inspect cost breakdowns, and adjust trip criteria.
   - Generates a clean Markdown digest (`data/latest_report.md`) that can sync directly into a **shared Google Doc**.

## Quick Start

### 1. Run Locally
```bash
python3 -m agent.monitor
```
Outputs are written to `data/deals.json`, `data/history.json`, `data/latest_report.md`, and `dashboard/data/deals.json`.

### 2. Switch from Demo Baseline to Live Flight Pricing
Add **either** of these sets of secrets to your GitHub repository (**Settings → Secrets and variables → Actions**):
- **Option A — SerpApi (Google Flights, recommended for multi-airline & Google Flights accuracy):**
  - `SERPAPI_API_KEY` (free tier includes 100 searches/month)
- **Option B — Amadeus Self-Service API (free developer tier):**
  - `AMADEUS_CLIENT_ID`
  - `AMADEUS_CLIENT_SECRET`
  - `AMADEUS_ENV` (`test` or `production`)

### 3. Enable the Shared Family Dashboard (GitHub Pages)
In your GitHub repo, go to **Settings → Pages → Build and deployment → Source** and select **GitHub Actions**. After the next workflow run, your shared family URL will be live!

### 4. Customize Dates & Italy Cities
Edit `config/trip.json` (or use the **Family Trip Preferences** tab inside the dashboard to generate an updated `trip.json`).
