#!/usr/bin/env python3
"""
Clippers HQ v2 — Automated News, Stats, AI Deep-Dive & Native Web Push Scanner
"""

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from html import unescape

try:
    from pywebpush import webpush, WebPushException
    HAS_WEBPUSH = True
except ImportError:
    HAS_WEBPUSH = False

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
PUSH_SUBSCRIPTION = os.environ.get("PUSH_SUBSCRIPTION", "").strip()
TEST_PUSH = os.environ.get("TEST_PUSH", "").strip().lower() == "true"

APP_URL = "https://ejames1226.github.io/clippers-hq/"
DATA_PATH = os.path.join("data", "clippers_data.json")
ALERT_PATH = os.path.join("data", "last_alert.json")

USER_AGENT = "Mozilla/5.0 (compatible; ClippersHQBot/2.0; +https://github.com/ejames1226/clippers-hq)"

RIVAL_TEAMS = {
    "LAL": "Lakers (LA Rivalry)",
    "PHX": "Suns (Pacific Rival)",
    "DEN": "Nuggets (West Contender)",
    "GSW": "Warriors (Pacific Rival)",
    "GS":  "Warriors (Pacific Rival)",
    "DAL": "Mavericks (Playoff Rival)",
    "OKC": "Thunder (West Contender)",
    "SAC": "Kings (Pacific Rival)",
}

KEY_DATES = [
    {"title": "NBA Trade Deadline", "date": "2027-02-04", "tag": "Trades", "note": "12:00 PM PT — Final buzzer for mid-season roster moves."},
    {"title": "NBA All-Star Weekend", "date": "2027-02-19", "tag": "Milestone", "note": "Mid-season break & rest window."},
    {"title": "Regular Season Finale", "date": "2027-04-11", "tag": "Playoffs", "note": "Final Western Conference seeding locked."},
    {"title": "NBA Play-In Tournament", "date": "2027-04-13", "tag": "Playoffs", "note": "Seeds 7–10 battle for final playoff spots."},
    {"title": "NBA Playoffs Begin", "date": "2027-04-17", "tag": "Playoffs", "note": "First Round tips off."}
]


def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def http_get_json(url, timeout=20):
    return json.loads(http_get(url, timeout=timeout))


def strip_html(text):
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def now_pacific():
    utc_now = datetime.now(timezone.utc)
    year = utc_now.year
    mar1 = datetime(year, 3, 1, tzinfo=timezone.utc)
    dst_start = mar1 + timedelta(days=(6 - mar1.weekday()) % 7 + 7, hours=10)
    nov1 = datetime(year, 11, 1, tzinfo=timezone.utc)
    dst_end = nov1 + timedelta(days=(6 - nov1.weekday()) % 7, hours=9)
    offset = -7 if dst_start <= utc_now < dst_end else -8
    tz_label = "PDT" if offset == -7 else "PST"
    pt_now = utc_now.astimezone(timezone(timedelta(hours=offset)))
    return pt_now, tz_label


def format_iso_to_pt(iso_str):
    if not iso_str:
        return "TBD"
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        _, tz_label = now_pacific()
        offset = -7 if tz_label == "PDT" else -8
        pt_dt = dt.astimezone(timezone(timedelta(hours=offset)))
        return pt_dt.strftime(f"%a %b %d • %I:%M %p {tz_label}").replace(" 0", " ")
    except Exception:
        return iso_str


def fetch_espn_news():
    items = []
    try:
        data = http_get_json("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/news?team=12&limit=18")
        for a in data.get("articles", []):
            img = ""
            images = a.get("images") or []
            if images:
                # Prefer action photos over matchup graphic logos when multiple exist
                for im in images:
                    u = im.get("url", "")
                    if u and "combiner" not in u.lower() and "default-team" not in u.lower():
                        img = u
                        break
                if not img:
                    img = images[0].get("url", "")
            link = a.get("links", {}).get("web", {}).get("href", "")
            items.append({
                "title": a.get("headline", "").strip(),
                "description": strip_html(a.get("description", "")),
                "url": link,
                "source": "ESPN",
                "published": a.get("published", ""),
                "image_url": img
            })
    except Exception as e:
        print(f"[warn] ESPN news fetch failed: {e}")
    return items


def fetch_rss(url, source_name, filter_clippers=False, limit=12):
    items = []
    try:
        xml_text = http_get(url, timeout=18)
        root = ET.fromstring(xml_text)
        entries = root.findall(".//item")
        is_atom = False
        if not entries:
            entries = root.findall(".//{http://www.w3.org/2005/Atom}entry")
            is_atom = True

        for entry in entries:
            if len(items) >= limit:
                break
            if is_atom:
                title = (entry.findtext("{http://www.w3.org/2005/Atom}title") or "").strip()
                desc = strip_html(entry.findtext("{http://www.w3.org/2005/Atom}summary") or entry.findtext("{http://www.w3.org/2005/Atom}content") or "")
                link_el = entry.find("{http://www.w3.org/2005/Atom}link")
                link = link_el.attrib.get("href", "") if link_el is not None else ""
                pub = (entry.findtext("{http://www.w3.org/2005/Atom}published") or entry.findtext("{http://www.w3.org/2005/Atom}updated") or "").strip()
                img = ""
            else:
                title = (entry.findtext("title") or "").strip()
                desc = strip_html(entry.findtext("description") or "")
                link = (entry.findtext("link") or "").strip()
                pub = (entry.findtext("pubDate") or "").strip()
                img = ""
                for child in entry:
                    tag = child.tag.lower()
                    if "content" in tag or "thumbnail" in tag or "enclosure" in tag:
                        cand = child.attrib.get("url", "")
                        if cand and any(ext in cand.lower() for ext in [".jpg", ".jpeg", ".png", ".webp", "espncdn", "cbsi", "yimg"]):
                            img = cand
                            break
                if not img:
                    m = re.search(r'<img[^>]+src="([^"]+)"', entry.findtext("description") or "")
                    if m:
                        img = m.group(1)

            if not title or not link:
                continue

            if filter_clippers:
                haystack = f"{title} {desc}".lower()
                if not any(k in haystack for k in ["clipper", "intuit dome", "ty lue", "tyronn lue", "los angeles clippers", "la clippers"]):
                    continue

            items.append({
                "title": strip_html(title),
                "description": desc[:420],
                "url": link,
                "source": source_name,
                "published": pub,
                "image_url": img
            })
    except Exception as e:
        print(f"[warn] RSS {source_name} failed: {e}")
    return items


def collect_all_news():
    all_news = []
    all_news.extend(fetch_espn_news())
    all_news.extend(fetch_rss("https://www.cbssports.com/rss/headlines/nba/", "CBS Sports", True, 8))
    all_news.extend(fetch_rss("https://sports.yahoo.com/nba/rss.xml", "Yahoo Sports", True, 8))
    all_news.extend(fetch_rss("https://basketball.realgm.com/rss/wiretap/0/0.xml", "RealGM Wiretap", True, 8))
    all_news.extend(fetch_rss(
        "https://news.google.com/rss/search?q=%22LA+Clippers%22+OR+%22Los+Angeles+Clippers%22+when:2d&hl=en-US&gl=US&ceid=US:en",
        "Clippers Beat", False, 12
    ))
    all_news.extend(fetch_rss(
        "https://news.google.com/rss/search?q=%22LA+Clippers%22+(trade+OR+rumor+OR+draft+OR+injury)+when:4d&hl=en-US&gl=US&ceid=US:en",
        "Clippers Rumors", False, 8
    ))

    seen = set()
    unique = []
    for item in all_news:
        key = re.sub(r"[^a-z0-9]", "", item["title"].lower())[:55]
        if key and key not in seen:
            seen.add(key)
            unique.append(item)
    print(f"[info] Collected {len(unique)} unique Clippers articles.")
    return unique[:30]


def fetch_team_and_schedule():
    team_info = {
        "name": "LA Clippers",
        "record": "--",
        "standing": "Western Conference",
        "streak": "--",
        "next_game": None
    }
    upcoming = []
    recent_completed = []

    try:
        t = http_get_json("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/lac").get("team", {})
        rec_items = t.get("record", {}).get("items", [])
        if rec_items:
            team_info["record"] = rec_items[0].get("summary", "--")
            for st in rec_items[0].get("stats", []):
                if st.get("name") == "streak":
                    val = st.get("value", 0)
                    team_info["streak"] = f"W{int(val)}" if val > 0 else f"L{abs(int(val))}" if val < 0 else "--"
        team_info["standing"] = t.get("standingSummary", "Western Conference")
    except Exception as e:
        print(f"[warn] Team fetch failed: {e}")

    try:
        sched = http_get_json("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/lac/schedule")
        utc_now = datetime.now(timezone.utc)
        for ev in sched.get("events", []):
            ev_id = str(ev.get("id", ""))
            ev_date = ev.get("date", "")
            try:
                dt = datetime.fromisoformat(ev_date.replace("Z", "+00:00"))
            except Exception:
                continue
            comp = (ev.get("competitions") or [{}])[0]
            status_type = comp.get("status", {}).get("type", {})
            completed = bool(status_type.get("completed"))

            competitors = comp.get("competitors", [])
            opp = None
            is_home = False
            lac_score = ""
            opp_score = ""
            lac_won = False
            for c in competitors:
                abbr = c.get("team", {}).get("abbreviation", "")
                sc = c.get("score", {})
                sc_val = sc.get("displayValue", "") if isinstance(sc, dict) else str(sc)
                if abbr == "LAC":
                    is_home = (c.get("homeAway") == "home")
                    lac_score = sc_val
                    lac_won = bool(c.get("winner"))
                else:
                    opp = c.get("team", {})
                    opp_score = sc_val
            if not opp:
                continue

            opp_abbr = opp.get("abbreviation", "")
            opp_name = opp.get("displayName", opp.get("shortDisplayName", opp_abbr))
            opp_logo = (opp.get("logos") or [{}])[0].get("href", "")
            broadcasts = []
            for b in comp.get("broadcasts", []):
                broadcasts.extend(b.get("names", []))
            venue = comp.get("venue", {}).get("fullName", "Intuit Dome" if is_home else "Away")

            game_obj = {
                "event_id": ev_id,
                "opponent": opp_name,
                "opponent_abbr": opp_abbr,
                "opponent_logo": opp_logo,
                "date_iso": ev_date,
                "date_pt": format_iso_to_pt(ev_date),
                "is_home": is_home,
                "venue": venue,
                "broadcast": ", ".join(broadcasts[:2]) if broadcasts else "FanDuel SN / League Pass",
                "is_rivalry": opp_abbr in RIVAL_TEAMS,
                "rivalry_label": RIVAL_TEAMS.get(opp_abbr, ""),
                "completed": completed,
                "lac_score": lac_score,
                "opp_score": opp_score,
                "lac_won": lac_won
            }

            if completed:
                recent_completed.append(game_obj)
            elif dt >= utc_now - timedelta(hours=5):
                if len(upcoming) < 14:
                    upcoming.append(game_obj)
    except Exception as e:
        print(f"[warn] Schedule fetch failed: {e}")

    if upcoming:
        team_info["next_game"] = upcoming[0]
    return team_info, upcoming, recent_completed[-5:][::-1]


def fetch_player_overview(athlete_id):
    stats = {"ppg": 0.0, "rpg": 0.0, "apg": 0.0, "spg": 0.0, "bpg": 0.0, "fg_pct": 0.0, "fg3_pct": 0.0, "ft_pct": 0.0, "mpg": 0.0, "gp": 0}
    last5 = []
    try:
        url = f"https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{athlete_id}/overview"
        ov = http_get_json(url, timeout=12)

        stat_block = ov.get("statistics", {})
        names = [n.lower() for n in stat_block.get("names", [])]
        splits = stat_block.get("splits", [])
        if splits and names:
            vals = splits[0].get("stats", [])
            stat_map = dict(zip(names, vals))
            def fval(keys):
                for k in keys:
                    if k in stat_map:
                        try:
                            return round(float(str(stat_map[k]).replace("%", "")), 1)
                        except Exception:
                            pass
                return 0.0
            stats["ppg"] = fval(["avgpoints", "points"])
            stats["rpg"] = fval(["avgrebounds", "rebounds"])
            stats["apg"] = fval(["avgassists", "assists"])
            stats["spg"] = fval(["avgsteals", "steals"])
            stats["bpg"] = fval(["avgblocks", "blocks"])
            stats["fg_pct"] = fval(["fieldgoalpct", "fg%"])
            stats["fg3_pct"] = fval(["threepointpct", "threepointfieldgoalpct", "3p%"])
            stats["ft_pct"] = fval(["freethrowpct", "ft%"])
            stats["mpg"] = fval(["avgminutes", "minutes"])
            stats["gp"] = int(fval(["gamesplayed", "gp"]))

        glog = ov.get("gameLog", {})
        g_names = [n.lower() for n in glog.get("statistics", [{}])[0].get("names", [])] if glog.get("statistics") else []
        g_events_map = glog.get("events", {})
        g_entries = glog.get("statistics", [{}])[0].get("events", []) if glog.get("statistics") else []
        for ge in g_entries[:5]:
            eid = str(ge.get("eventId", ""))
            gvals = ge.get("stats", [])
            gmap = dict(zip(g_names, gvals))
            ev_meta = g_events_map.get(eid, {})
            opp_abbr = ev_meta.get("opponent", {}).get("abbreviation", "OPP")
            def gnum(keys):
                for k in keys:
                    if k in gmap:
                        try:
                            return int(float(gmap[k]))
                        except Exception:
                            pass
                return 0
            last5.append({
                "opp": opp_abbr,
                "pts": gnum(["points", "pts"]),
                "reb": gnum(["rebounds", "reb"]),
                "ast": gnum(["assists", "ast"]),
                "min": gnum(["minutes", "min"])
            })
        last5.reverse()
    except Exception as e:
        print(f"[warn] Overview failed for athlete {athlete_id}: {e}")
    return stats, last5


def fetch_roster():
    players = []
    try:
        data = http_get_json("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/lac/roster")
        athletes = data.get("athletes", [])
        for a in athletes:
            aid = str(a.get("id", ""))
            name = a.get("displayName", "Unknown")
            pos = a.get("position", {}).get("abbreviation", "F")
            jersey = a.get("jersey", "--")
            age = a.get("age", 25)
            height = a.get("displayHeight", "--")
            weight = a.get("displayWeight", "--")
            exp_years = a.get("experience", {}).get("years", 0)
            headshot = a.get("headshot", {}).get("href", "https://a.espncdn.com/i/headshots/nba/players/full/0.png")

            contract_info = a.get("contract", {})
            salary_num = contract_info.get("salary", 0)
            salary_str = f"${salary_num/1_000_000:.1f}M" if salary_num and salary_num > 100000 else "Standard NBA Deal"

            injuries = a.get("injuries", [])
            status = "Active"
            injury_note = ""
            if injuries:
                status = injuries[0].get("status", "Day-To-Day")
                injury_note = injuries[0].get("shortComment") or injuries[0].get("longComment") or ""

            stats, last5 = fetch_player_overview(aid)
            time.sleep(0.15)

            is_young_core = (isinstance(age, int) and age <= 24) or (isinstance(exp_years, int) and exp_years <= 2)

            players.append({
                "id": aid,
                "name": name,
                "position": pos,
                "jersey": jersey,
                "age": age,
                "height": height,
                "weight": weight,
                "experience": f"{exp_years} yr" if exp_years == 1 else f"{exp_years} yrs" if exp_years else "Rookie",
                "is_young_core": is_young_core,
                "headshot": headshot,
                "salary": salary_str,
                "status": status,
                "injury_note": injury_note,
                "stats": stats,
                "last5": last5,
                "ai_deep_dive": {
                    "role_and_form": "Tracking current rotation role and recent form.",
                    "development_watch": "Monitoring minutes, efficiency, and growth trajectory.",
                    "trade_and_contract": f"Current deal: {salary_str}. Monitoring trade deadline chatter.",
                    "ratings": {"offense": 72, "defense": 72, "playmaking": 68, "dev_upside": 75 if is_young_core else 65, "trade_buzz": 25}
                }
            })

        players.sort(key=lambda p: (p["stats"]["ppg"], p["stats"]["mpg"]), reverse=True)
        print(f"[info] Loaded {len(players)} Clippers players with stats.")
    except Exception as e:
        print(f"[warn] Roster fetch failed: {e}")
    return players


def call_gemini_json(prompt, models=("gemini-3.5-flash-lite", "gemini-3.8-flash")):
    if not GEMINI_API_KEY:
        print("[warn] GEMINI_API_KEY not set. Skipping AI enrichment.")
        return None

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.35,
            "responseMimeType": "application/json"
        }
    }
    body = json.dumps(payload).encode("utf-8")

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            text = res["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
        except Exception as e:
            print(f"[warn] Gemini call failed on {model}: {e}")
    return None


def enrich_news_with_gemini(raw_articles, team_info):
    if not raw_articles:
        return None
    compact = [
        {
            "idx": i,
            "title": a["title"],
            "source": a["source"],
            "published": a["published"],
            "description": a["description"][:300],
            "url": a["url"],
            "image_url": a["image_url"]
        }
        for i, a in enumerate(raw_articles[:25])
    ]

    prompt = f"""You are the head NBA beat analyst for a die-hard LA Clippers fan who wants fast, punchy, zero-fluff Clippers intel.
Team status: {team_info.get('record')} ({team_info.get('standing')}, streak: {team_info.get('streak')}).

Below are recently published Clippers news items:
{json.dumps(compact, ensure_ascii=False)}

Return a strict JSON object with this exact schema:
{{
  "daily_tldr": "2 crisp sentences summarizing the biggest Clippers storyline right now.",
  "picture_of_the_day": {{
    "image_url": "Pick the best REAL GAME ACTION PHOTO image_url from the articles above (avoid team-logo split graphics if a real player/game photo is available)",
    "caption": "1 punchy sentence caption describing the photo/story",
    "source": "Source name",
    "article_url": "Matching article url"
  }},
  "articles": [
    {{
      "title": "Short, sporty, punchy headline (max 85 chars)",
      "source": "Source name",
      "published": "Short human-readable date/time like 'Dec 28' or 'Today'",
      "category": "One of: Breaking, Trades, Injuries, Game Recap, Player Dev, Rivalry",
      "is_breaking": false,
      "breaking_reason": "Only non-empty if is_breaking is true",
      "summary": "2 concise sentences giving only the important facts.",
      "why_it_matters": "1 sharp sentence on what this means for the Clippers' season, young core, or trade deadline.",
      "url": "Exact article url from input",
      "image_url": "Exact image_url from input or empty string"
    }}
  ],
  "trade_buzz": [
    {{
      "headline": "Short trade rumor, rebuild angle, or asset storyline",
      "heat": "Low, Medium, or High",
      "summary": "2 concise sentences on the rumor, target, draft asset, or contract angle.",
      "players_mentioned": ["Player 1", "Player 2"]
    }}
  ],
  "dev_spotlight": {{
    "player": "Name of 1 Clippers player (especially young core) trending in development or stepping into a bigger role",
    "summary": "2 sentences on their growth, minutes, or impact."
  }}
}}

Rules:
- Select the TOP 6 to 10 most important, non-duplicate Clippers stories.
- Set "is_breaking": true ONLY for truly major news (completed trade, major trade talks heating up, star injury/return update, major signing/firing, or huge rivalry upset).
- Always provide 2-4 trade_buzz items.
"""
    return call_gemini_json(prompt)


def enrich_players_with_gemini(players, news_headlines):
    if not players:
        return
    top_players = players[:15]
    compact_players = [
        {
            "id": p["id"],
            "name": p["name"],
            "pos": p["position"],
            "age": p["age"],
            "exp": p["experience"],
            "salary": p["salary"],
            "status": p["status"],
            "injury_note": p["injury_note"],
            "stats": p["stats"],
            "last5": p["last5"]
        }
        for p in top_players
    ]

    prompt = f"""You are an elite NBA scout and LA Clippers analyst. Analyze these Clippers players using their current season stats, last 5 games, age, contract, injury status, and recent Clippers headlines.

Recent Clippers headlines:
{json.dumps(news_headlines[:12], ensure_ascii=False)}

Players:
{json.dumps(compact_players, ensure_ascii=False)}

Return a strict JSON object mapping each player "id" (string) to their deep-dive analysis:
{{
  "<player_id>": {{
    "role_and_form": "2 crisp sentences on their current role, recent 5-game form, and impact.",
    "development_watch": "1-2 sentences on their skill growth, efficiency trends, or what to watch next.",
    "trade_and_contract": "1-2 sentences on their contract value and whether they are a core piece or trade deadline chip.",
    "ratings": {{
      "offense": 0-99,
      "defense": 0-99,
      "playmaking": 0-99,
      "dev_upside": 0-99,
      "trade_buzz": 0-99
    }}
  }}
}}
"""
    ai_map = call_gemini_json(prompt)
    if isinstance(ai_map, dict):
        for p in players:
            entry = ai_map.get(p["id"])
            if isinstance(entry, dict):
                p["ai_deep_dive"] = {
                    "role_and_form": entry.get("role_and_form", p["ai_deep_dive"]["role_and_form"]),
                    "development_watch": entry.get("development_watch", p["ai_deep_dive"]["development_watch"]),
                    "trade_and_contract": entry.get("trade_and_contract", p["ai_deep_dive"]["trade_and_contract"]),
                    "ratings": entry.get("ratings", p["ai_deep_dive"]["ratings"])
                }


def send_native_web_push(title, body, url=APP_URL, tag="clippers-breaking"):
    if not (HAS_WEBPUSH and VAPID_PRIVATE_KEY and PUSH_SUBSCRIPTION):
        return False
    try:
        sub_info = json.loads(PUSH_SUBSCRIPTION)
        payload = json.dumps({
            "title": title,
            "body": body,
            "url": url,
            "tag": tag
        })
        webpush(
            subscription_info=sub_info,
            data=payload,
            vapid_private_key=VAPID_PRIVATE_KEY,
            vapid_claims={"sub": "mailto:clippers-hq@ejames1226.github.io"}
        )
        print("[info] Sent built-in Native Web Push notification to Clippers HQ!")
        return True
    except Exception as e:
        print(f"[warn] Native Web Push failed: {e}")
        return False


def maybe_send_breaking_alert(articles):
    if TEST_PUSH:
        print("[info] TEST_PUSH enabled — sending test notification...")
        ok = send_native_web_push(
            "CLIPPERS HQ: Built-in Alerts Active!",
            "Native notifications are wired straight into your Clippers HQ app. You can now delete ntfy!",
            APP_URL,
            "clippers-test"
        )
        if not ok:
            print("[warn] TEST_PUSH could not send via Web Push. Check VAPID_PRIVATE_KEY and PUSH_SUBSCRIPTION secrets.")
        return

    breaking = [a for a in articles if a.get("is_breaking")]
    if not breaking:
        print("[info] No breaking news this scan. Phone stays quiet.")
        return

    top = breaking[0]
    headline = top.get("title", "Clippers Breaking News")
    sig = re.sub(r"[^a-z0-9]", "", headline.lower())[:60]

    last_sig = ""
    if os.path.exists(ALERT_PATH):
        try:
            with open(ALERT_PATH, "r", encoding="utf-8") as f:
                last_sig = json.load(f).get("last_sig", "")
        except Exception:
            pass

    if sig == last_sig:
        print("[info] Already sent push alert for this breaking story. Skipping duplicate.")
        return

    msg = f"{top.get('summary', '')} {top.get('why_it_matters', '')}".strip()

    # Primary: Built-in Native Web Push (no ntfy app required)
    sent = send_native_web_push(f"CLIPPERS BREAKING: {headline[:85]}", msg[:240], APP_URL, "clippers-breaking")

    # Optional fallback: ntfy only if Native Web Push isn't configured yet
    if not sent and NTFY_TOPIC:
        ntfy_url = f"https://ntfy.sh/{urllib.parse.quote(NTFY_TOPIC)}"
        req = urllib.request.Request(
            ntfy_url,
            data=msg.encode("utf-8"),
            headers={
                "Title": f"CLIPPERS BREAKING: {headline[:90]}",
                "Priority": "high",
                "Tags": "basketball,rotating_light",
                "Click": APP_URL
            },
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                print(f"[info] Sent ntfy fallback alert! Status: {resp.status}")
                sent = True
        except Exception as e:
            print(f"[warn] Failed to send ntfy fallback alert: {e}")

    if sent:
        os.makedirs(os.path.dirname(ALERT_PATH), exist_ok=True)
        with open(ALERT_PATH, "w", encoding="utf-8") as f:
            json.dump({"last_sig": sig, "headline": headline, "sent_at": datetime.now(timezone.utc).isoformat()}, f, indent=2)


def main():
    pt_now, tz_label = now_pacific()
    print(f"=== Clippers HQ v2 Scanner starting at {pt_now.strftime('%Y-%m-%d %I:%M %p')} {tz_label} ===")

    if TEST_PUSH:
        maybe_send_breaking_alert([])
        return

    raw_news = collect_all_news()
    team_info, upcoming_games, recent_games = fetch_team_and_schedule()
    players = fetch_roster()

    ai_news = enrich_news_with_gemini(raw_news, team_info)

    if ai_news and ai_news.get("articles"):
        articles = ai_news["articles"][:10]
        daily_tldr = ai_news.get("daily_tldr", "")
        potd = ai_news.get("picture_of_the_day") or {}
        trade_buzz = ai_news.get("trade_buzz") or []
        dev_spotlight = ai_news.get("dev_spotlight") or {}
    else:
        articles = [
            {
                "title": a["title"],
                "source": a["source"],
                "published": a["published"] or "Recent",
                "category": "Game Recap",
                "is_breaking": False,
                "summary": a["description"] or "Tap to read the full Clippers story.",
                "why_it_matters": "Latest headline from verified Clippers coverage.",
                "url": a["url"],
                "image_url": a["image_url"]
            }
            for a in raw_news[:8]
        ]
        daily_tldr = "Latest Clippers headlines loaded. Check Gemini API key in GitHub Secrets for full AI summaries."
        potd = {}
        trade_buzz = []
        dev_spotlight = {"player": "Clippers Young Core", "summary": "Live stats updated from ESPN."}

    if not potd.get("image_url"):
        for a in raw_news:
            if a.get("image_url"):
                potd = {
                    "image_url": a["image_url"],
                    "caption": a["title"],
                    "source": a["source"],
                    "article_url": a["url"]
                }
                break
    if not potd.get("image_url"):
        potd = {
            "image_url": "https://a.espncdn.com/i/teamlogos/nba/500/lac.png",
            "caption": "LA Clippers — Intuit Dome Watch",
            "source": "ESPN",
            "article_url": "https://www.espn.com/nba/team/_/name/lac/la-clippers"
        }

    headlines = [a.get("title", "") for a in articles]
    enrich_players_with_gemini(players, headlines)

    output = {
        "last_updated_pt": pt_now.strftime(f"%b %d, %Y • %I:%M %p {tz_label}").replace(" 0", " "),
        "last_updated_iso": pt_now.isoformat(),
        "team": team_info,
        "daily_tldr": daily_tldr,
        "picture_of_the_day": potd,
        "articles": articles,
        "trade_buzz": trade_buzz,
        "dev_spotlight": dev_spotlight,
        "players": players,
        "upcoming_games": upcoming_games,
        "recent_games": recent_games,
        "key_dates": KEY_DATES
    }

    os.makedirs(os.path.dirname(DATA_PATH), exist_ok=True)
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)
    print(f"[info] Saved {DATA_PATH} successfully.")

    maybe_send_breaking_alert(articles)
    print("=== Clippers HQ v2 Scanner complete ===")


if __name__ == "__main__":
    main()
