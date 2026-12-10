"""Family calendar agent for Telegram.

Listens to Telegram messages (long polling), lets Claude decide which
calendar tools to call, and edits the shared Google Calendar.

In the group the bot reacts only to messages that mention it
(@your_bot_name ...) or reply to it. In a private chat it reacts
to every message. Only allowed Telegram users can use it.
"""

import os
import json
import time
import datetime
import traceback
from collections import defaultdict
from zoneinfo import ZoneInfo

import requests
import anthropic
from google.oauth2 import service_account
from googleapiclient.discovery import build

# ---------- settings ----------
TZ_NAME = "Europe/Berlin"
TZ = ZoneInfo(TZ_NAME)

TG_TOKEN = os.environ["TG_TOKEN"]
ALLOWED_USER_IDS = {int(x) for x in os.environ["ALLOWED_USER_IDS"].split(",") if x.strip()}
CALENDAR_ID = os.environ["CALENDAR_ID"]
SERVICE_ACCOUNT_FILE = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json")
MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")

TG_API = f"https://api.telegram.org/bot{TG_TOKEN}"
HISTORY_LEN = 40          # messages kept per chat (so the bot remembers "yes")
MAX_AGENT_STEPS = 8       # safety limit for the tool loop

claude = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from the environment


def calendar_service():
    creds = service_account.Credentials.from_service_account_file(
        SERVICE_ACCOUNT_FILE, scopes=["https://www.googleapis.com/auth/calendar"])
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


gcal = None  # created in main()


# ---------- calendar tools ----------
def _event_time(value, all_day):
    """Build a Google Calendar start/end object."""
    if all_day:
        return {"date": value[:10]}
    return {"dateTime": value, "timeZone": TZ_NAME}


def _short(e):
    start = e["start"].get("dateTime", e["start"].get("date"))
    end = e["end"].get("dateTime", e["end"].get("date"))
    return {"id": e["id"], "title": e.get("summary", "(no title)"),
            "start": start, "end": end, "all_day": "date" in e["start"]}


def list_events(start_date, end_date, query=None):
    start = datetime.datetime.fromisoformat(start_date).replace(tzinfo=TZ)
    end = datetime.datetime.fromisoformat(end_date).replace(tzinfo=TZ) + datetime.timedelta(days=1)
    res = gcal.events().list(
        calendarId=CALENDAR_ID, timeMin=start.isoformat(), timeMax=end.isoformat(),
        singleEvents=True, orderBy="startTime", q=query or None, maxResults=50,
    ).execute()
    return [_short(e) for e in res.get("items", [])]


def create_event(title, start, end, all_day=False):
    body = {"summary": title, "start": _event_time(start, all_day), "end": _event_time(end, all_day)}
    return _short(gcal.events().insert(calendarId=CALENDAR_ID, body=body).execute())


def update_event(event_id, start=None, end=None, title=None, all_day=False):
    body = {}
    if title:
        body["summary"] = title
    if start:
        body["start"] = _event_time(start, all_day)
    if end:
        body["end"] = _event_time(end, all_day)
    return _short(gcal.events().patch(calendarId=CALENDAR_ID, eventId=event_id, body=body).execute())


def delete_event(event_id):
    gcal.events().delete(calendarId=CALENDAR_ID, eventId=event_id).execute()
    return {"deleted": event_id}


TOOL_FUNCTIONS = {
    "list_events": list_events,
    "create_event": create_event,
    "update_event": update_event,
    "delete_event": delete_event,
}

TOOLS = [
    {
        "name": "list_events",
        "description": "List events of the family calendar between two dates (inclusive). "
                       "Use it to find an event (and its id) before changing it, and to check "
                       "whether a new time slot is free.",
        "input_schema": {
            "type": "object",
            "properties": {
                "start_date": {"type": "string", "description": "YYYY-MM-DD"},
                "end_date": {"type": "string", "description": "YYYY-MM-DD"},
                "query": {"type": "string", "description": "Optional text to search in titles"},
            },
            "required": ["start_date", "end_date"],
        },
    },
    {
        "name": "create_event",
        "description": "Create a new event. Only after the user has confirmed.",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "start": {"type": "string", "description": "YYYY-MM-DDTHH:MM:SS local Berlin time, or YYYY-MM-DD for all-day"},
                "end": {"type": "string", "description": "Same format as start. For all-day events: the day AFTER the last day"},
                "all_day": {"type": "boolean"},
            },
            "required": ["title", "start", "end"],
        },
    },
    {
        "name": "update_event",
        "description": "Move or rename an existing event. Only after the user has confirmed. "
                       "Keep the original duration when moving unless the user says otherwise.",
        "input_schema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string"},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "title": {"type": "string"},
                "all_day": {"type": "boolean"},
            },
            "required": ["event_id"],
        },
    },
    {
        "name": "delete_event",
        "description": "Delete an event. Only after the user has explicitly confirmed the deletion.",
        "input_schema": {
            "type": "object",
            "properties": {"event_id": {"type": "string"}},
            "required": ["event_id"],
        },
    },
]


def system_prompt(user_name):
    now = datetime.datetime.now(TZ)
    return f"""You are the assistant for a family's shared calendar.
You manage the shared Google Calendar through tools.

Current date and time: {now:%A, %Y-%m-%d %H:%M} ({TZ_NAME}). You are talking to {user_name}.

Rules:
- Reply in the language the user writes in. Be short and friendly.
- Resolve relative dates ("tomorrow", "next Monday", "в пятницу") from the current date.
- Before changing anything, look the event up with list_events and check that the new slot is free.
- NEVER create, move, rename or delete an event without confirmation. First describe exactly
  what you will do (title, old time -> new time) and ask "OK?". Act only after a clear yes.
- If several events match, list them and ask which one.
- If something is unclear (no time given, ambiguous day), ask instead of guessing.
- After a change, confirm briefly what was done."""


# ---------- agent loop ----------
history = defaultdict(list)  # chat_id -> full conversation incl. tool calls


def trim(msgs):
    """Keep the last messages, but always start at a plain user text
    (so tool_use / tool_result pairs are never cut apart)."""
    while len(msgs) > HISTORY_LEN:
        starts = [i for i, m in enumerate(msgs)
                  if i > 0 and m["role"] == "user" and isinstance(m["content"], str)]
        if not starts:  # only the current exchange is left - keep it
            break
        del msgs[:starts[0]]
    return msgs


def run_tool(name, args):
    try:
        result = TOOL_FUNCTIONS[name](**args)
        return json.dumps(result, ensure_ascii=False), False
    except Exception as exc:  # the model sees the error and can react
        return f"Error: {exc}", True


def _block_type(block):
    return block.get("type") if isinstance(block, dict) else getattr(block, "type", None)


def drop_old_thinking(msgs):
    """Remove the model's thinking blocks from earlier turns.

    They are bound to the exact earlier request (incl. the system prompt with
    the current time), so sending them again later is rejected by the API.
    They are only needed inside one tool loop, never in later turns."""
    for m in msgs:
        if m["role"] == "assistant" and isinstance(m["content"], list):
            kept = [b for b in m["content"]
                    if _block_type(b) not in ("thinking", "redacted_thinking")]
            m["content"] = kept or [{"type": "text", "text": "(ok)"}]


def ask_agent(chat_id, user_name, text):
    msgs = history[chat_id]
    drop_old_thinking(msgs)
    msgs.append({"role": "user", "content": text})
    system = system_prompt(user_name)  # same prompt for the whole tool loop

    for _ in range(MAX_AGENT_STEPS):
        resp = claude.messages.create(
            model=MODEL, max_tokens=1024, system=system,
            tools=TOOLS, messages=msgs,
        )
        msgs.append({"role": "assistant", "content": resp.content})

        if resp.stop_reason != "tool_use":
            break

        results = []
        for block in resp.content:
            if block.type == "tool_use":
                print(f"[tool] {block.name} {block.input}")
                output, is_error = run_tool(block.name, block.input)
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": output, "is_error": is_error})
        msgs.append({"role": "user", "content": results})

    answer = "".join(b.text for b in resp.content if b.type == "text").strip()
    answer = answer or "Sorry, I could not finish this request."

    if resp.stop_reason == "tool_use":  # step limit hit after tool results
        msgs.append({"role": "assistant", "content": answer})
    trim(msgs)
    return answer


# ---------- telegram ----------
class TelegramError(Exception):
    pass


def tg(method, **params):
    """Call the Telegram Bot API. Errors never contain the token."""
    # long polling waits up to params["timeout"] seconds, so give the request extra time
    r = requests.post(f"{TG_API}/{method}", json=params,
                      timeout=params.get("timeout", 0) + 30)
    data = r.json()
    if not data.get("ok"):
        raise TelegramError(f"{method} failed: {data.get('error_code')} "
                            f"{data.get('description')} {data.get('parameters', '')}")
    return data["result"]


BOT = {}
BOT_USERNAME = ""


def is_for_bot(msg):
    if msg["chat"]["type"] == "private":
        return True
    text = msg.get("text", "")
    reply = msg.get("reply_to_message", {})
    return BOT_USERNAME.lower() in text.lower() or reply.get("from", {}).get("id") == BOT["id"]


def handle(msg):
    user = msg.get("from", {})
    text = msg.get("text")
    if not text or not is_for_bot(msg):
        return
    chat_id = msg["chat"]["id"]
    if user.get("id") not in ALLOWED_USER_IDS:
        print(f"Ignored user {user.get('id')}")
        return

    text = text.replace(BOT_USERNAME, "").strip()
    tg("sendChatAction", chat_id=chat_id, action="typing")
    try:
        answer = ask_agent(chat_id, user.get("first_name", "user"), text)
    except Exception:
        traceback.print_exc()
        history[chat_id].clear()  # start fresh so a broken history cannot block the chat
        answer = "⚠️ Something went wrong. Please try again later."
    tg("sendMessage", chat_id=chat_id, text=answer,
       reply_parameters={"message_id": msg["message_id"],
                         "allow_sending_without_reply": True})


def main():
    global gcal, BOT, BOT_USERNAME
    gcal = calendar_service()
    BOT = tg("getMe")
    BOT_USERNAME = "@" + BOT["username"]
    print(f"Started as {BOT_USERNAME}")
    # skip messages that arrived while the bot was offline
    old = tg("getUpdates", offset=-1, timeout=0)
    offset = old[-1]["update_id"] + 1 if old else None
    while True:
        try:
            updates = tg("getUpdates", offset=offset, timeout=30, allowed_updates=["message"])
            for upd in updates:
                offset = upd["update_id"] + 1
                if "message" in upd:
                    try:
                        handle(upd["message"])
                    except Exception as exc:  # one bad message must not stop the bot
                        print("Error while handling a message:", exc)
        except requests.exceptions.Timeout:
            continue  # slow network: just ask Telegram again
        except Exception as exc:
            print("Polling error:", exc)
            time.sleep(5)


if __name__ == "__main__":
    main()
