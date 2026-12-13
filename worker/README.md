# Cloudflare Worker Setup (3 Minutes, 100% Free)

This tiny Worker sits between your shared GitHub Pages dashboard and Gemini 4 so:
- Your `GEMINI_API_KEY` and `GITHUB_TOKEN` **never** touch the browser.
- Only family members with your **Family Passcode** can chat or save settings.
- A hard daily rate limit (`DAILY_CHAT_LIMIT = 25`) prevents accidental quota overrun.
- Chatting & re-ranking uses **0 SerpApi credits**.

## Quickest Setup (Cloudflare Web Dashboard — No CLI Needed)
1. Sign up / log in at [Cloudflare Workers](https://dash.cloudflare.com/) (free plan: 100,000 requests/day).
2. Go to **Workers & Pages → Create → Create Worker**.
3. Name it `italy-2027-travel-chat` and click **Deploy**.
4. Click **Edit code**, paste the contents of `worker/src/index.js`, and click **Deploy**.
5. Go to **Settings → Variables and Secrets → Add** and add these **Encrypted Secrets**:
   - `FAMILY_PASSCODE` — pick any short family passcode (e.g. `venice2027`)
   - `GEMINI_API_KEY` — your free Google AI Studio key
   - `GITHUB_TOKEN` *(optional, enables 1-click "Save Changes for Everyone")* — create a [Fine-Grained GitHub Token](https://github.com/settings/personal-access-tokens/new) scoped **only** to repository `cmsileo/italy-2027-travel-agent` with **Repository permissions → Contents: Read and write**.
6. Copy your Worker URL (e.g. `https://italy-2027-travel-chat.<your-subdomain>.workers.dev`).
7. Open [your Family Dashboard](https://cmsileo.github.io/italy-2027-travel-agent/), click **💬 Chat with Travel Agent**, paste the Worker URL + your Family Passcode once, and you're live!
