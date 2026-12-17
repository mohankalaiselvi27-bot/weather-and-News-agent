import getpass
import os
import smtplib
import sys
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import requests

# ==============================================================================
# CONFIGURATION (LOADED FROM GITHUB SECRETS OR PROMPTED LOCALLY)
# ==============================================================================

WMO_WEATHER_CODES = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Slight snow",
    73: "Moderate snow",
    75: "Heavy snow",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}


def geocode_place_name(place_query: str) -> tuple[float, float, str, str]:
    """Resolves a city/place name to (latitude, longitude, timezone, formatted_name) via Open-Meteo."""
    url = "https://geocoding-api.open-meteo.com/v1/search"
    params = {"name": place_query, "count": 5, "language": "en", "format": "json"}
    resp = requests.get(url, params=params, timeout=10)
    resp.raise_for_status()
    results = resp.json().get("results", [])

    if not results:
        raise ValueError(f"No matching location found for '{place_query}'.")

    if len(results) == 1:
        selected = results[0]
    else:
        print("\nMultiple locations found:")
        for idx, item in enumerate(results, start=1):
            admin = item.get("admin1", "")
            country = item.get("country", "")
            print(
                f"  {idx}. {item['name']}, {admin}, {country} "
                f"({item['latitude']}, {item['longitude']})"
            )
        pick = input(f"Select location [1-{len(results)}] (default 1): ").strip()
        choice_idx = int(pick) - 1 if pick.isdigit() and 1 <= int(pick) <= len(results) else 0
        selected = results[choice_idx]

    parts = [selected.get("name"), selected.get("admin1"), selected.get("country")]
    label = ", ".join([p for p in parts if p])
    tz = selected.get("timezone", "auto")
    return float(selected["latitude"]), float(selected["longitude"]), tz, label


def resolve_location_name(lat: float, lon: float, label: str = "") -> str:
    """Resolves coordinates to a human-readable place name via OpenStreetMap."""
    if label:
        return label
    url = "https://nominatim.openstreetmap.org/reverse"
    params = {"lat": lat, "lon": lon, "format": "json", "zoom": 14}
    headers = {"User-Agent": "AutomatedWeatherNewsAgent/2.0"}
    try:
        resp = requests.get(url, params=params, headers=headers, timeout=10)
        resp.raise_for_status()
        addr = resp.json().get("address", {})
        parts = [
            addr.get("suburb") or addr.get("neighbourhood") or addr.get("town"),
            addr.get("city") or addr.get("state_district"),
            addr.get("state"),
        ]
        clean_parts = [p for p in parts if p]
        return ", ".join(clean_parts) if clean_parts else f"{lat}, {lon}"
    except Exception:
        return f"Coordinates ({lat}, {lon})"


def load_config() -> dict:
    """Uses GitHub Actions env vars if present; otherwise prompts interactively in PowerShell."""
    lat_env = os.getenv("LATITUDE", "").strip()
    lon_env = os.getenv("LONGITUDE", "").strip()
    tz = os.getenv("TIMEZONE", "Asia/Kolkata").strip() or "Asia/Kolkata"
    label = os.getenv("LOCATION_LABEL", "").strip()
    currents_key = os.getenv("CURRENTS_API_KEY", "").strip()
    sender_email = os.getenv("SENDER_EMAIL", "").strip()
    sender_pw = os.getenv("SENDER_APP_PASSWORD", "").strip()
    receiver_email = os.getenv("RECEIVER_EMAIL", "").strip()

    is_interactive = sys.stdin.isatty() and os.getenv("GITHUB_ACTIONS") != "true"

    # Prompt for Location if not supplied via environment variables
    if not lat_env or not lon_env:
        if is_interactive:
            print("\n=== Daily Weather & News Agent Setup ===")
            raw_loc = input(
                "Enter Location name (e.g., Chennai) OR coordinates (e.g., 13.0827, 80.2707) [default: Chennai]: "
            ).strip()
            if not raw_loc:
                lat, lon, label = 13.0827, 80.2707, "Chennai, Tamil Nadu, India"
            elif "," in raw_loc:
                parts = [p.strip() for p in raw_loc.split(",")]
                lat, lon = float(parts[0]), float(parts[1])
                tz = "auto"
            else:
                lat, lon, tz, label = geocode_place_name(raw_loc)
        else:
            lat, lon = 13.0827, 80.2707
    else:
        lat, lon = float(lat_env), float(lon_env)

    # Prompt for missing credentials one by one in PowerShell
    if is_interactive:
        if not currents_key:
            currents_key = input("Enter Currents API Key (from currentsapi.services): ").strip()
        if not sender_email:
            sender_email = input("Enter Sender Gmail Address: ").strip()
        if not sender_pw:
            sender_pw = getpass.getpass("Enter Sender Gmail App Password (hidden): ").strip()
        if not receiver_email:
            default_rx = sender_email
            rx_in = input(f"Enter Receiver Email Address [{default_rx}]: ").strip()
            receiver_email = rx_in if rx_in else default_rx
        print()

    return {
        "latitude": lat,
        "longitude": lon,
        "timezone": tz,
        "location_label": label,
        "currents_api_key": currents_key,
        "sender_email": sender_email,
        "sender_app_password": sender_pw,
        "receiver_email": receiver_email,
    }


def fetch_open_meteo_weather(lat: float, lon: float, tz: str) -> dict:
    """Fetches current, hourly (next 8h), and daily forecast from Open-Meteo."""
    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": lat,
        "longitude": lon,
        "timezone": tz,
        "current": (
            "temperature_2m,relative_humidity_2m,apparent_temperature,"
            "precipitation,rain,weather_code,wind_speed_10m,wind_gusts_10m"
        ),
        "hourly": (
            "temperature_2m,precipitation_probability,precipitation,"
            "weather_code,wind_speed_10m"
        ),
        "daily": (
            "weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_sum,precipitation_probability_max,uv_index_max,wind_speed_10m_max"
        ),
        "forecast_days": 1,
    }
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    raw = resp.json()

    current = raw.get("current", {})
    daily = raw.get("daily", {})
    hourly = raw.get("hourly", {})

    curr_time_str = current.get("time", "")
    curr_hour_prefix = curr_time_str[:13] + ":00" if len(curr_time_str) >= 13 else ""
    times = hourly.get("time", [])

    start_idx = 0
    if curr_hour_prefix:
        for i, t in enumerate(times):
            if t >= curr_hour_prefix:
                start_idx = i
                break

    next_8h = []
    for i in range(start_idx, min(start_idx + 8, len(times))):
        code = hourly["weather_code"][i]
        next_8h.append(
            {
                "time": times[i].split("T")[1],
                "temp_c": hourly["temperature_2m"][i],
                "precip_prob_pct": hourly["precipitation_probability"][i],
                "precip_mm": hourly["precipitation"][i],
                "wind_kmh": hourly["wind_speed_10m"][i],
                "condition": WMO_WEATHER_CODES.get(code, f"Code {code}"),
            }
        )

    curr_code = current.get("weather_code", 0)
    daily_code = daily.get("weather_code", [0])[0]

    return {
        "current": {
            "time": curr_time_str,
            "condition": WMO_WEATHER_CODES.get(curr_code, f"Code {curr_code}"),
            "temp_c": current.get("temperature_2m"),
            "feels_like_c": current.get("apparent_temperature"),
            "humidity_pct": current.get("relative_humidity_2m"),
            "wind_kmh": current.get("wind_speed_10m"),
            "gusts_kmh": current.get("wind_gusts_10m"),
            "precip_mm": current.get("precipitation"),
        },
        "today_summary": {
            "condition": WMO_WEATHER_CODES.get(daily_code, f"Code {daily_code}"),
            "temp_max_c": daily.get("temperature_2m_max", [None])[0],
            "temp_min_c": daily.get("temperature_2m_min", [None])[0],
            "precip_sum_mm": daily.get("precipitation_sum", [None])[0],
            "precip_prob_max_pct": daily.get("precipitation_probability_max", [None])[0],
            "uv_index_max": daily.get("uv_index_max", [None])[0],
            "wind_max_kmh": daily.get("wind_speed_10m_max", [None])[0],
        },
        "next_8_hours": next_8h,
    }


def fetch_currents_news(api_key: str, country: str | None = None, limit: int = 2) -> list[dict]:
    """Fetches top English news headlines from Currents API."""
    if not api_key:
        raise ValueError("CURRENTS_API_KEY is not configured.")

    url = "https://api.currentsapi.services/v1/latest-news"
    headers = {"Authorization": f"Bearer {api_key}"}
    params = {"language": "en", "page_size": max(limit, 5)}
    if country:
        params["country"] = country

    resp = requests.get(url, headers=headers, params=params, timeout=15)
    resp.raise_for_status()
    articles = resp.json().get("news", [])

    cleaned = []
    for item in articles:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        desc = (item.get("description") or "").strip()
        if len(desc) > 160:
            desc = desc[:157].rstrip() + "..."
        cleaned.append(
            {
                "title": title,
                "description": desc,
                "url": item.get("url", ""),
                "published": (item.get("published") or "")[:16],
                "category": ", ".join(item.get("category", [])[:2]) or "General",
            }
        )
        if len(cleaned) >= limit:
            break
    return cleaned


def fetch_top_news(api_key: str) -> tuple[list[dict], list[dict]]:
    """Returns (top_2_india_news, top_2_international_news)."""
    if not api_key:
        return [], []
    india_news = fetch_currents_news(api_key, country="IN", limit=2)
    intl_news = fetch_currents_news(api_key, country=None, limit=4)

    india_titles = {a["title"] for a in india_news}
    filtered_intl = [a for a in intl_news if a["title"] not in india_titles][:2]
    return india_news, filtered_intl


def build_news_rows(articles: list[dict]) -> str:
    if not articles:
        return """
        <tr>
            <td colspan="2" style="padding:10px; border-bottom:1px solid #e2e8f0; color:#64748b;">
                No headlines available (verify CURRENTS_API_KEY).
            </td>
        </tr>
        """
    rows = ""
    for idx, art in enumerate(articles, start=1):
        link_html = (
            f'<a href="{art["url"]}" style="color:#334155; text-decoration:underline;">{art["title"]}</a>'
            if art["url"]
            else art["title"]
        )
        desc_html = (
            f'<div style="color:#475569; font-size:12px; margin-top:3px;">{art["description"]}</div>'
            if art["description"]
            else ""
        )
        rows += f"""
        <tr>
            <td style="padding:9px 10px; border-bottom:1px solid #e2e8f0; vertical-align:top; width:8%; color:#475569; font-weight:bold;">{idx}</td>
            <td style="padding:9px 10px; border-bottom:1px solid #e2e8f0; vertical-align:top;">
                <div style="font-size:13px; font-weight:bold;">{link_html}</div>
                {desc_html}
                <div style="color:#64748b; font-size:11px; margin-top:3px;">Category: {art['category']} | Published: {art['published']}</div>
            </td>
        </tr>
        """
    return rows


def build_clean_html_email(
    lat: float,
    lon: float,
    location: str,
    weather: dict,
    india_news: list[dict],
    intl_news: list[dict],
) -> str:
    curr = weather["current"]
    today = weather["today_summary"]
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    hourly_rows = ""
    for h in weather["next_8_hours"]:
        hourly_rows += f"""
        <tr>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">{h['time']}</td>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">{h['condition']}</td>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">{h['temp_c']} &deg;C</td>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">{h['precip_prob_pct']}% ({h['precip_mm']} mm)</td>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">{h['wind_kmh']} km/h</td>
        </tr>
        """

    india_rows = build_news_rows(india_news)
    intl_rows = build_news_rows(intl_news)

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
</head>
<body style="margin:0; padding:20px; background-color:#f8fafc; font-family:Arial, Helvetica, sans-serif; color:#1e293b; font-size:14px; line-height:1.5;">
  <table width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:680px; margin:0 auto; background-color:#ffffff; border:1px solid #cbd5e1;">
    <tr>
      <td style="padding:20px 24px; background-color:#334155; color:#ffffff;">
        <div style="font-size:18px; font-weight:bold; letter-spacing:0.3px;">Daily Weather and News Report</div>
        <div style="font-size:12px; color:#cbd5e1; margin-top:4px;">Location: {location} ({lat}, {lon}) | Run: {timestamp}</div>
      </td>
    </tr>
    <tr>
      <td style="padding:20px 24px 10px 24px;">
        <div style="font-size:13px; font-weight:bold; text-transform:uppercase; color:#475569; margin-bottom:8px;">Current Conditions and Daily Summary</div>
        <table width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse; border:1px solid #cbd5e1; font-size:13px;">
          <tr style="background-color:#f1f5f9; text-align:left;">
            <th style="padding:8px 10px; border-bottom:1px solid #cbd5e1;">Metric</th>
            <th style="padding:8px 10px; border-bottom:1px solid #cbd5e1;">Current Reading</th>
            <th style="padding:8px 10px; border-bottom:1px solid #cbd5e1;">Today Forecast</th>
          </tr>
          <tr>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">Condition</td>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">{curr['condition']}</td>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">{today['condition']}</td>
          </tr>
          <tr>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">Temperature</td>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">{curr['temp_c']} &deg;C (Feels like {curr['feels_like_c']} &deg;C)</td>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">Min {today['temp_min_c']} &deg;C / Max {today['temp_max_c']} &deg;C</td>
          </tr>
          <tr>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">Precipitation</td>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">{curr['precip_mm']} mm</td>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">Max Prob {today['precip_prob_max_pct']}% (Total {today['precip_sum_mm']} mm)</td>
          </tr>
          <tr>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">Wind / Gusts</td>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">{curr['wind_kmh']} km/h (Gusts {curr['gusts_kmh']} km/h)</td>
            <td style="padding:8px 10px; border-bottom:1px solid #e2e8f0;">Max {today['wind_max_kmh']} km/h</td>
          </tr>
          <tr>
            <td style="padding:8px 10px;">Humidity / UV</td>
            <td style="padding:8px 10px;">{curr['humidity_pct']}% Humidity</td>
            <td style="padding:8px 10px;">Max UV Index {today['uv_index_max']}</td>
          </tr>
        </table>
      </td>
    </tr>
    <tr>
      <td style="padding:16px 24px 10px 24px;">
        <div style="font-size:13px; font-weight:bold; text-transform:uppercase; color:#475569; margin-bottom:8px;">Upcoming 8-Hour Breakdown</div>
        <table width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse; border:1px solid #cbd5e1; font-size:12px;">
          <tr style="background-color:#f1f5f9; text-align:left;">
            <th style="padding:8px 10px; border-bottom:1px solid #cbd5e1;">Time</th>
            <th style="padding:8px 10px; border-bottom:1px solid #cbd5e1;">Condition</th>
            <th style="padding:8px 10px; border-bottom:1px solid #cbd5e1;">Temp</th>
            <th style="padding:8px 10px; border-bottom:1px solid #cbd5e1;">Rain Risk</th>
            <th style="padding:8px 10px; border-bottom:1px solid #cbd5e1;">Wind</th>
          </tr>
          {hourly_rows}
        </table>
      </td>
    </tr>
    <tr>
      <td style="padding:16px 24px 10px 24px;">
        <div style="font-size:13px; font-weight:bold; text-transform:uppercase; color:#475569; margin-bottom:8px;">Top 2 Indian News</div>
        <table width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse; border:1px solid #cbd5e1; font-size:13px;">
          {india_rows}
        </table>
      </td>
    </tr>
    <tr>
      <td style="padding:16px 24px 20px 24px;">
        <div style="font-size:13px; font-weight:bold; text-transform:uppercase; color:#475569; margin-bottom:8px;">Top 2 International News</div>
        <table width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse; border:1px solid #cbd5e1; font-size:13px;">
          {intl_rows}
        </table>
      </td>
    </tr>
    <tr>
      <td style="padding:12px 24px; background-color:#f1f5f9; border-top:1px solid #cbd5e1; font-size:11px; color:#64748b;">
        Sources: Open-Meteo Weather API | Currents News API
      </td>
    </tr>
  </table>
</body>
</html>"""


def send_gmail_smtp(cfg: dict, subject: str, html_body: str, plain_body: str) -> None:
    if not cfg["sender_email"] or not cfg["sender_app_password"] or not cfg["receiver_email"]:
        raise ValueError("Missing SENDER_EMAIL, SENDER_APP_PASSWORD, or RECEIVER_EMAIL.")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = cfg["sender_email"]
    msg["To"] = cfg["receiver_email"]

    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server:
        server.login(cfg["sender_email"], cfg["sender_app_password"])
        server.sendmail(cfg["sender_email"], cfg["receiver_email"], msg.as_string())


def main() -> None:
    cfg = load_config()
    lat, lon = cfg["latitude"], cfg["longitude"]

    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Starting Weather & News Agent...")

    location_name = resolve_location_name(lat, lon, cfg["location_label"])
    print(f"[1/4] Location: {location_name} ({lat}, {lon})")

    weather_data = fetch_open_meteo_weather(lat, lon, cfg["timezone"])
    curr = weather_data["current"]
    print(f"[2/4] Weather fetched: {curr['condition']}, {curr['temp_c']} C")

    india_news, intl_news = fetch_top_news(cfg["currents_api_key"])
    print(f"[3/4] News fetched: {len(india_news)} India, {len(intl_news)} International")

    subject = f"Daily Weather & News Report - {location_name} ({datetime.now().strftime('%d %b %Y')})"
    html_body = build_clean_html_email(lat, lon, location_name, weather_data, india_news, intl_news)

    plain_lines = [
        f"Daily Weather & News Report - {location_name}",
        f"Current: {curr['condition']}, {curr['temp_c']} C (Feels like {curr['feels_like_c']} C)",
        f"Humidity: {curr['humidity_pct']}%, Wind: {curr['wind_kmh']} km/h",
        "",
        "Top 2 Indian News:",
    ]
    for i, a in enumerate(india_news, 1):
        plain_lines.append(f"  {i}. {a['title']} ({a['url']})")
    plain_lines.append("")
    plain_lines.append("Top 2 International News:")
    for i, a in enumerate(intl_news, 1):
        plain_lines.append(f"  {i}. {a['title']} ({a['url']})")

    send_gmail_smtp(cfg, subject, html_body, "\n".join(plain_lines))
    print(f"[4/4] Email sent successfully to {cfg['receiver_email']}.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[ERROR] Agent failed: {exc}", file=sys.stderr)
        sys.exit(1)