#!/usr/bin/env python3
"""
Live Cricket Scraper (WherestheMatch + TVSports.in + ONTVSports + Team/League Whitelist)
Sources:
  1. https://www.wheresthematch.com/live-cricket-on-tv/ (Europe/London -> Asia/Dhaka)
  2. https://www.tvsports.in/sport/cricket (Asia/Dhaka)
  3. https://ontvsports.com/cricket/ (Asia/Dhaka, clicks Info modal for full broadcasters)
Output: cricket_schedule_bd.json
"""

import asyncio
import json
import re
from datetime import datetime, timedelta
import pytz
from playwright.async_api import async_playwright

# ==================== CONFIGURATION ====================
WHERESTHEMATCH_URL = "https://www.wheresthematch.com/live-cricket-on-tv/"
TVSPORTS_CRICKET_URL = "https://www.tvsports.in/sport/cricket"
ONTVSPORTS_CRICKET_URL = "https://ontvsports.com/cricket/"

ENABLE_WHERESTHEMATCH = True
ENABLE_TVSPORTS_IN = True
ENABLE_ONTVSPORTS = True

UK_TZ = pytz.timezone("Europe/London")
BANGLADESH_TZ = pytz.timezone("Asia/Dhaka")

# Leave empty [] to allow ALL teams / leagues
ALLOWED_TEAMS = []
ALLOWED_LEAGUES = []

# Set False if you want Women's / U19 / A-team cricket included
EXCLUDE_WOMEN_AND_YOUTH = True

TIME_RANGE_HOURS_BEFORE = 6
TIME_RANGE_HOURS_AFTER = 2160
PRE_MATCH_EARLY_MINUTES = 30
OUTPUT_FILE = "cricket_schedule_bd.json"

# Where's the Match is treated as source priority 1 for canonical League & Matchup
SOURCE_PRIORITY = {
    "wheresthematch": 1,
    "ontvsports": 2,
    "tvsports": 3,
}

MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

TEAM_ALIASES = {
    "ind": "india",
    "aus": "australia",
    "eng": "england",
    "sa": "south africa",
    "rsa": "south africa",
    "nz": "new zealand",
    "pak": "pakistan",
    "sl": "sri lanka",
    "ban": "bangladesh",
    "wi": "west indies",
    "afg": "afghanistan",
    "ire": "ireland",
    "zim": "zimbabwe",
}

BAD_TEAM_TOKENS = {
    "big bash league", "bbl", "super smash", "vijay hazare trophy",
    "test match cricket", "cricket", "one day international", "t20",
    "t20 international", "odi", "test", "live", "upcoming",
}

TV_NOISE_RE = re.compile(
    r"^(?:info|h2h|vs\.?|v|live|upcoming|\+\d+|tv channels.*|start time.*|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+\d{1,2}$|"
    r"\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*$|"
    r"\d{1,2}:\d{2}(?:\s*(?:am|pm))?$|our prediction.*|read why.*|locked before kick-off.*|"
    r"draw\s*\d*%?|\d+\s*%|tv schedule|show previous events|latest sports news|t\.?b\.?c\.?)$",
    re.IGNORECASE,
)


# ==================== HELPERS ====================
def clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def is_women_or_youth_cricket(matchup: str, league: str) -> bool:
    if not EXCLUDE_WOMEN_AND_YOUTH:
        return False
    blob = f"{matchup} {league}".lower()
    return bool(re.search(r"\b(women|women'?s|u19|under-?19|a\s+team|academy)\b", blob))


def is_test_match(league: str, extra_text: str = "") -> bool:
    blob = f"{league} {extra_text}".lower()
    return bool(re.search(r"\b(test|ashes|ranji|sheffield|county)\b", blob))


def canonical_team_token(name: str) -> str:
    s = clean_space(name).lower()
    s = re.sub(r"\b(xi|women'?s|a|u19|cricket|team)\b", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    if s in TEAM_ALIASES:
        return TEAM_ALIASES[s]
    return re.sub(r"\s+", "", s)


def normalize_matchup(fixture_text: str) -> str:
    text = clean_space(fixture_text)
    text = re.sub(r"\s+vs\.?\s+", " vs ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+v\s+", " vs ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+-\s+", " vs ", text)
    return text.strip(" -.")


def is_valid_matchup(matchup: str) -> bool:
    parts = [clean_space(p).lower() for p in re.split(r"\s+vs\s+", matchup or "", flags=re.IGNORECASE)]
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return False
    if parts[0] == parts[1]:
        return False
    if parts[0] in BAD_TEAM_TOKENS or parts[1] in BAD_TEAM_TOKENS:
        return False
    return True


def canonical_match_key(bd_kickoff_dt: datetime, matchup: str) -> tuple:
    norm = normalize_matchup(matchup)
    parts = [
        canonical_team_token(p)
        for p in re.split(r"\s+vs\s+", norm, flags=re.IGNORECASE)
        if p.strip()
    ]
    if len(parts) >= 2:
        teams_sig = tuple(sorted(parts[:2]))
    else:
        teams_sig = (canonical_team_token(norm),)
    bucket_minutes = int(bd_kickoff_dt.timestamp() // 60) // 45
    return (bucket_minutes, teams_sig)


def is_team_allowed(matchup: str) -> bool:
    if not ALLOWED_TEAMS:
        return True
    allowed_lower = [t.strip().lower() for t in ALLOWED_TEAMS if t.strip()]
    if not allowed_lower:
        return True

    teams = [part.strip().lower() for part in re.split(r"\s+vs\s+", matchup, flags=re.IGNORECASE)]
    for team in teams:
        for allowed in allowed_lower:
            if team == allowed or re.search(rf"\b{re.escape(allowed)}\b", team):
                return True
    return False


def is_league_allowed(league: str) -> bool:
    if not ALLOWED_LEAGUES:
        return True
    allowed_lower = [l.strip().lower() for l in ALLOWED_LEAGUES if l.strip()]
    if not allowed_lower:
        return True

    league_low = clean_space(league).lower()
    return any(allowed in league_low for allowed in allowed_lower)


def normalize_channel_name(raw: str) -> str | None:
    s = clean_space(raw)
    s = re.sub(r"(\s*\([^)]+\))\1+", r"\1", s)
    if not s or len(s) > 55 or TV_NOISE_RE.match(s):
        return None
    if "tv channels and start time" in s.lower():
        return None

    low = s.lower()
    tnt_num = re.search(r"\btnt\s*sports?\s*(\d{1,2})\b", low)
    if tnt_num:
        return f"TNT Sports {tnt_num.group(1)}"
    if "tnt sports" in low:
        return "TNT Sports"
    if "sky sports cricket" in low:
        return "Sky Sports Cricket"
    if "sky sports main event" in low:
        return "Sky Sports Main Event"
    if "sky sports+" in low:
        return "Sky Sports+"
    if "hbo max" in low or low == "hbomax":
        return "HBO Max"
    if "willow" in low:
        return "Willow Cricket"
    if "sony ten" in low or "sony sports" in low:
        return "Sony Sports"
    if "star sports" in low:
        return "Star Sports"
    if "eurosport" in low and ("india" in low or low == "eurosport india"):
        return "Eurosport (India)"
    return s


def sanitize_services(services: list[str], matchup: str) -> list[str]:
    team_tokens = {
        clean_space(t).lower()
        for t in re.split(r"\s+(?:vs?\.?|-)\s+", matchup or "", flags=re.IGNORECASE)
        if clean_space(t)
    }
    cleaned = []
    seen = set()
    for raw in services or []:
        ch = normalize_channel_name(str(raw))
        if not ch:
            continue
        low = ch.lower()
        if low in team_tokens:
            continue
        if low not in seen:
            seen.add(low)
            cleaned.append(ch)
    return cleaned


def get_duration_hours(league: str) -> int:
    low = (league or "").lower()
    if any(k in low for k in ("one day", "odi", "50 over", "world cup", "champions trophy")):
        return 8
    if "test" in low or "ashes" in low or "county" in low or "sheffield" in low:
        return 8
    return 4


def parse_uk_date(date_text: str, ref_uk_date):
    if not date_text:
        return None
    cleaned = re.sub(r"\bToday\b", "", date_text, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"\b(\d{1,2})(st|nd|rd|th)\b", r"\1", cleaned, flags=re.IGNORECASE)

    for fmt in ("%a %d %B %Y", "%d %B %Y", "%a %d %b %Y", "%d %b %Y"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue

    no_year = re.sub(r"\s+\d{4}$", "", cleaned).strip()
    for fmt in ("%a %d %B", "%d %B", "%a %d %b", "%d %b"):
        try:
            return datetime.strptime(no_year, fmt).replace(year=ref_uk_date.year).date()
        except ValueError:
            continue

    return None


def parse_month_day_date(date_text: str, ref_bd_date):
    s = clean_space(date_text).lower()
    if not s:
        return None

    m = re.search(r"\b([a-z]{3,9})\s+(\d{1,2})\b", s)
    if m:
        month_num = MONTH_MAP.get(m.group(1))
        day_num = int(m.group(2))
    else:
        m2 = re.search(r"\b(\d{1,2})\s+([a-z]{3,9})\b", s)
        if not m2:
            return None
        day_num = int(m2.group(1))
        month_num = MONTH_MAP.get(m2.group(2))

    if not month_num:
        return None

    year = ref_bd_date.year
    if ref_bd_date.month == 12 and month_num == 1:
        year += 1
    elif ref_bd_date.month == 1 and month_num == 12:
        year -= 1

    try:
        return datetime(year, month_num, day_num).date()
    except ValueError:
        return None


def parse_time_24h_or_12h(time_text: str):
    if not time_text:
        return None
    t = time_text.strip().upper()
    m = re.search(r"\b(\d{1,2}):(\d{2})\s*(AM|PM)?\b", t)
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2))
    meridiem = m.group(3)

    if meridiem == "PM" and hour != 12:
        hour += 12
    elif meridiem == "AM" and hour == 12:
        hour = 0

    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


def classify_match_window(
    bd_kickoff_dt: datetime,
    league: str,
    ref_bd_now: datetime,
    is_marked_live: bool = False,
    is_marked_past: bool = False,
) -> tuple[bool, datetime]:
    """
    Returns (keep_match, effective_bd_kickoff_dt).
    Properly distinguishes today, tomorrow, ongoing multi-day Tests, and past matches.
    """
    if is_marked_past:
        return False, bd_kickoff_dt

    today_bd = ref_bd_now.date()
    duration_hours = get_duration_hours(league)
    bd_end_dt = bd_kickoff_dt + timedelta(hours=duration_hours)

    # 1. Ongoing multi-day Test match showing an earlier start date (e.g., Dec 26 on Dec 29)
    days_since_start = (today_bd - bd_kickoff_dt.date()).days
    if is_test_match(league) and 0 < days_since_start <= 4:
        if is_marked_live:
            rolled_dt = BANGLADESH_TZ.localize(
                datetime(
                    today_bd.year,
                    today_bd.month,
                    today_bd.day,
                    bd_kickoff_dt.hour,
                    bd_kickoff_dt.minute,
                )
            )
            return True, rolled_dt
        return False, bd_kickoff_dt

    # 2. Explicitly past match (already finished before now)
    if not is_marked_live and bd_end_dt < ref_bd_now:
        return False, bd_kickoff_dt

    # 3. Normal today / tomorrow / upcoming window check
    window_start = ref_bd_now - timedelta(hours=TIME_RANGE_HOURS_BEFORE)
    if TIME_RANGE_HOURS_AFTER is None:
        return bd_kickoff_dt >= window_start, bd_kickoff_dt
    window_end = ref_bd_now + timedelta(hours=TIME_RANGE_HOURS_AFTER)
    return window_start <= bd_kickoff_dt <= window_end, bd_kickoff_dt


def add_record_to_map(
    unique_matches: dict,
    bd_kickoff_dt: datetime,
    matchup: str,
    league: str,
    services: list[str],
    ref_bd_now: datetime,
    source: str,
    league_lookup: dict[tuple, str],
    is_marked_live: bool = False,
    is_marked_past: bool = False,
):
    norm_matchup = normalize_matchup(matchup)
    raw_league = clean_space(league) or "Cricket"

    if not norm_matchup or not is_valid_matchup(norm_matchup):
        return
    if is_women_or_youth_cricket(norm_matchup, raw_league):
        return
    if not is_team_allowed(norm_matchup):
        return

    keep, effective_kickoff_dt = classify_match_window(
        bd_kickoff_dt=bd_kickoff_dt,
        league=raw_league,
        ref_bd_now=ref_bd_now,
        is_marked_live=is_marked_live,
        is_marked_past=is_marked_past,
    )
    if not keep:
        return

    match_key = canonical_match_key(effective_kickoff_dt, norm_matchup)
    prio = SOURCE_PRIORITY.get(source, 99)

    if source == "wheresthematch":
        league_lookup[match_key] = raw_league

    effective_league = league_lookup.get(match_key) or raw_league
    if not is_league_allowed(effective_league):
        return

    duration_hours = get_duration_hours(effective_league)
    bd_start_dt = effective_kickoff_dt - timedelta(minutes=PRE_MATCH_EARLY_MINUTES)
    bd_end_dt = effective_kickoff_dt + timedelta(hours=duration_hours)

    clean_services = sanitize_services(services, norm_matchup)

    if match_key not in unique_matches:
        unique_matches[match_key] = {
            "_prio": prio,
            "Date": bd_start_dt.strftime("%Y-%m-%d"),
            "Start_Time": bd_start_dt.strftime("%H:%M"),
            "End_Time": bd_end_dt.strftime("%H:%M"),
            "League": effective_league,
            "Matchup": norm_matchup,
            "Services": clean_services,
        }
    else:
        entry = unique_matches[match_key]
        if prio < entry["_prio"]:
            entry["_prio"] = prio
            entry["League"] = effective_league
            entry["Matchup"] = norm_matchup
        existing = {x.lower() for x in entry["Services"]}
        for sc in clean_services:
            if sc.lower() not in existing:
                existing.add(sc.lower())
                entry["Services"].append(sc)


# ==================== DOM EXTRACTORS ====================
WHERESTHEMATCH_EXTRACT_JS = r"""
() => {
    const results = [];
    const rows = Array.from(document.querySelectorAll('table tr, [class*="fixture"], [class*="Fixture"], tr'));

    for (const row of rows) {
        const text = (row.innerText || '').trim();
        if (!text) continue;
        if (/get sky sports|watch live!|download the wheresthematch/i.test(text) && !/\d{1,2}:\d{2}/.test(text)) continue;

        const timeMatch = text.match(/\b(\d{1,2}:\d{2}(?:\s*(?:AM|PM))?)\b/i);
        if (!timeMatch) continue;

        let matchup = '';
        const vMatch = text.match(/([A-Za-z][A-Za-z\s\.\'-]{1,40}?)\s+(?:v|vs)\s+([A-Za-z][A-Za-z\s\.\'-]{1,40}?)(?=\s+(?:One Day|Twenty20|ODI|T20|Test|International|Women's|Today|Mon|Tue|Wed|Thu|Fri|Sat|Sun|\d{1,2}(?:st|nd|rd|th)|\d{1,2}:\d{2})|\n|$)/i);
        if (vMatch) matchup = `${vMatch[1].trim()} vs ${vMatch[2].trim()}`;

        const dateMatch = text.match(/(?:Today\s+)?(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+\d{1,2}(?:st|nd|rd|th)\s+[A-Za-z]+\s+\d{4}/i)
            || text.match(/\d{1,2}(?:st|nd|rd|th)\s+[A-Za-z]+\s+\d{4}/i);
        if (!matchup || !dateMatch) continue;

        let league = 'Cricket';
        for (const img of row.querySelectorAll('img')) {
            const alt = (img.getAttribute('alt') || '').trim();
            if (/-\s*live cricket$/i.test(alt)) {
                league = alt.replace(/\s*-\s*live cricket$/i, '').trim();
                break;
            }
        }

        const channels = [];
        const seen = new Set();
        for (const img of row.querySelectorAll('img')) {
            const alt = (img.getAttribute('alt') || '').trim();
            const title = (img.getAttribute('title') || '').trim();
            const val = alt || title;
            if (val && !/-\s*live cricket$/i.test(val) && !seen.has(val.toLowerCase())) {
                seen.add(val.toLowerCase());
                channels.push(val);
            }
        }

        results.push({
            matchup,
            date_raw: dateMatch[0],
            time_raw: timeMatch[1],
            league,
            services: channels,
            is_live: /\blive\b/i.test(text),
            is_past: /\b(final|finished|won by|result)\b/i.test(text),
        });
    }
    return results;
}
"""

TVSPORTS_EXTRACT_JS = r"""
() => {
    const results = [];
    const monthRe = /\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{1,2}\b|\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\b/i;
    const timeRe = /\b\d{1,2}:\d{2}(?:\s*(?:AM|PM))?\b/i;
    const containers = Array.from(document.querySelectorAll('[class*="Fixture"], [class*="fixture"], [class*="Event"], [class*="event"], [class*="Match"], [class*="match"], tr, li'));

    for (const el of containers) {
        const text = (el.innerText || '').trim();
        if (!text || text.length > 900) continue;
        const timeMatch = text.match(timeRe);
        if (!timeMatch) continue;
        const dateMatch = text.match(monthRe);
        const lines = text.split('\n').map(l => l.replace(/\s+/g, ' ').trim()).filter(Boolean);

        let matchup = '';
        let league = 'Cricket';
        for (let i = 0; i < lines.length; i++) {
            const line = lines[i];
            if (/^vs\.?$/i.test(line) && i > 0 && i + 1 < lines.length) {
                matchup = `${lines[i - 1]} vs ${lines[i + 1]}`;
                if (i + 2 < lines.length && lines[i + 2].length <= 75 && !timeRe.test(lines[i + 2])) league = lines[i + 2];
                break;
            }
            if (/\s+vs\.?\s+/i.test(line) || (/\s+-\s+/.test(line) && !monthRe.test(line) && !timeRe.test(line))) {
                matchup = line.replace(/\s+vs\.?\s+/i, ' vs ').replace(/\s+-\s+/, ' vs ').trim();
                if (i + 1 < lines.length && lines[i + 1].length <= 75 && !timeRe.test(lines[i + 1])) league = lines[i + 1];
                break;
            }
        }
        if (!matchup) continue;

        const matchLower = matchup.toLowerCase();
        const leagueLower = league.toLowerCase();
        const services = [];
        const seen = new Set();

        const chips = el.querySelectorAll('[class*="channel"], [class*="Channel"], [class*="broadcaster"], [class*="Broadcaster"], [class*="badge"], [class*="pill"], [class*="tag"]');
        for (const chip of chips) {
            const val = (chip.innerText || chip.getAttribute('alt') || '').replace(/\s+/g, ' ').trim();
            const low = val.toLowerCase();
            if (
                !val || val.length > 40 || low === matchLower || low === leagueLower ||
                monthRe.test(val) || timeRe.test(val) || /tv channels and start time/i.test(val)
            ) continue;
            if (!seen.has(low)) {
                seen.add(low);
                services.push(val);
            }
        }
        results.push({
            matchup,
            date_raw: dateMatch ? dateMatch[0] : '',
            time_raw: timeMatch[0],
            league,
            services,
            is_live: /\blive\b/i.test(text),
            is_past: /\b(final|finished|won by|result)\b/i.test(text),
        });
    }
    return results;
}
"""

ONTVSPORTS_EXTRACT_CARDS_JS = r"""
() => {
    const allEls = Array.from(document.querySelectorAll('div, article, section, li'));
    const cards = allEls.filter(el => {
        const txt = (el.innerText || '').trim();
        if (!txt || txt.length > 1800) return false;
        const hasInfo = Array.from(el.querySelectorAll('button, a')).some(b => /\binfo\b/i.test((b.innerText || '').trim()));
        const hasTime = /\b\d{1,2}:\d{2}\s*(?:AM|PM)\b/i.test(txt);
        const hasStatusOrDate = /\b(?:LIVE|UPCOMING|(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),?\s*[A-Za-z]{3}\s+\d{1,2})\b/i.test(txt);
        return hasInfo && hasTime && hasStatusOrDate;
    });

    const leafCards = cards.filter(card => !cards.some(other => other !== card && card.contains(other)));

    return leafCards.map((card, idx) => {
        card.setAttribute('data-ontv-idx', String(idx));
        const txt = (card.innerText || '').trim();
        const lines = txt.split('\n').map(l => l.replace(/\s+/g, ' ').trim()).filter(Boolean);

        const dateMatch = txt.match(/\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),?\s*([A-Za-z]{3}\s+\d{1,2})\b/i);
        const timeMatch = txt.match(/\b(\d{1,2}:\d{2}\s*(?:AM|PM))\b/i);

        let league = 'Cricket';
        const cricketIdx = lines.findIndex(l => /^cricket$/i.test(l));
        if (cricketIdx !== -1 && cricketIdx + 1 < lines.length) {
            league = lines[cricketIdx + 1];
        }

        const teamImgs = Array.from(card.querySelectorAll('img')).filter(img => {
            const alt = (img.getAttribute('alt') || '').trim();
            return alt && alt.length <= 35 && !/logo|tv|channel|prediction|flag/i.test(alt);
        });
        let teams = teamImgs.map(img => img.getAttribute('alt').trim());

        if (teams.length < 2) {
            const candidates = lines.filter(l =>
                !/^(live|upcoming|cricket|vs|h2h|info|our prediction|read why|locked before kick-off)/i.test(l) &&
                !/\d{1,2}:\d{2}|%|in \d+[hm]|test|odi|t20|match|^\+\d+$|league|trophy|smash|tour of/i.test(l) &&
                l.length >= 3 && l.length <= 35
            );
            teams = candidates.slice(0, 2);
        }

        const matchup = teams.length >= 2 ? `${teams[0]} vs ${teams[1]}` : (teams[0] || '');
        const frontChannels = [];
        for (const l of lines) {
            if (/^\+\d+$/.test(l) || /^(info|h2h|vs)$/i.test(l)) continue;
            if (/fox cricket|fox sports|bein sports|eurosport|supersport|sky sports|tnt sports|willow|sony|star sports/i.test(l)) {
                frontChannels.push(l);
            }
        }

        return {
            idx,
            matchup,
            date_raw: dateMatch ? dateMatch[1] : '',
            time_raw: timeMatch ? timeMatch[1] : '',
            league,
            front_channels: frontChannels,
            is_live: /\bLIVE\b/.test(txt),
            is_past: /\b(FINAL|FINISHED|RESULT|WON BY)\b/i.test(txt),
        };
    });
}
"""

ONTVSPORTS_READ_MODAL_JS = r"""
() => {
    const channels = [];
    const dialogs = Array.from(document.querySelectorAll('[role="dialog"], .modal, [class*="modal" i], [class*="drawer" i], [class*="sheet" i]'));
    const target = dialogs.reverse().find(d => (d.innerText || '').trim().length > 20) || document.body;

    for (const row of target.querySelectorAll('tr, li, [class*="row" i], [class*="item" i]')) {
        const cells = Array.from(row.querySelectorAll('td, th, span, div, a, button')).filter(el => el.children.length === 0);
        if (cells.length >= 1) {
            const first = (cells[0].innerText || '').replace(/\s+/g, ' ').trim();
            if (first && first.length >= 2 && first.length <= 50) {
                channels.push(first);
            }
        }
    }
    return channels;
}
"""


async def scrape_ontvsports(page):
    items = []
    resp = await page.goto(ONTVSPORTS_CRICKET_URL, wait_until="domcontentloaded", timeout=60000)
    status = resp.status if resp else None
    await page.wait_for_timeout(3000)

    await page.evaluate("window.scrollTo(0, document.body.scrollHeight * 0.6)")
    await page.wait_for_timeout(1000)
    await page.evaluate("window.scrollTo(0, 0)")
    await page.wait_for_timeout(500)

    title = await page.title()
    cards = await page.evaluate(ONTVSPORTS_EXTRACT_CARDS_JS)
    print(f"ℹ️ ONTVSports status={status}, title={title!r}, raw_cards={len(cards)}")

    for card in cards:
        if not card.get("matchup"):
            continue
        idx = card["idx"]
        modal_channels = []
        try:
            btn = page.locator(f'[data-ontv-idx="{idx}"] button, [data-ontv-idx="{idx}"] a').filter(
                has_text=re.compile(r"\binfo\b", re.IGNORECASE)
            ).first
            if await btn.count() > 0:
                await btn.scroll_into_view_if_needed(timeout=4000)
                await btn.click(timeout=5000)
                await page.wait_for_timeout(600)
                modal_channels = await page.evaluate(ONTVSPORTS_READ_MODAL_JS)
                await page.keyboard.press("Escape")
                await page.wait_for_timeout(250)
        except Exception:
            pass

        merged_services = list(dict.fromkeys((modal_channels or []) + (card.get("front_channels") or [])))
        items.append({
            "matchup": card["matchup"],
            "date_raw": card.get("date_raw", ""),
            "time_raw": card.get("time_raw", ""),
            "league": card.get("league", "Cricket"),
            "services": merged_services,
            "is_live": card.get("is_live", False),
            "is_past": card.get("is_past", False),
        })
    return items


# ==================== SCRAPER RUNNER ====================
async def scrape_cricket_all():
    ref_bd_now = datetime.now(BANGLADESH_TZ)
    ref_uk_now = ref_bd_now.astimezone(UK_TZ)

    print("🏏 Starting Live Cricket Scraper...")
    print(f"🕒 BD Now: {ref_bd_now.strftime('%Y-%m-%d %H:%M:%S')} | UK Now: {ref_uk_now.strftime('%Y-%m-%d %H:%M:%S')}")

    wheresthematch_items = []
    tvsports_items = []
    ontvsports_items = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu"])

        if ENABLE_WHERESTHEMATCH:
            uk_context = await browser.new_context(
                locale="en-GB",
                timezone_id="Europe/London",
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36",
            )
            uk_page = await uk_context.new_page()
            uk_page.set_default_timeout(60000)
            try:
                await uk_page.goto(WHERESTHEMATCH_URL, wait_until="domcontentloaded", timeout=60000)
                await uk_page.wait_for_timeout(2500)
                wheresthematch_items = await uk_page.evaluate(WHERESTHEMATCH_EXTRACT_JS)
            except Exception as e:
                print(f"⚠️ WherestheMatch scrape error: {e}")
            finally:
                await uk_context.close()

        bd_context = await browser.new_context(
            locale="en-US",
            timezone_id="Asia/Dhaka",
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36",
        )

        if ENABLE_TVSPORTS_IN:
            bd_page = await bd_context.new_page()
            bd_page.set_default_timeout(60000)
            try:
                await bd_page.goto(TVSPORTS_CRICKET_URL, wait_until="domcontentloaded", timeout=60000)
                await bd_page.wait_for_timeout(2500)
                tvsports_items = await bd_page.evaluate(TVSPORTS_EXTRACT_JS)
            except Exception as e:
                print(f"⚠️ TVSports.in scrape error: {e}")
            finally:
                await bd_page.close()

        if ENABLE_ONTVSPORTS:
            ontv_page = await bd_context.new_page()
            ontv_page.set_default_timeout(60000)
            try:
                ontvsports_items = await scrape_ontvsports(ontv_page)
            except Exception as e:
                print(f"⚠️ ONTVSports scrape error: {e}")
            finally:
                await ontv_page.close()

        await bd_context.close()
        await browser.close()

    unique_matches = {}
    league_lookup = {}

    # Pass 1: Where's the Match first so canonical League names are established
    for item in wheresthematch_items:
        uk_date = parse_uk_date(item.get("date_raw", ""), ref_uk_now.date())
        parsed_hm = parse_time_24h_or_12h(item.get("time_raw", ""))
        if not uk_date or not parsed_hm:
            continue
        hour, minute = parsed_hm
        uk_dt = UK_TZ.localize(datetime(uk_date.year, uk_date.month, uk_date.day, hour, minute))
        add_record_to_map(
            unique_matches,
            uk_dt.astimezone(BANGLADESH_TZ),
            item.get("matchup", ""),
            item.get("league", "Cricket"),
            item.get("services", []),
            ref_bd_now,
            "wheresthematch",
            league_lookup,
            is_marked_live=item.get("is_live", False),
            is_marked_past=item.get("is_past", False),
        )

    # Pass 2: ONTVSports (with Info modal broadcasters + ongoing Test rollover)
    for item in ontvsports_items:
        parsed_hm = parse_time_24h_or_12h(item.get("time_raw", ""))
        if not parsed_hm:
            continue
        bd_date = parse_month_day_date(item.get("date_raw", ""), ref_bd_now.date()) or ref_bd_now.date()
        hour, minute = parsed_hm
        bd_kickoff_dt = BANGLADESH_TZ.localize(
            datetime(bd_date.year, bd_date.month, bd_date.day, hour, minute)
        )
        add_record_to_map(
            unique_matches,
            bd_kickoff_dt,
            item.get("matchup", ""),
            item.get("league", "Cricket"),
            item.get("services", []),
            ref_bd_now,
            "ontvsports",
            league_lookup,
            is_marked_live=item.get("is_live", False),
            is_marked_past=item.get("is_past", False),
        )

    # Pass 3: TVSports.in
    for item in tvsports_items:
        parsed_hm = parse_time_24h_or_12h(item.get("time_raw", ""))
        if not parsed_hm:
            continue
        bd_date = parse_month_day_date(item.get("date_raw", ""), ref_bd_now.date()) or ref_bd_now.date()
        hour, minute = parsed_hm
        bd_kickoff_dt = BANGLADESH_TZ.localize(
            datetime(bd_date.year, bd_date.month, bd_date.day, hour, minute)
        )
        add_record_to_map(
            unique_matches,
            bd_kickoff_dt,
            item.get("matchup", ""),
            item.get("league", "Cricket"),
            item.get("services", []),
            ref_bd_now,
            "tvsports",
            league_lookup,
            is_marked_live=item.get("is_live", False),
            is_marked_past=item.get("is_past", False),
        )

    final_list = []
    for entry in sorted(unique_matches.values(), key=lambda x: (x["Date"], x["Start_Time"])):
        entry.pop("_prio", None)
        final_list.append(entry)

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(final_list, f, indent=2, ensure_ascii=False)

    print(
        f"✅ Saved {len(final_list)} cricket matches (BD Time) to {OUTPUT_FILE} "
        f"[WherestheMatch: {len(wheresthematch_items)}, ONTVSports: {len(ontvsports_items)}, TVSports.in: {len(tvsports_items)}]"
    )


if __name__ == "__main__":
    asyncio.run(scrape_cricket_all())
