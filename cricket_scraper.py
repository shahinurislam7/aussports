#!/usr/bin/env python3
"""
Live Cricket Scraper (WherestheMatch + TVSports.in + Stateful JSON Persistence)
Sources:
  1. https://www.wheresthematch.com/live-cricket-on-tv/ (Europe/London -> Asia/Dhaka)
  2. https://www.tvsports.in/sport/cricket (Asia/Dhaka)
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

ENABLE_WHERESTHEMATCH = True
ENABLE_TVSPORTS_IN = True

UK_TZ = pytz.timezone("Europe/London")
BANGLADESH_TZ = pytz.timezone("Asia/Dhaka")

# Leave empty [] to allow ALL teams / leagues
ALLOWED_TEAMS = []
ALLOWED_LEAGUES = [
    "Twenty20 International",
    "Women's T20",
    "Test Match Cricket",
    "Big Bash League",
    "Super Smash",
    "Women's Super Smash",
    "One Day International",
]

TIME_RANGE_HOURS_BEFORE = 6
TIME_RANGE_HOURS_AFTER = 2160
PRE_MATCH_EARLY_MINUTES = 30
OUTPUT_FILE = "cricket_schedule_bd.json"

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


# ==================== HELPERS ====================
def clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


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


def normalize_matchup(fixture_text: str) -> str:
    text = clean_space(fixture_text)
    text = re.sub(r"\s+vs\.?\s+", " vs ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+v\s+", " vs ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+-\s+", " vs ", text)
    return text.strip(" -.")


def is_within_range(bd_dt: datetime, ref_bd_dt: datetime, is_test: bool = False) -> bool:
    before_hours = 24 if is_test else TIME_RANGE_HOURS_BEFORE
    start = ref_bd_dt - timedelta(hours=before_hours)
    if TIME_RANGE_HOURS_AFTER is None:
        return bd_dt >= start
    end = ref_bd_dt + timedelta(hours=TIME_RANGE_HOURS_AFTER)
    return start <= bd_dt <= end


def match_identity_key(matchup: str, date_str: str) -> tuple:
    return (normalize_matchup(matchup).lower(), (date_str or "").strip())


def parse_end_dt_bd(date_str: str, start_time_str: str, end_time_str: str):
    try:
        start_dt = BANGLADESH_TZ.localize(
            datetime.strptime(f"{date_str} {start_time_str}", "%Y-%m-%d %H:%M")
        )
        end_dt = BANGLADESH_TZ.localize(
            datetime.strptime(f"{date_str} {end_time_str}", "%Y-%m-%d %H:%M")
        )
        if end_dt <= start_dt:
            end_dt += timedelta(days=1)
        return start_dt, end_dt
    except Exception:
        return None, None


def load_existing_schedule(path: str) -> list[dict]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return [x for x in data if isinstance(x, dict)]
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"⚠️ Could not load existing {path}: {e}")
    return []


def merge_services(old_services: list[str], new_services: list[str]) -> list[str]:
    merged = []
    seen = set()
    for s in (new_services or []) + (old_services or []):
        sc = clean_space(str(s))
        if sc and sc.lower() not in seen:
            seen.add(sc.lower())
            merged.append(sc)
    return merged


def add_record_to_map(
    unique_matches: dict,
    bd_kickoff_dt: datetime,
    matchup: str,
    league: str,
    services: list[str],
    ref_bd_now: datetime,
):
    norm_matchup = normalize_matchup(matchup)
    clean_league = clean_space(league) or "Cricket"

    if not norm_matchup or not is_team_allowed(norm_matchup):
        return
    if not is_league_allowed(clean_league):
        return

    is_test = "test" in clean_league.lower() or "ashes" in clean_league.lower()
    if not is_within_range(bd_kickoff_dt, ref_bd_now, is_test=is_test):
        return

    duration_hours = get_duration_hours(clean_league)
    bd_start_dt = bd_kickoff_dt - timedelta(minutes=PRE_MATCH_EARLY_MINUTES)
    bd_end_dt = bd_kickoff_dt + timedelta(hours=duration_hours)

    dedup_key = (
        bd_start_dt.strftime("%Y-%m-%d"),
        bd_start_dt.strftime("%H:%M"),
        norm_matchup.lower(),
    )

    clean_services = merge_services([], services)

    if dedup_key not in unique_matches:
        unique_matches[dedup_key] = {
            "Date": bd_start_dt.strftime("%Y-%m-%d"),
            "Start_Time": bd_start_dt.strftime("%H:%M"),
            "End_Time": bd_end_dt.strftime("%H:%M"),
            "League": clean_league,
            "Matchup": norm_matchup,
            "Services": clean_services,
        }
    else:
        unique_matches[dedup_key]["Services"] = merge_services(
            unique_matches[dedup_key]["Services"],
            clean_services,
        )


def include_today_test_session(unique_matches: dict, ref_bd_now: datetime):
    today_str = ref_bd_now.strftime("%Y-%m-%d")
    for entry in list(unique_matches.values()):
        league_low = (entry.get("League") or "").lower()
        if "test" not in league_low and "ashes" not in league_low:
            continue
        if entry["Date"] == today_str:
            continue
        entry_date = datetime.strptime(entry["Date"], "%Y-%m-%d").date()
        if (entry_date - ref_bd_now.date()).days == 1:
            start_hm = tuple(map(int, entry["Start_Time"].split(":")))
            end_hm = tuple(map(int, entry["End_Time"].split(":")))
            today_start = BANGLADESH_TZ.localize(
                datetime(ref_bd_now.year, ref_bd_now.month, ref_bd_now.day, start_hm[0], start_hm[1])
            )
            today_end = BANGLADESH_TZ.localize(
                datetime(ref_bd_now.year, ref_bd_now.month, ref_bd_now.day, end_hm[0], end_hm[1])
            )
            if today_end < today_start:
                today_end += timedelta(days=1)
            if today_start - timedelta(hours=2) <= ref_bd_now <= today_end:
                key = (today_str, entry["Start_Time"], entry["Matchup"].lower())
                if key not in unique_matches:
                    unique_matches[key] = {
                        **entry,
                        "Date": today_str,
                        "Services": list(entry["Services"]),
                    }


def apply_persistence_rules(
    existing_items: list[dict],
    scraped_items: list[dict],
    ref_bd_now: datetime,
) -> list[dict]:
    """
    - Keeps existing matches untouched until End_Time (BD) even if missing from website.
    - Updates Services when website changes/adds channels (keeps old Services if live & empty).
    - After End_Time: removes if missing from website; keeps if still present on website.
    """
    scraped_by_id: dict[tuple, dict] = {}
    scraped_by_matchup: dict[str, dict] = {}
    for item in scraped_items:
        m_norm = normalize_matchup(item.get("Matchup", "")).lower()
        d_str = (item.get("Date") or "").strip()
        if m_norm:
            scraped_by_id[(m_norm, d_str)] = item
            scraped_by_matchup.setdefault(m_norm, item)

    result_by_id: dict[tuple, dict] = {}

    for old in existing_items:
        m_norm = normalize_matchup(old.get("Matchup", "")).lower()
        d_str = (old.get("Date") or "").strip()
        if not m_norm or not is_league_allowed(old.get("League", "")):
            continue

        start_dt, end_dt = parse_end_dt_bd(
            d_str,
            old.get("Start_Time", ""),
            old.get("End_Time", ""),
        )
        is_ongoing = bool(start_dt and end_dt and start_dt <= ref_bd_now <= end_dt)
        is_finished = bool(end_dt and ref_bd_now > end_dt)

        web_match = scraped_by_id.get((m_norm, d_str))
        if web_match is None and is_ongoing:
            web_match = scraped_by_matchup.get(m_norm)

        old_services = merge_services([], old.get("Services") or [])

        if web_match is not None:
            web_services = merge_services([], web_match.get("Services") or [])
            if is_ongoing:
                # Match is live: lock Date/Start_Time/End_Time/League/Matchup, update Services
                updated_services = web_services if web_services else old_services
                updated = {
                    **old,
                    "Services": updated_services,
                }
            elif not is_finished:
                # Upcoming: keep locked timing if already entered, refresh Services if changed
                updated = {
                    **old,
                    "Services": web_services if web_services else old_services,
                }
            else:
                # Past End_Time, still listed on website -> keep & sync Services
                updated = {
                    **old,
                    "Services": web_services if web_services else old_services,
                }
            result_by_id[(m_norm, d_str)] = updated
        else:
            # Not present on website right now
            if not is_finished:
                # Before End_Time (including live match) -> keep untouched
                result_by_id[(m_norm, d_str)] = {
                    **old,
                    "Services": old_services,
                }
            # After End_Time and NOT on website -> drop it

    # Add brand-new matches from website
    for item in scraped_items:
        m_norm = normalize_matchup(item.get("Matchup", "")).lower()
        d_str = (item.get("Date") or "").strip()
        key = (m_norm, d_str)
        if key not in result_by_id:
            result_by_id[key] = {
                "Date": d_str,
                "Start_Time": item.get("Start_Time", ""),
                "End_Time": item.get("End_Time", ""),
                "League": item.get("League", "Cricket"),
                "Matchup": normalize_matchup(item.get("Matchup", "")),
                "Services": merge_services([], item.get("Services") or []),
            }

    return sorted(result_by_id.values(), key=lambda x: (x["Date"], x["Start_Time"]))


# ==================== DOM EXTRACTORS ====================
WHERESTHEMATCH_EXTRACT_JS = r"""
() => {
    const results = [];
    const rows = Array.from(document.querySelectorAll('table tr, [class*="fixture"], [class*="Fixture"], tr'));

    const cleanChannelName = (raw) => {
        if (!raw) return null;
        let s = raw.replace(/\s+/g, ' ').trim();
        if (!s || s.length > 40) return null;

        if (
            /live cricket|tv channels|start time|broadcast on|get sky sports|watch live|download|t\.?b\.?c\.?|^\s*sky\s*$|^\s*tnt\s*$/i.test(s)
        ) {
            return null;
        }

        const low = s.toLowerCase();
        const tntNum = low.match(/tnt\s*sports?\s*(\d{1,2})/);
        if (tntNum) return `TNT Sports ${tntNum[1]}`;
        if (low.includes('tnt sports')) return 'TNT Sports';
        if (low.includes('sky sports cricket')) return 'Sky Sports Cricket';
        if (low.includes('sky sports main event')) return 'Sky Sports Main Event';
        if (low.includes('sky sports+')) return 'Sky Sports+';
        if (low.includes('hbo max') || low === 'hbomax') return 'HBO Max';
        if (low.includes('willow')) return 'Willow Cricket';
        if (low.includes('sony ten') || low.includes('sony sports')) return 'Sony Sports';
        if (low.includes('star sports')) return 'Star Sports';
        if (low.includes('premier sports 1')) return 'Premier Sports 1';
        if (low.includes('premier sports 2')) return 'Premier Sports 2';
        if (low.includes('premier sports')) return 'Premier Sports';

        return s;
    };

    const extractLeague = (row, lines, matchup) => {
        for (const img of row.querySelectorAll('img')) {
            const alt = (img.getAttribute('alt') || '').trim();
            if (/-\s*live cricket$/i.test(alt)) {
                return alt.replace(/\s*-\s*live cricket$/i, '').trim();
            }
        }

        for (const a of row.querySelectorAll('a')) {
            const txt = (a.innerText || '').replace(/\s+/g, ' ').trim();
            if (
                txt &&
                txt.length >= 3 &&
                txt.length <= 60 &&
                !/\bv(?:s)?\b/i.test(txt) &&
                !/^\d{1,2}:\d{2}/.test(txt) &&
                !/get sky|watch live|download/i.test(txt)
            ) {
                return txt;
            }
        }

        for (const line of lines) {
            if (line === matchup || line.length > 60) continue;
            if (/(one day|twenty20|t20|test|big bash|premier league|super smash|ashes|world cup|champions trophy|hundred|tri-series|series)/i.test(line)) {
                return line;
            }
        }

        return 'Cricket';
    };

    for (const row of rows) {
        const text = (row.innerText || '').trim();
        if (!text) continue;

        if (/get sky sports|watch live!|download the wheresthematch/i.test(text) && !/\d{1,2}:\d{2}/.test(text)) {
            continue;
        }

        const timeMatch = text.match(/\b(\d{1,2}:\d{2}(?:\s*(?:AM|PM))?)\b/i);
        if (!timeMatch) continue;

        let matchup = '';
        const vMatch = text.match(/([A-Za-z][A-Za-z\s\.\'-]{1,40}?)\s+(?:v|vs)\s+([A-Za-z][A-Za-z\s\.\'-]{1,40}?)(?=\s+(?:One Day|Twenty20|ODI|T20|Test|International|Women's|Today|Mon|Tue|Wed|Thu|Fri|Sat|Sun|\d{1,2}(?:st|nd|rd|th)|\d{1,2}:\d{2})|\n|$)/i);
        if (vMatch) {
            matchup = `${vMatch[1].trim()} vs ${vMatch[2].trim()}`;
        }

        const dateMatch = text.match(/(?:Today\s+)?(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+\d{1,2}(?:st|nd|rd|th)\s+[A-Za-z]+\s+\d{4}/i)
            || text.match(/\d{1,2}(?:st|nd|rd|th)\s+[A-Za-z]+\s+\d{4}/i);

        if (!matchup || !dateMatch) continue;

        const lines = text.split('\n').map(l => l.trim()).filter(Boolean);
        const league = extractLeague(row, lines, matchup);

        const channels = [];
        const seen = new Set();
        const addChannel = (rawName) => {
            const norm = cleanChannelName(rawName);
            if (!norm) return;
            const key = norm.toLowerCase();
            if (!seen.has(key)) {
                seen.add(key);
                channels.push(norm);
            }
        };

        for (const img of row.querySelectorAll('img')) {
            const alt = (img.getAttribute('alt') || '').trim();
            const title = (img.getAttribute('title') || '').trim();
            const src = (img.getAttribute('src') || '').toLowerCase();

            if (/-\s*live cricket$/i.test(alt) || /-\s*live cricket$/i.test(title)) {
                continue;
            }

            if (alt || title) {
                addChannel(alt || title);
            }
            if (src) {
                const srcTnt = src.match(/tnt[^a-z0-9]?(\d{1,2})/i);
                if (srcTnt) addChannel(`TNT Sports ${srcTnt[1]}`);
                else if (src.includes('tnt')) addChannel('TNT Sports');
                if (src.includes('sky') && src.includes('cricket')) addChannel('Sky Sports Cricket');
                if (src.includes('hbo')) addChannel('HBO Max');
            }
        }

        for (const line of lines) {
            if (line.length <= 35 && /tnt sports|sky sports|hbo\s?max|willow|sony|star sports|premier sports/i.test(line)) {
                addChannel(line);
            }
        }

        results.push({
            matchup,
            date_raw: dateMatch[0],
            time_raw: timeMatch[1],
            league,
            services: channels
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

    const ignoreChannel = (s) => {
        const low = s.toLowerCase();
        return (
            !s ||
            s.length > 45 ||
            /tv schedule|show previous events|what cricket events are on tv\?|latest sports news|vs\.?$/i.test(low) ||
            /^(dec|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov)\s+\d{1,2}$/i.test(low) ||
            /^\d{1,2}:\d{2}(\s*(am|pm))?$/i.test(low)
        );
    };

    const containers = Array.from(
        document.querySelectorAll('[class*="Fixture"], [class*="fixture"], [class*="Event"], [class*="event"], [class*="Match"], [class*="match"], tr, li')
    );

    for (const el of containers) {
        const text = (el.innerText || '').trim();
        if (!text || text.length > 900) continue;

        const timeMatch = text.match(timeRe);
        if (!timeMatch) continue;

        const dateMatch = text.match(monthRe);
        const lines = text
            .split('\n')
            .map(l => l.replace(/\s+/g, ' ').trim())
            .filter(Boolean);

        let matchup = '';
        let league = 'Cricket';

        for (let i = 0; i < lines.length; i++) {
            const line = lines[i];
            if (/^vs\.?$/i.test(line) && i > 0 && i + 1 < lines.length) {
                const left = lines[i - 1].replace(/\s+vs\.?$/i, '').trim();
                const right = lines[i + 1].replace(/^vs\.?\s+/i, '').trim();
                if (left && right && left.length <= 45 && right.length <= 45) {
                    matchup = `${left} vs ${right}`;
                    if (i + 2 < lines.length && lines[i + 2].length <= 75 && !timeRe.test(lines[i + 2])) {
                        league = lines[i + 2];
                    }
                    break;
                }
            }

            if (/\s+vs\.?\s+/i.test(line) || (/\s+-\s+/.test(line) && !monthRe.test(line) && !timeRe.test(line))) {
                const candidate = line.replace(/\s+vs\.?\s+/i, ' vs ').replace(/\s+-\s+/, ' vs ').trim();
                if (candidate.length >= 5 && candidate.length <= 90) {
                    matchup = candidate;
                    if (i + 1 < lines.length && lines[i + 1].length <= 75 && !timeRe.test(lines[i + 1])) {
                        league = lines[i + 1];
                    }
                    break;
                }
            }
        }

        if (!matchup) continue;

        const services = [];
        const seenSvc = new Set();
        const addSvc = (raw) => {
            const s = (raw || '').replace(/\s+/g, ' ').trim();
            if (ignoreChannel(s)) return;
            if (s === matchup || s === league) return;
            const low = s.toLowerCase();
            if (!seenSvc.has(low)) {
                seenSvc.add(low);
                services.push(s);
            }
        };

        for (const chip of el.querySelectorAll('[class*="channel"], [class*="Channel"], [class*="broadcaster"], [class*="Broadcaster"], button, span, a, img')) {
            if (chip.tagName === 'IMG') {
                addSvc(chip.getAttribute('alt') || chip.getAttribute('title') || '');
            } else {
                const cText = (chip.innerText || '').replace(/\s+/g, ' ').trim();
                if (cText && cText.length <= 40 && !/\s+vs\.?\s+/i.test(cText) && cText !== league) {
                    addSvc(cText);
                }
                const img = chip.querySelector('img');
                if (img) {
                    addSvc(img.getAttribute('alt') || img.getAttribute('title') || '');
                }
            }
        }

        results.push({
            matchup,
            date_raw: dateMatch ? dateMatch[0] : '',
            time_raw: timeMatch[0],
            league,
            services
        });
    }

    return results;
}
"""


# ==================== SCRAPER RUNNER ====================
async def scrape_cricket_all():
    ref_bd_now = datetime.now(BANGLADESH_TZ)
    ref_uk_now = ref_bd_now.astimezone(UK_TZ)

    print("🏏 Starting Live Cricket Scraper...")
    print(f"🕒 BD Now: {ref_bd_now.strftime('%Y-%m-%d %H:%M:%S')} | UK Now: {ref_uk_now.strftime('%Y-%m-%d %H:%M:%S')}")
    if ALLOWED_TEAMS:
        print(f"🎯 Allowed Teams Filter: {', '.join(ALLOWED_TEAMS)}")
    if ALLOWED_LEAGUES:
        print(f"🏆 Allowed Leagues Filter: {', '.join(ALLOWED_LEAGUES)}")

    wheresthematch_items = []
    tvsports_items = []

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

        if ENABLE_TVSPORTS_IN:
            bd_context = await browser.new_context(
                locale="en-US",
                timezone_id="Asia/Dhaka",
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36",
            )
            bd_page = await bd_context.new_page()
            bd_page.set_default_timeout(60000)
            try:
                await bd_page.goto(TVSPORTS_CRICKET_URL, wait_until="domcontentloaded", timeout=60000)
                await bd_page.wait_for_timeout(2500)
                tvsports_items = await bd_page.evaluate(TVSPORTS_EXTRACT_JS)
            except Exception as e:
                print(f"⚠️ TVSports.in scrape error: {e}")
            finally:
                await bd_context.close()

        await browser.close()

    unique_matches = {}

    for item in wheresthematch_items:
        uk_date = parse_uk_date(item.get("date_raw", ""), ref_uk_now.date())
        parsed_hm = parse_time_24h_or_12h(item.get("time_raw", ""))
        if not uk_date or not parsed_hm:
            continue

        hour, minute = parsed_hm
        uk_dt = UK_TZ.localize(datetime(uk_date.year, uk_date.month, uk_date.day, hour, minute))
        bd_kickoff_dt = uk_dt.astimezone(BANGLADESH_TZ)

        add_record_to_map(
            unique_matches=unique_matches,
            bd_kickoff_dt=bd_kickoff_dt,
            matchup=item.get("matchup", ""),
            league=item.get("league", "Cricket"),
            services=item.get("services", []),
            ref_bd_now=ref_bd_now,
        )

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
            unique_matches=unique_matches,
            bd_kickoff_dt=bd_kickoff_dt,
            matchup=item.get("matchup", ""),
            league=item.get("league", "Cricket"),
            services=item.get("services", []),
            ref_bd_now=ref_bd_now,
        )

    include_today_test_session(unique_matches, ref_bd_now)

    scraped_list = sorted(unique_matches.values(), key=lambda x: (x["Date"], x["Start_Time"]))
    existing_list = load_existing_schedule(OUTPUT_FILE)
    final_list = apply_persistence_rules(existing_list, scraped_list, ref_bd_now)

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(final_list, f, indent=2, ensure_ascii=False)

    print(
        f"✅ Saved {len(final_list)} cricket matches (BD Time) to {OUTPUT_FILE} "
        f"[WherestheMatch raw: {len(wheresthematch_items)}, TVSports.in raw: {len(tvsports_items)}]"
    )


if __name__ == "__main__":
    asyncio.run(scrape_cricket_all()) 
