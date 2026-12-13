/**
 * Italy 2027 Family Travel Agent — Cloudflare Worker Proxy
 *
 * Keeps GEMINI_API_KEY and GITHUB_TOKEN strictly server-side, enforces a shared
 * Family Passcode and daily rate limit, and allows instant chat + optional
 * 1-click saving of updated config/trip.json back to GitHub.
 */

const GITHUB_OWNER = "cmsileo";
const GITHUB_REPO = "italy-2027-travel-agent";
const ALLOWED_ORIGINS = new Set([
  "https://cmsileo.github.io",
  "http://localhost:8000",
  "http://localhost:8080",
  "http://127.0.0.1:8000",
]);

const CHAT_RESPONSE_SCHEMA = {
  type: "object",
  properties: {
    reply: {
      type: "string",
      description:
        "Clear, friendly, concise travel-agent response answering the parent's question and explaining the new recommendations.",
    },
    apply_patch: {
      type: "boolean",
      description:
        "True if the user asked to change any trip parameters (airports, stops, layover cap, budget, dates, open-jaw); false for pure Q&A.",
    },
    summary_of_changes: {
      type: "array",
      items: { type: "string" },
      description:
        "Short human-readable list of each parameter change (e.g., 'Excluded EWR', 'Set max layover to 120 min'). Empty if apply_patch is false.",
    },
    config_patch: {
      type: "object",
      description: "Only include fields that should change.",
      properties: {
        enabled_hubs: {
          type: "array",
          items: { type: "string", enum: ["PHL", "MDT", "BWI", "EWR"] },
          description: "List of allowed departure hubs from Lancaster, PA.",
        },
        max_stops: {
          type: "integer",
          description: "Maximum stops allowed per direction (0 = nonstop only, 1 = up to 1 stop, 2 = up to 2 stops).",
        },
        max_layover_minutes: {
          type: "integer",
          description: "Maximum acceptable layover duration in minutes (e.g., 120 for 2 hours, 180 for 3 hours).",
        },
        min_layover_minutes: {
          type: "integer",
          description: "Minimum comfortable layover duration in minutes for a family with kids (e.g., 75 or 90).",
        },
        target_door_to_door_usd: {
          type: "integer",
          description: "Target total door-to-door budget for all 4 travelers in USD.",
        },
        alert_door_to_door_usd: {
          type: "integer",
          description: "Strong Buy alert threshold for all 4 travelers in USD.",
        },
        allow_open_jaw: {
          type: "boolean",
          description: "Whether open-jaw / multi-city itineraries (e.g. into VCE, out of FCO) are allowed.",
        },
        prefer_nonstop_with_kids: {
          type: "boolean",
          description: "Whether to strongly favor nonstop flights for kids ages 6 and 9.",
        },
      },
    },
  },
  required: ["reply", "apply_patch", "summary_of_changes"],
};

// Per-isolate fallback daily counter if KV namespace isn't bound
const memoryRateCounts = new Map();

function corsHeaders(origin) {
  const allowed = origin && ALLOWED_ORIGINS.has(origin) ? origin : "https://cmsileo.github.io";
  return {
    "Access-Control-Allow-Origin": allowed,
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, X-Family-Passcode",
    "Access-Control-Max-Age": "86400",
    Vary: "Origin",
  };
}

function jsonResp(body, status, origin) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      ...corsHeaders(origin),
    },
  });
}

function timingSafeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const enc = new TextEncoder();
  const ab = enc.encode(a);
  const bb = enc.encode(b);
  if (ab.length !== bb.length) return false;
  let diff = 0;
  for (let i = 0; i < ab.length; i++) diff |= ab[i] ^ bb[i];
  return diff === 0;
}

async function checkAndIncrementDailyLimit(env) {
  const maxDaily = parseInt(env.DAILY_CHAT_LIMIT || "25", 10);
  const dayKey = `chat_count_${new Date().toISOString().slice(0, 10)}`;

  if (env.RATE_LIMIT_KV) {
    const current = parseInt((await env.RATE_LIMIT_KV.get(dayKey)) || "0", 10);
    if (current >= maxDaily) {
      return { allowed: false, remaining: 0, maxDaily };
    }
    const next = current + 1;
    await env.RATE_LIMIT_KV.put(dayKey, String(next), { expirationTtl: 172800 });
    return { allowed: true, remaining: Math.max(0, maxDaily - next), maxDaily };
  }

  const current = memoryRateCounts.get(dayKey) || 0;
  if (current >= maxDaily) {
    return { allowed: false, remaining: 0, maxDaily };
  }
  const next = current + 1;
  memoryRateCounts.set(dayKey, next);
  return { allowed: true, remaining: Math.max(0, maxDaily - next), maxDaily };
}

async function callGeminiChat(env, payload) {
  const apiKey = (env.GEMINI_API_KEY || "").trim();
  if (!apiKey) {
    throw new Error("GEMINI_API_KEY is not configured in Cloudflare Worker secrets.");
  }

  const { message, history = [], trip_config = {}, top_itineraries = [] } = payload;

  const recentHistory = history
    .slice(-6)
    .map((m) => `${m.role === "user" ? "Parent" : "Travel Agent"}: ${m.text}`)
    .join("\n");

  const prompt = [
    "You are the dedicated Family Travel Agent for two parents in Lancaster, PA traveling with two kids (ages 6 and 9) to Italy (Depart Sun Jun 6, 2027 -> Venice Jun 7-10 -> Florence Jun 10-15 -> Rome Jun 15-17 -> Fly home Thu Jun 17, 2027).",
    "Departure hubs modeled: PHL (Amtrak Keystone + SEPTA or drive), MDT (45m drive), BWI (90m drive), EWR (higher effort, Amtrak or drive).",
    "",
    `Current trip settings: ${JSON.stringify(trip_config)}`,
    "",
    `Current top live door-to-door itineraries (already fetched; 0 SerpApi credits needed to re-filter/re-rank):`,
    JSON.stringify(top_itineraries.slice(0, 12)),
    "",
    recentHistory ? `Recent conversation:\n${recentHistory}\n` : "",
    `Parent's message: ${message}`,
    "",
    "Instructions:",
    "1. Answer clearly and concisely for busy parents (2-4 sentences + bullet recommendations if helpful).",
    "2. If they ask to change ANY trip settings (e.g., exclude an airport like EWR, require nonstop only, cap layover minutes, adjust budget, toggle open-jaw), set apply_patch=true and populate config_patch with ONLY the changed fields plus summary_of_changes.",
    "3. Reference actual door-to-door totals, airlines, layover durations, and Buy Now vs. Wait guidance from the live itineraries provided.",
  ].join("\n");

  const models = ["gemini-4-hydrogen", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"];
  let lastError = "Unknown Gemini error";

  for (const model of models) {
    const res = await fetch("https://generativelanguage.googleapis.com/v1beta/interactions", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "x-goog-api-key": apiKey,
        "Api-Revision": "2026-05-20",
      },
      body: JSON.stringify({
        model,
        input: prompt,
        response_format: {
          type: "text",
          mime_type: "application/json",
          schema: CHAT_RESPONSE_SCHEMA,
        },
      }),
    });

    if (!res.ok) {
      lastError = `${model} HTTP ${res.status}: ${(await res.text()).slice(0, 180)}`;
      continue;
    }

    const data = await res.json();
    // Extract text from Interactions API steps/outputs
    let rawText = data.output_text || "";
    if (!rawText && Array.isArray(data.steps)) {
      for (const step of data.steps) {
        if (step.type === "model_output" && Array.isArray(step.content)) {
          for (const part of step.content) {
            if (part.type === "text" && part.text) rawText += part.text;
          }
        }
      }
    }
    if (!rawText && Array.isArray(data.outputs)) {
      for (const out of data.outputs) {
        if (out.type === "text" && out.text) rawText += out.text;
      }
    }
    if (!rawText) {
      lastError = `${model}: empty response payload`;
      continue;
    }

    const parsed = JSON.parse(rawText);
    return { ...parsed, model_used: model };
  }

  throw new Error(lastError);
}

async function commitTripConfigToGitHub(env, newConfig, commitMessage) {
  const token = (env.GITHUB_TOKEN || "").trim();
  if (!token) {
    throw new Error("GITHUB_TOKEN is not configured in Cloudflare Worker secrets.");
  }

  // Basic schema validation so only a valid trip.json object can be saved
  if (!newConfig || !newConfig.origin || !Array.isArray(newConfig.origin.hubs) || !newConfig.preferences) {
    throw new Error("Invalid trip.json payload.");
  }

  const files = ["config/trip.json", "dashboard/data/trip.json"];
  const results = [];

  for (const filePath of files) {
    const apiUrl = `https://api.github.com/repos/${GITHUB_OWNER}/${GITHUB_REPO}/contents/${filePath}`;
    const getRes = await fetch(apiUrl, {
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "User-Agent": "italy-2027-travel-agent-worker",
      },
    });
    if (!getRes.ok) {
      throw new Error(`GitHub GET ${filePath} failed: HTTP ${getRes.status}`);
    }
    const existing = await getRes.json();
    const contentStr = JSON.stringify(newConfig, null, 2) + "\n";
    const base64Content = btoa(unescape(encodeURIComponent(contentStr)));

    const putRes = await fetch(apiUrl, {
      method: "PUT",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "Content-Type": "application/json",
        "User-Agent": "italy-2027-travel-agent-worker",
      },
      body: JSON.stringify({
        message: commitMessage || "chore: update family trip settings via dashboard chat",
        content: base64Content,
        sha: existing.sha,
        branch: "main",
      }),
    });
    if (!putRes.ok) {
      throw new Error(`GitHub PUT ${filePath} failed: HTTP ${putRes.status}`);
    }
    const putData = await putRes.json();
    results.push({ path: filePath, commit: putData.commit?.sha?.slice(0, 7) });
  }

  return results;
}

export default {
  async fetch(request, env) {
    const origin = request.headers.get("Origin") || "";
    const url = new URL(request.url);

    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders(origin) });
    }

    if (request.method === "GET" && url.pathname === "/api/health") {
      return jsonResp(
        {
          ok: true,
          has_passcode: Boolean((env.FAMILY_PASSCODE || "").trim()),
          has_gemini_key: Boolean((env.GEMINI_API_KEY || "").trim()),
          has_github_token: Boolean((env.GITHUB_TOKEN || "").trim()),
        },
        200,
        origin
      );
    }

    if (request.method !== "POST") {
      return jsonResp({ error: "Method not allowed" }, 405, origin);
    }

    // Verify Family Passcode on every POST request
    const expectedPasscode = (env.FAMILY_PASSCODE || "").trim();
    const suppliedPasscode = (request.headers.get("X-Family-Passcode") || "").trim();
    if (!expectedPasscode) {
      return jsonResp(
        {
          error:
            "FAMILY_PASSCODE is not set in Worker Runtime Secrets yet (Cloudflare -> Settings -> Variables and Secrets -> Deploy).",
        },
        500,
        origin
      );
    }
    if (!timingSafeEqual(suppliedPasscode, expectedPasscode)) {
      return jsonResp({ error: "Invalid family passcode." }, 401, origin);
    }

    try {
      const body = await request.json();

      if (url.pathname === "/api/chat") {
        const limit = await checkAndIncrementDailyLimit(env);
        if (!limit.allowed) {
          return jsonResp(
            {
              error: `Daily family chat safety limit reached (${limit.maxDaily}/day). Resets at midnight UTC.`,
            },
            429,
            origin
          );
        }
        const result = await callGeminiChat(env, body);
        return jsonResp(
          {
            ...result,
            remaining_today: limit.remaining,
            daily_limit: limit.maxDaily,
          },
          200,
          origin
        );
      }

      if (url.pathname === "/api/save-config") {
        const saved = await commitTripConfigToGitHub(env, body.trip_config, body.commit_message);
        return jsonResp(
          {
            ok: true,
            saved,
            note: "Saved to config/trip.json! Tomorrow's 7 AM run (and the shared dashboard) will use your new settings with 0 SerpApi credits spent now.",
          },
          200,
          origin
        );
      }

      return jsonResp({ error: "Not found" }, 404, origin);
    } catch (err) {
      return jsonResp({ error: err.message || "Worker error" }, 500, origin);
    }
  },
};
