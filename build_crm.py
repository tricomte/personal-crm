#!/usr/bin/env python3
"""Who did I meet, when did we last talk, and who should I write to?

Reads calendar exports, WhatsApp, iMessage, Apple Contacts and a LinkedIn export, merges them into
one list of people, and keeps a Notion database up to date with it.

    python3 build_crm.py          writes crm_contacts.json and prints who to follow up with
    python3 build_crm.py --sync   the same, then updates Notion

Everything personal lives in crm_private.json, which git ignores: see crm_private.example.json.
The message databases are the ones macOS keeps on your Mac, opened read-only. Standard library only.
"""
import argparse
import csv
import datetime as dt
import json
import os
import re
import sqlite3
import time
import unicodedata
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
APPLE_EPOCH = 978307200  # Apple counts seconds from 2001-01-01
FIELDS = ("company", "job_title", "email", "phone", "linkedin", "notes")

DEFAULTS = {
    "data_dir": str(HERE),
    "since": "2026-01-01",              # people met before this day are not new
    "linkedin_known_before": "",        # a LinkedIn connection older than this is probably not new either
    "follow_up_days": 21,
    "notion_database_id": "",
    "whatsapp_contacts_db": "",
    "whatsapp_chat_db": "",
    "imessage_db": "~/Library/Messages/chat.db",
    "address_books": "~/Library/Application Support/AddressBook/Sources/*/AddressBook-v22.abcddb",
    "owner_aliases": [],                # your first name and nicknames, as they appear in event titles
    "owner_full_names": [],
    "family_name_fragments": [],
    "exclude_emails": [],               # your own addresses, and domains to ignore
    "professional_emails": [],          # people who stay out of a personal CRM
    "already_known": [],
    "already_known_but_keep": [],
    "skip_titles": ["weekly", "workshop", "placeholder", "interview"],
    "cold_message_patterns": [],        # words that only appear in your sales messages
    "domain_companies": {},             # {"example.com": "Example"}
    "company_tags": {},                 # {"Investor": ["example capital"]}
    "context_tags": {},                 # {"Running": ["trail run"]}
    "merge": [],                        # [["email or name to keep", "email or name to fold in", "Final Name"]]
    "rename": {},                       # {"jdoe": "Jane Doe"}
}
MET_IN_PERSON = ("meeting you", "met you", "nice meeting", "great meeting", "nice to meet", "great to meet",
                 "good to meet", "coffee", "café", "dinner", "drinks", "lunch", "see you", "catch up")


# --- Config and small helpers --------------------------------------------------------------------

def load_config(path=None):
    path = Path(path or os.environ.get("CRM_PRIVATE_CONFIG") or HERE / "crm_private.json")
    given = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    unknown = [k for k in given if k not in DEFAULTS and not k.startswith("_")]
    if unknown:
        raise SystemExit(f"{path.name}: unknown setting {', '.join(unknown)}")
    cfg = {**DEFAULTS, **given}
    cfg["data_dir"] = Path(os.environ.get("CRM_DATA_DIR") or cfg["data_dir"]).expanduser()
    for name in ("already_known", "already_known_but_keep", "owner_full_names", "professional_emails", "cold_message_patterns"):
        cfg[name] = {x.lower() for x in cfg[name]}
    return cfg


def normalize(name):
    """Lowercase, without accents or titles, so that "Dr. Zoé Doe" is "zoe doe"."""
    n = "".join(c for c in unicodedata.normalize("NFD", name.lower()) if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"\b(dr|m\.d\.|md|prof|mr|mrs|ms)\b\.?", "", n)).strip()


def name_from_email(prefix):
    """"jane.doe" becomes "Jane Doe"."""
    return " ".join(p.capitalize() for p in re.split(r"[._-]", prefix) if p)


def last_digits(phone):
    return re.sub(r"\D", "", phone or "")[-10:]


def day(apple_seconds):
    return dt.datetime.fromtimestamp(apple_seconds + APPLE_EPOCH).strftime("%Y-%m-%d")


def apple_time(date):
    return dt.datetime.strptime(date, "%Y-%m-%d").timestamp() - APPLE_EPOCH


def query(path, sql, params=()):
    """Rows from a database on this Mac, opened read-only. No database or no permission: no rows."""
    path = Path(path).expanduser() if path else None
    if not path or not path.is_file():
        return []
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            return db.execute(sql, params).fetchall()
        finally:
            db.close()
    except sqlite3.Error as e:
        print(f"  Skipped {path.name}: {e}")
        return []


def person(name, date="", context="", source="", **fields):
    return {"name": name, **dict.fromkeys(FIELDS, ""), "first_met_date": date, "last_interaction_date": date,
            "interaction_count": 1, "meeting_context": context, "source": source, **fields}


def is_family(name, cfg):
    return any(f.lower() in name.lower() for f in cfg["family_name_fragments"])


# --- Sources -------------------------------------------------------------------------------------

def read_calendar(cfg):
    """Events from every cal_data_*.json: Google Calendar's own format, {"events": [...]} or a plain list."""
    events = []
    for path in sorted(cfg["data_dir"].glob("cal_data_*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list) and raw and "text" in raw[0]:  # as an MCP tool returns it
            raw = json.loads(raw[0]["text"])
        events += raw.get("events", raw.get("items", [])) if isinstance(raw, dict) else raw
    return [(e, (e.get("start") or {}).get("dateTime", (e.get("start") or {}).get("date", ""))[:10]) for e in events]


def read_whatsapp(cfg):
    """(phone by full name, full names by first name, people whose first message is recent, last message by name for the others)"""
    phones, by_first = {}, defaultdict(list)
    for name, phone in query(cfg["whatsapp_contacts_db"],
                             "SELECT ZFULLNAME, ZPHONENUMBER FROM ZWAADDRESSBOOKCONTACT WHERE length(ZFULLNAME) > 0"):
        name = name.strip()
        phones[name.lower()] = phone or ""
        by_first[name.split()[0].lower()].append((name, phone or ""))
    since, new, before = apple_time(cfg["since"]), [], {}
    for jid, name, count, last, first in query(cfg["whatsapp_chat_db"], """
            SELECT s.ZCONTACTJID, s.ZPARTNERNAME, s.ZMESSAGECOUNTER, s.ZLASTMESSAGEDATE, MIN(m.ZMESSAGEDATE)
            FROM ZWACHATSESSION s JOIN ZWAMESSAGE m ON m.ZCHATSESSION = s.Z_PK
            WHERE length(s.ZPARTNERNAME) > 0 AND s.ZCONTACTJID NOT LIKE '%@g.us' AND s.ZCONTACTJID NOT LIKE '%@newsletter'
              AND s.ZCONTACTJID NOT LIKE '%broadcast%' AND s.ZCONTACTJID != '0@s.whatsapp.net'
            GROUP BY s.Z_PK"""):
        name = name.strip()
        if first < since:
            before[name.lower()] = day(last or first)
        elif not is_family(name, cfg) and name.lower() not in cfg["owner_full_names"]:
            number = jid.split("@")[0]
            phone = "+" + number if jid.endswith("@s.whatsapp.net") and number.isdigit() else phones.get(name.lower(), "")
            new.append(person(name, day(first), f"WhatsApp ({count} msgs)", "whatsapp", phone=phone,
                              last_interaction_date=day(last or first)))
    return phones, by_first, new, before


def read_apple_contacts(cfg):
    """(people added recently, names added before, name by phone number)"""
    since, recent, before, by_phone = apple_time(cfg["since"]), {}, set(), {}
    pattern = Path(cfg["address_books"]).expanduser()
    root = Path(*[p for p in pattern.parts[:next((i for i, p in enumerate(pattern.parts) if "*" in p), len(pattern.parts))]])
    for book in sorted(root.glob(str(pattern.relative_to(root)))) if root != pattern else [pattern]:
        for first, last, created, phone, email in query(book, """
                SELECT r.ZFIRSTNAME, r.ZLASTNAME, r.ZCREATIONDATE, p.ZFULLNUMBER, e.ZADDRESS FROM ZABCDRECORD r
                LEFT JOIN ZABCDPHONENUMBER p ON p.ZOWNER = r.Z_PK LEFT JOIN ZABCDEMAILADDRESS e ON e.ZOWNER = r.Z_PK"""):
            name = f"{first or ''} {last or ''}".strip()
            if not name:
                continue
            if phone:
                by_phone.setdefault(last_digits(phone), name)
            if not first or created is None or is_family(name, cfg):
                continue
            if created < since:
                before |= {name.lower(), normalize(name)}
                continue
            c = recent.setdefault(name, person(name, day(created), "Apple Contacts", "apple-contacts"))
            if phone and not c["phone"]:
                c["phone"] = "+" + re.sub(r"\D", "", phone)
            c["email"] = c["email"] or email or ""
    return list(recent.values()), before, by_phone


def read_imessage(cfg, whatsapp_phones, apple_phones):
    """(people whose first iMessage is recent, last message by phone number). The name comes from the address books."""
    people, last_by_phone, since = [], {}, apple_time(cfg["since"]) * 1e9
    for phone, count, first, last in query(cfg["imessage_db"], """
            SELECT h.id, COUNT(m.rowid), MIN(m.date), MAX(m.date) FROM message m JOIN handle h ON m.handle_id = h.rowid
            GROUP BY h.rowid ORDER BY MIN(m.date)"""):
        if not phone.startswith("+") or len(phone) < 11 or count < 2:
            continue  # short codes, email handles and one-off verification codes
        last_by_phone[last_digits(phone)] = day(last / 1e9)
        if first < since:
            continue
        known = next((n.title() for n, p in whatsapp_phones.items() if p and phone.endswith(p.lstrip("+"))), "")
        name = known or apple_phones.get(last_digits(phone)) or phone
        if not is_family(name, cfg):
            people.append(person(name, day(first / 1e9), f"iMessage ({count} msgs)", "imessage", phone=phone,
                                 last_interaction_date=day(last / 1e9)))
    return people, last_by_phone


def read_connections(cfg):
    """LinkedIn's Connections.csv by name, as written and normalized. The file starts with a note, then the header."""
    path = cfg["data_dir"] / "linkedin_data" / "Connections.csv"
    if not path.is_file():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    header = next((i for i, line in enumerate(lines) if line.startswith("First Name,")), len(lines))
    found = {}
    for row in csv.DictReader(lines[header:]):
        row = {k: (v or "").strip() for k, v in row.items() if k}
        name = f'{row.get("First Name", "")} {row.get("Last Name", "")}'.strip()
        info = {"company": row.get("Company", ""), "job_title": row.get("Position", ""), "linkedin": row.get("URL", ""),
                "email": row.get("Email Address", ""), "since": row.get("Connected On", "")}
        found[name.lower()] = found[normalize(name)] = info
    return found


def read_linkedin(cfg, connections):
    """People you really talked to in LinkedIn messages: (personal conversations, cold outreach)."""
    path = cfg["data_dir"] / "linkedin_data" / "messages.csv"
    if not path.is_file():
        return [], []

    def is_owner(name):
        return any(a.lower() in name.lower() for a in cfg["owner_aliases"])

    talks = defaultdict(lambda: {"people": {}, "messages": []})
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            row = {k: (v or "").strip() for k, v in row.items() if k}
            talk = talks[row["CONVERSATION ID"]]
            for name, url in ((row["FROM"], row.get("SENDER PROFILE URL", "")), (row.get("TO", ""), row.get("RECIPIENT PROFILE URLS", ""))):
                if name and not is_owner(name):
                    talk["people"][name] = url or talk["people"].get(name, "")
            if row["DATE"] >= cfg["since"]:
                talk["messages"].append((row["DATE"], is_owner(row["FROM"]), row["CONTENT"].lower()))
    personal, cold = [], []
    for talk in talks.values():
        mine = [text for _, owner, text in talk["messages"] if owner]
        if not mine or not 1 <= len(talk["people"]) <= 2:
            continue
        answered = len(mine) < len(talk["messages"])
        if not answered and not any(w in " ".join(mine) for w in MET_IN_PERSON):
            continue  # a message nobody answered, with no sign that you met
        text = " ".join(t for _, _, t in talk["messages"])
        dates = sorted(d for d, _, _ in talk["messages"])
        for name, url in talk["people"].items():
            info = connections.get(name.lower(), {})
            c = person(name, dates[0][:10], "LinkedIn DM", "linkedin", last_interaction_date=dates[-1][:10],
                       linkedin=url or info.get("linkedin", ""), **{f: info.get(f, "") for f in ("company", "job_title", "email")})
            (cold if any(p in text for p in cfg["cold_message_patterns"]) else personal).append(c)
    return personal, cold


def read_json(cfg, name, default):
    path = cfg["data_dir"] / name
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def person_in_title(title, cfg, by_first):
    """(name, phone) of the person in "Coffee with Jane" or "Jane <> Sam", or None."""
    low = title.lower().strip()
    if any(s in low for s in cfg["skip_titles"]):
        return None
    me = "|".join(re.escape(a.lower()) for a in cfg["owner_aliases"]) or "owner"
    patterns = (r"(?:coffee|café|cafe|dinner|drinks|lunch|brunch|déjeuner|dîner)\s+(?:w/|with|avec)\s+(.+)",
                r"(?:coffee|café|cafe|dinner|drinks|brunch)\s+(.+)", r"(?:call|appel|chat)\s+(?:w/|with|avec)?\s*(.+)",
                rf"(.+?)\s*<>\s*(?:{me})", rf"(?:{me})\s*<>\s*(.+)", rf"(.+?)\s*/\s*(?:{me})", rf"(?:{me})\s*/\s*(.+)",
                rf"(.+?)\s*x\s+(?:{me})$", rf"(?:{me})\s+x\s+(.+)")
    found = next((m.group(1).strip() for m in (re.match(p, low) for p in patterns) if m), "")
    words = low.split()
    if not found and 1 <= len(words) <= 2 and words[0] in by_first:
        found = words[0]  # an event called just "Jane"
    if not found:
        return None
    options = by_first.get(found.split()[0], [])
    return next((o for o in options if found in o[0].lower()), options[0] if options else (found.title(), ""))


# --- Merging -------------------------------------------------------------------------------------

def fill(old, new, fields=FIELDS):
    for f in fields:
        old[f] = old.get(f) or new.get(f, "")


def add_context(old, new):
    if new["meeting_context"] and new["meeting_context"] not in old["meeting_context"]:
        old["meeting_context"] = f'{old["meeting_context"]} | {new["meeting_context"]}'.strip(" |")[:500]


def add(contacts, key, new):
    """Add someone under an email or a name. Already there: the oldest first meeting and the latest contact win."""
    key = key.lower().strip()
    if key not in contacts:
        contacts[key] = new
        return
    old = contacts[key]
    fill(old, new)
    add_context(old, new)
    old["first_met_date"] = min(filter(None, (old["first_met_date"], new["first_met_date"])), default="")
    old["last_interaction_date"] = max(old["last_interaction_date"], new["last_interaction_date"])
    old["interaction_count"] += new["interaction_count"]


def join(contacts, people, same, context=False, touch=True, fields=FIELDS):
    """Add each person, or complete the first contact that is the same one. Returns how many were new."""
    added = 0
    for new in people:
        old = next((c for c in contacts.values() if same(c, new)), None)
        if old is None:
            add(contacts, new["name"], new)
            added += 1
            continue
        fill(old, new, fields)
        if context:
            add_context(old, new)
        if touch:
            old["last_interaction_date"] = max(old["last_interaction_date"], new["last_interaction_date"])
            old["interaction_count"] += 1
    return added


def same_name(a, b):
    return a["name"].lower() == b["name"].lower() or normalize(a["name"]) == normalize(b["name"])


def same_person(a, b):
    """By name, email, or the last ten digits of a phone number."""
    digits = last_digits(a["phone"])
    return (same_name(a, b) or bool(a["email"]) and a["email"].lower() == b["email"].lower()
            or len(digits) >= 7 and digits == last_digits(b["phone"]))


def close_name(a, b):
    """LinkedIn adds titles and middle names, so one name inside the other is enough."""
    x, y = normalize(a["name"]), normalize(b["name"])
    return bool(x and y) and (x in y or y in x)


def is_known(c, cfg):
    names = {c["name"].lower(), normalize(c["name"])}
    return bool(names & cfg["already_known"]) and not names & cfg["already_known_but_keep"]


def tags(c, cfg):
    found, title = set(), c["job_title"].lower()
    if any(w in title for w in ("founder", "ceo")):
        found.add("Founder")
    elif any(w in title for w in ("investor", "partner", "vc", "venture", "capital")):
        found.add("Investor")
    found |= {tag for tag, names in cfg["company_tags"].items() if c["company"].lower() in [n.lower() for n in names]}
    found |= {tag for tag, words in cfg["context_tags"].items()
              if any(w.lower() in f'{c["meeting_context"]} {c["company"]}'.lower() for w in words)}
    return sorted(found | ({"Has Phone"} if c["phone"] else set()) | ({"Has Email"} if c["email"] else set()))


def build(cfg):
    """Every source, merged into one list of people."""
    contacts = {}
    phones, by_first, whatsapp, whatsapp_before = read_whatsapp(cfg)
    apple, apple_before, apple_phones = read_apple_contacts(cfg)
    connections = read_connections(cfg)

    for event, date in read_calendar(cfg):
        if date < cfg["since"]:
            continue
        title, guests = event.get("summary", ""), []
        for guest in event.get("attendees", []):
            email = guest.get("email", "")
            if not email or guest.get("self") or any(x.lower() in email.lower() for x in cfg["exclude_emails"]):
                continue
            guests.append(email)
            name = guest.get("displayName") or name_from_email(email.split("@")[0])
            if not is_family(name, cfg):
                add(contacts, email, person(name, date, title, "calendar", email=email, phone=phones.get(name.lower(), ""),
                                            company=cfg["domain_companies"].get(email.split("@")[-1].lower(), "")))
        found = None if guests else person_in_title(title, cfg, by_first)
        if found and not is_family(found[0], cfg):
            add(contacts, found[0], person(found[0], date, title, "calendar-title", phone=found[1]))
    print(f"Calendar: {len(contacts)}")

    print(f"WhatsApp: +{join(contacts, whatsapp, same_name, fields=('phone',))}")
    imessage, last_imessage = read_imessage(cfg, phones, apple_phones)
    print(f"iMessage: +{join(contacts, imessage, same_person, context=True, fields=('phone',))}")
    print(f"Apple Contacts: +{join(contacts, apple, same_person, touch=False)}")
    gmail = [person(g["name"], g.get("first_met_date", ""), g.get("context", "Gmail"), "gmail", email=g.get("email", ""),
                    company=g.get("company", "")) for g in read_json(cfg, "gmail_contacts.json", [])]
    print(f"Gmail: +{join(contacts, gmail, same_person, touch=False)}")
    personal, cold = read_linkedin(cfg, connections)
    print(f"LinkedIn: +{join(contacts, personal, close_name, context=True)}")
    # A cold message that became a real conversation somewhere else counts.
    rescued = {normalize(n) for n in read_json(cfg, "gmail_rescued.json", [])}
    kept = [c for c in cold if normalize(c["name"]) in rescued or any(same_name(c, old) for old in contacts.values())]
    join(contacts, kept, same_name, touch=False)
    print(f"Cold outreach left out: {len(cold) - len(kept)}")

    for c in contacts.values():
        if "." in c["name"] and " " not in c["name"] and "@" not in c["name"]:
            c["name"] = name_from_email(c["name"])
        c["name"] = re.sub(r"^[^\w+]+", "", c["name"]).strip()
    contacts = {k: c for k, c in contacts.items() if c["email"].lower() not in cfg["professional_emails"] and not is_known(c, cfg)}
    for keep, remove, name in cfg["merge"]:
        keep, remove = keep.lower(), remove.lower()
        if keep in contacts and remove in contacts:
            fold = contacts.pop(remove)
            fold["interaction_count"] = 0  # the same meetings, seen from two sources
            add(contacts, keep, fold)
            contacts[keep]["name"] = name
    renames = {k.lower(): v for k, v in cfg["rename"].items()}
    for c in contacts.values():
        fill(c, connections.get(c["name"].lower()) or connections.get(normalize(c["name"])) or {}, ("linkedin", "company", "job_title", "email"))
        c["name"] = renames.get(c["name"].lower().strip(), c["name"])
        c["tags"] = tags(c, cfg)
        # Someone you have known for years still counts as in touch when you wrote last week.
        c["last_interaction_date"] = max(c["last_interaction_date"], whatsapp_before.get(c["name"].lower(), ""),
                                         last_imessage.get(last_digits(c["phone"]), ""))
    people = sorted((c for c in contacts.values() if not is_known(c, cfg)), key=lambda c: c["name"].lower())
    flag_known(people, cfg, connections, whatsapp_before, apple_before)
    return people


def flag_known(people, cfg, connections, whatsapp_before, apple_before):
    """People who look older than `since`. Printed for you to decide, never removed."""
    for c in people:
        names, why = {c["name"].lower(), normalize(c["name"])}, []
        since = next((connections[n]["since"] for n in names if n in connections), "")
        try:
            if cfg["linkedin_known_before"] and dt.datetime.strptime(since, "%d %b %Y").strftime("%Y-%m-%d") < cfg["linkedin_known_before"]:
                why.append(f"LinkedIn since {since}")
        except ValueError:
            pass
        why += ["older WhatsApp messages"] * bool(names & whatsapp_before.keys()) + ["older Apple contact"] * bool(names & apple_before)
        if why and not names & cfg["already_known_but_keep"]:
            print(f'  Known before? {c["name"]}: {", ".join(why)}')


# --- Notion --------------------------------------------------------------------------------------

def notion(method, path, body=None):
    request = urllib.request.Request("https://api.notion.com/v1/" + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + os.environ["NOTION_API_KEY"], "Notion-Version": "2022-06-28",
                                              "Content-Type": "application/json"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                time.sleep(0.35)  # Notion allows about three requests per second
                return json.load(response)
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 4:
                raise SystemExit(f"Notion answered {e.code}: {e.read().decode(errors='replace')[:300]}")
            time.sleep(float(e.headers.get("Retry-After", 2)))


COLUMNS = {"Name": ("title", "name"), "Company": ("rich_text", "company"), "Job Title": ("rich_text", "job_title"), "Email": ("email", "email"),
           "Phone": ("phone_number", "phone"), "LinkedIn": ("url", "linkedin"), "Notes": ("rich_text", "notes"),
           "Meeting Context": ("rich_text", "meeting_context"), "First Met Date": ("date", "first_met_date"),
           "Last Interaction": ("date", "last_interaction_date"), "Interactions": ("number", "interaction_count"), "Tags": ("multi_select", "tags")}


def to_notion(c):
    props = {}
    for column, (kind, field) in COLUMNS.items():
        value = c.get(field)
        if value in (None, "", []):
            continue
        if kind in ("title", "rich_text"):
            props[column] = {kind: [{"text": {"content": str(value)[:2000]}}]}
        elif kind == "date":
            props[column] = {"date": {"start": value}}
        else:
            props[column] = {kind: [{"name": t} for t in value] if kind == "multi_select" else value}
    return props


def from_notion(page):
    c = {}
    for column, (kind, field) in COLUMNS.items():
        value = page["properties"].get(column, {}).get(kind)
        if kind in ("title", "rich_text"):
            value = "".join(t["plain_text"] for t in value or [])
        elif kind == "multi_select":
            value = [t["name"] for t in value or []]
        c[field] = value or ""
    return c


def sync(people, cfg, previous):
    """Update Notion in place. What you typed there wins, and a person you deleted there stays deleted."""
    base, pages, body = f'databases/{cfg["notion_database_id"]}', {}, {"page_size": 100}
    missing = {n: {kind: {}} for n, (kind, _) in COLUMNS.items() if kind != "title" and n not in notion("GET", base)["properties"]}
    if missing:
        notion("PATCH", base, {"properties": missing})
    while True:
        answer = notion("POST", base + "/query", body)
        for page in answer["results"]:
            pages.setdefault(from_notion(page)["name"].lower(), page)
        if not answer.get("has_more"):
            break
        body["start_cursor"] = answer["next_cursor"]

    path = cfg["data_dir"] / "crm_suppressed.json"
    suppressed = {n.lower() for n in read_json(cfg, path.name, [])}
    if pages:
        suppressed |= previous - set(pages)
        path.write_text(json.dumps(sorted(suppressed), indent=1, ensure_ascii=False), encoding="utf-8")
    people = [c for c in people if c["name"].lower() not in suppressed]
    for c in people:
        page = pages.get(c["name"].lower())
        if page:
            theirs = from_notion(page)
            c.update({f: theirs[f] for f in FIELDS if theirs[f]})
            c["tags"] = sorted({*c["tags"], *theirs["tags"]})
            notion("PATCH", f'pages/{page["id"]}', {"properties": to_notion(c)})
        else:
            notion("POST", "pages", {"parent": {"database_id": cfg["notion_database_id"]}, "properties": to_notion(c)})
    updated = sum(c["name"].lower() in pages for c in people)
    print(f"Notion: {updated} updated, {len(people) - updated} added, {len(suppressed)} left out because you deleted them there")
    return people


# --- Run -----------------------------------------------------------------------------------------

def follow_ups(people, days, today):
    """(days since the last contact, person), the longest silence first."""
    quiet = [((today - dt.date.fromisoformat(c["last_interaction_date"])).days, c) for c in people if c["last_interaction_date"]]
    return sorted((q for q in quiet if q[0] >= days), key=lambda q: -q[0])


def main(argv=None, today=None):
    options = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_argument("--sync", action="store_true", help="update the Notion database")
    options.add_argument("--config", help="path to crm_private.json")
    args = options.parse_args(argv)
    cfg = load_config(args.config)
    if args.sync and not (os.environ.get("NOTION_API_KEY") and cfg["notion_database_id"]):
        raise SystemExit("--sync needs NOTION_API_KEY in the environment and notion_database_id in crm_private.json")
    people = build(cfg)
    if args.sync:
        # Written only after a sync, so that it says what Notion held the last time.
        previous = {n.lower() for n in read_json(cfg, "crm_synced_names.json", [])}
        people = sync(people, cfg, previous)
        (cfg["data_dir"] / "crm_synced_names.json").write_text(json.dumps([c["name"] for c in people], ensure_ascii=False), encoding="utf-8")
    (cfg["data_dir"] / "crm_contacts.json").write_text(json.dumps(people, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\n{len(people)} people in crm_contacts.json")
    quiet = follow_ups(people, cfg["follow_up_days"], today or dt.date.today())
    print(f'{len(quiet)} to write to, no contact for {cfg["follow_up_days"]} days or more:')
    for days, c in quiet[:20]:
        print(f'  {days:>4} days  {c["name"]}' + (f' ({c["company"]})' if c["company"] else ""))


if __name__ == "__main__":
    main()
