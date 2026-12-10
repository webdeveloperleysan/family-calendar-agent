"""Daily summary: family calendar events + weather in Leipzig.
Sends it to the Telegram group and to the husband's e-mail."""

import os
import datetime
import smtplib
from email.message import EmailMessage
from zoneinfo import ZoneInfo

import requests
import icalendar
import recurring_ical_events

BERLIN = ZoneInfo("Europe/Berlin")

ICS_URL = os.environ["ICS_URL"]
TG_TOKEN = os.environ["TG_TOKEN"]
TG_CHAT_ID = os.environ["TG_CHAT_ID"]
GMAIL_USER = os.environ["GMAIL_USER"]
GMAIL_APP_PASSWORD = os.environ["GMAIL_APP_PASSWORD"]
HUSBAND_EMAIL = os.environ["HUSBAND_EMAIL"]

LAT, LON = 51.34, 12.37  # Leipzig

WEATHER_ICONS = {0: "☀️", 1: "🌤", 2: "⛅", 3: "☁️", 45: "🌫", 48: "🌫",
                 51: "🌦", 53: "🌦", 55: "🌦", 56: "🌧", 57: "🌧",
                 61: "🌧", 63: "🌧", 65: "🌧", 66: "🌧", 67: "🌧",
                 71: "🌨", 73: "🌨", 75: "❄️", 77: "🌨",
                 80: "🌦", 81: "🌧", 82: "⛈", 85: "🌨", 86: "❄️",
                 95: "⛈", 96: "⛈", 99: "⛈"}


def weather_today():
    try:
        r = requests.get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": LAT, "longitude": LON, "timezone": "Europe/Berlin",
            "forecast_days": 1,
            "daily": "weather_code,temperature_2m_min,temperature_2m_max,"
                     "precipitation_probability_max",
        }, timeout=30)
        r.raise_for_status()
        d = r.json()["daily"]
        icon = WEATHER_ICONS.get(d["weather_code"][0], "🌡")
        return (f"{icon} Leipzig: {d['temperature_2m_min'][0]:.0f}…"
                f"{d['temperature_2m_max'][0]:.0f}°C, "
                f"chance of precipitation {d['precipitation_probability_max'][0]}%")
    except Exception as exc:  # weather must not break the whole message
        print("Weather unavailable:", exc)
        return "🌡 Weather is unavailable today"


def events_today(today):
    r = requests.get(ICS_URL, timeout=30)
    r.raise_for_status()
    cal = icalendar.Calendar.from_ical(r.content)

    items = []
    for e in recurring_ical_events.of(cal).at(today):
        title = str(e.get("SUMMARY", "(no title)"))
        start = e["DTSTART"].dt
        if isinstance(start, datetime.datetime):
            if start.tzinfo is not None:
                start = start.astimezone(BERLIN)  # Google often returns times in UTC
            items.append((1, start.strftime("%H:%M"), title))
        else:
            items.append((0, "all day", title))

    items.sort()  # all-day events first, then by time
    return [f"• {time} — {title}" for _, time, title in items]


def send_telegram(text):
    r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      data={"chat_id": TG_CHAT_ID, "text": text}, timeout=30)
    r.raise_for_status()


def send_email(subject, text):
    msg = EmailMessage()
    msg["From"] = GMAIL_USER
    msg["To"] = HUSBAND_EMAIL
    msg["Subject"] = subject
    msg.set_content(text)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(GMAIL_USER, GMAIL_APP_PASSWORD)
        smtp.send_message(msg)


def main():
    today = datetime.datetime.now(BERLIN).date()
    events = events_today(today)
    text = "\n".join([
        f"📅 {today:%A, %d %B %Y}",
        weather_today(),
        "",
        *(events or ["No events today 🎉"]),
    ])
    print(text)
    send_telegram(text)
    send_email(f"Daily plan – {today:%a, %d %b}", text)


if __name__ == "__main__":
    main()
