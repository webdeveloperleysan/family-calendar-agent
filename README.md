# Family Calendar AI Agent

A Telegram assistant for a family's shared Google Calendar. Family members write
in plain language – *"move the dentist to Monday 10:00"* – and an LLM agent
finds the event, checks for conflicts, asks for confirmation and updates the
calendar. Every morning a summary with the day's events and the local weather
is sent to the family Telegram group and by e-mail.

## Features

- **AI agent with tool use** – Claude decides which calendar tools to call
  (`list_events`, `create_event`, `update_event`, `delete_event`) and in which order.
- **Human in the loop** – the agent never changes the calendar without an explicit "yes".
- **Multilingual** – answers in the language the user writes in.
- **Access control** – only allow-listed Telegram users; in groups the bot reacts
  only to @mentions or replies.
- **Daily summary** – today's events (incl. recurring and all-day events) and weather
  (Open-Meteo) to Telegram and e-mail at 07:00 Europe/Berlin.

## Architecture

```
Telegram ──long polling──► agent_bot.py ──► Claude API (tool use)
                                │
                                └──► Google Calendar API (service account)

cron 07:00 ──► bot.py ──► iCal feed + Open-Meteo ──► Telegram + Gmail SMTP
```

Both scripts run in one Docker image on a small Linux VPS (Ubuntu 24.04).

## Project structure

| File | Purpose |
|---|---|
| `agent_bot.py` | Telegram chat agent (Claude tool use + Google Calendar API) |
| `bot.py` | Daily summary: events + weather to Telegram and e-mail |
| `Dockerfile`, `docker-compose.yml` | One image, two services: `family-agent` (always on) and `summary` (run by cron) |
| `.env.example` | All settings; copy to `.env` |

## Tech stack

Python 3.12 · Anthropic Claude API · Google Calendar API · Telegram Bot API ·
iCalendar · Open-Meteo · Docker / Docker Compose · cron · Linux (ufw, SSH key auth)

## Project history

1. **v1 – scheduled script:** the daily summary (`bot.py`) ran on GitHub Actions.
   Scheduled runs were often delayed, sometimes by hours.
2. **v2 – AI agent on a VPS:** conversational calendar management with Claude
   tool use (`agent_bot.py`); the daily summary moved to cron on the server for
   exact timing.

## Run it yourself

```bash
cp .env.example .env        # fill in your values
# put your Google service-account key next to it as service_account.json
docker compose up -d --build            # start the chat agent
docker compose run --rm summary         # send the daily summary once
```

Schedule the summary with cron (server timezone Europe/Berlin):

```
0 7 * * * cd /opt/family-agent && docker compose run --rm summary >> /var/log/family-summary.log 2>&1
```

Google setup: create a service account in Google Cloud, enable the Calendar API
and share the calendar with the service account ("Make changes to events").

## Lessons learned

- Claude *thinking* blocks are bound to the original request – they are stripped
  from the conversation history before a new user turn.
- Error messages from the Telegram API are re-raised without the request URL so
  the bot token never ends up in logs.
- GitHub Actions schedules can be delayed by hours; cron on a VPS is exact.
- Building the image on a 1 GB VPS needed a swap file.
