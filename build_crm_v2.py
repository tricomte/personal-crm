#!/usr/bin/env python3
"""
Personal CRM Builder v2
- Calendar attendees (>= March 16, 2026)
- Calendar event TITLES matched against known contacts
- WhatsApp new contacts (first message >= March 16, 2026)
- iMessage new contacts (first message >= March 16, 2026)
- LinkedIn DMs (personal conversations where you replied, post March 16)
- Deduplication + name cleanup + phone enrichment
"""

import csv, json, os, re, sqlite3, time, requests
from datetime import datetime
from collections import defaultdict

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_crm_private():
    path = os.environ.get(
        "CRM_PRIVATE_CONFIG",
        os.path.join(_SCRIPT_DIR, "crm_private.json"),
    )
    if not os.path.isfile(path):
        return {}
    with open(path) as f:
        return json.load(f)


_CRM = _load_crm_private()
DATA_DIR = os.path.abspath(
    os.environ.get("CRM_DATA_DIR", _CRM.get("data_dir", _SCRIPT_DIR))
)
LINKEDIN_DIR = os.path.join(DATA_DIR, "linkedin_data")

NOTION_TOKEN = os.environ.get("NOTION_API_KEY", "")
NOTION_HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Notion-Version": "2022-06-28",
    "Content-Type": "application/json",
}
DB_ID = os.environ.get("NOTION_DATABASE_ID", _CRM.get("notion_database_id", ""))

EXCLUDE_EMAIL = list(_CRM.get("exclude_email_domains", []))
FAMILY = list(_CRM.get("family_name_fragments", []))
PROFESSIONAL_EMAILS = set(_CRM.get("professional_emails", []))
PRE_EXISTING = {x.lower() for x in _CRM.get("pre_existing", []) if isinstance(x, str)}
PRE_EXISTING_OVERRIDE_KEEP = {
    x.lower() for x in _CRM.get("pre_existing_override_keep", []) if isinstance(x, str)
}
OWNER_ALIASES = list(_CRM.get("owner_aliases", []))
OWNER_FULL_NAMES_SKIP = {
    x.lower() for x in _CRM.get("owner_full_names_to_skip", []) if isinstance(x, str)
}
ADDITIONAL_EMAIL_EXCLUDE = list(_CRM.get("additional_email_exclude_substrings", []))
GMAIL_CONTEXT_DISPLAY = _CRM.get("gmail_context_display", "Gmail")


def _wa_contacts_db():
    p = os.environ.get("WHATSAPP_CONTACTS_DB") or _CRM.get("whatsapp_contacts_db", "")
    return p if p and os.path.isfile(p) else None


def _wa_chat_db():
    p = os.environ.get("WHATSAPP_CHAT_DB") or _CRM.get("whatsapp_chat_db", "")
    return p if p and os.path.isfile(p) else None


def _participant_is_owner(participant_name):
    pl = participant_name.lower()
    return any(a.lower() in pl for a in OWNER_ALIASES)


def _build_title_patterns(aliases):
    if not aliases:
        aliases = ["owner"]
    alt = "|".join(re.escape(a) for a in aliases)
    return [
        r"(?:coffee|café|cafe|dinner|drinks|lunch|brunch|déjeuner|dîner)\s+(?:w/|with|avec)\s+(.+)",
        r"(?:coffee|café|cafe|dinner|drinks|brunch)\s+(.+)",
        r"(?:call|appel|chat)\s+(?:w/|with|avec)?\s*(.+)",
        rf"(.+?)\s*<>\s*(?:{alt})",
        rf"(?:{alt})\s*<>\s*(.+)",
        rf"(.+?)\s*/\s*(?:{alt})",
        rf"(?:{alt})\s*/\s*(.+)",
        rf"(.+?)\s*x\s+(?:{alt})$",
        rf"(?:{alt})\s+x\s+(.+)",
    ]


CUTOFF = "2026-03-16"
MARCH_16_APPLE = 795398400
SKIP_TITLES = [
    "post on", "weekly", "kickoff", "gtm", "content creation", "social",
    "messe", "coaching", "cowork", "placeholder", "cold call",
    "extra mile", "workshop", "recap", "apply", "prepare", "rsvp",
    "visite", "pickup", "note end", "untitled", "podcast", "japan",
    "monaco", "thornton", "labeling", "arrival", "nvidia", "humanx",
    "agentic", "notion creator", "self healing", "easter",
    "interview", "tee shirt", "flat", "invitational", "mariage",
]
DOMAIN_MAP = {
    "prosus.com": "Prosus", "navan.com": "Navan", "teampicnic.com": "Picnic",
    "payfit.com": "PayFit", "doctolib.com": "Doctolib", "frenchfounders.com": "French Founders",
    "pigment.com": "Pigment", "hexa.com": "Hexa", "matis.club": "Matis",
    "nabla.com": "Nabla", "reecall.com": "Reecall", "reecall.co": "Reecall",
    "usepylon.com": "Pylon", "getrevox.com": "Revox",
    "circlemedical.com": "Circle Medical", "linear.app": "Linear",
    "omnidock.com": "Omnidock", "cursor.com": "Cursor",
    "docusign.com": "DocuSign", "elba.security": "Elba", "getnao.io": "Nao",
    "healthhero.com": "HealthHero", "bryantimmigration.com": "Bryant Immigration",
    "rpotential.ai": "RPotential",
}

TITLE_PATTERNS = _build_title_patterns(OWNER_ALIASES)


def normalize_name(name):
    """Normalize name for fuzzy matching: strip accents, titles, lowercase."""
    import unicodedata
    n = unicodedata.normalize('NFD', name.lower())
    n = ''.join(c for c in n if unicodedata.category(c) != 'Mn')  # strip accents
    n = re.sub(r'\b(dr|m\.d\.|md|prof|mr|mrs|ms)\b\.?', '', n)
    n = re.sub(r'\s+', ' ', n).strip()
    return n

def is_family(name):
    return any(f in name.lower() for f in FAMILY)

def is_excluded_email(email):
    return any(p in email.lower() for p in EXCLUDE_EMAIL)

def company_from_email(email):
    if "@" in email:
        return DOMAIN_MAP.get(email.split("@")[1].lower(), "")
    return ""

def clean_name_from_email(email_prefix):
    """Convert 'arthur.talpaert' to 'Arthur Talpaert'."""
    parts = re.split(r"[._-]", email_prefix)
    return " ".join(p.capitalize() for p in parts if p)


# ══════════════════════════════════════════════════════════════
# Load WhatsApp contacts (name → phone lookup)
# ══════════════════════════════════════════════════════════════
def load_whatsapp_lookup():
    path = _wa_contacts_db()
    if not path:
        return defaultdict(list), {}
    db = sqlite3.connect(path)
    by_first = defaultdict(list)
    by_full = {}
    for name, phone in db.execute("SELECT ZFULLNAME, ZPHONENUMBER FROM ZWAADDRESSBOOKCONTACT WHERE ZFULLNAME IS NOT NULL AND length(ZFULLNAME) > 0"):
        name = name.strip()
        phone = phone or ""
        by_first[name.split()[0].lower()].append({"full_name": name, "phone": phone})
        by_full[name.lower()] = phone
    db.close()
    return by_first, by_full


# ══════════════════════════════════════════════════════════════
# Load WhatsApp NEW contacts (first message >= March 16)
# ══════════════════════════════════════════════════════════════
def load_whatsapp_new_contacts(wa_by_full):
    path = _wa_chat_db()
    if not path:
        return []
    db = sqlite3.connect(path)
    cursor = db.execute("""
        SELECT cs.ZCONTACTJID, cs.ZPARTNERNAME, cs.ZMESSAGECOUNTER, cs.ZLASTMESSAGEDATE,
               (SELECT MIN(m.ZMESSAGEDATE) FROM ZWAMESSAGE m WHERE m.ZCHATSESSION = cs.Z_PK) as first_msg
        FROM ZWACHATSESSION cs
        WHERE cs.ZLASTMESSAGEDATE > ?
        AND cs.ZCONTACTJID NOT LIKE "%@g.us"
        AND cs.ZCONTACTJID NOT LIKE "%@newsletter"
        AND cs.ZCONTACTJID NOT LIKE "%broadcast%"
        AND cs.ZCONTACTJID != "0@s.whatsapp.net"
        AND cs.ZPARTNERNAME IS NOT NULL
        AND length(cs.ZPARTNERNAME) > 0
    """, (MARCH_16_APPLE,))

    contacts = []
    for jid, name, msg_count, last_msg, first_msg in cursor:
        if first_msg is None or first_msg < MARCH_16_APPLE:
            continue
        if is_family(name) or name.strip().lower() in OWNER_FULL_NAMES_SKIP:
            continue

        first_dt = datetime.fromtimestamp(first_msg + 978307200)
        last_dt = datetime.fromtimestamp(last_msg + 978307200) if last_msg else first_dt
        phone = ""
        if "@s.whatsapp.net" in jid:
            raw = jid.split("@")[0]
            if raw.isdigit():
                phone = "+" + raw
        if not phone:
            phone = wa_by_full.get(name.strip().lower(), "")

        contacts.append({
            "name": name.strip(),
            "phone": phone,
            "first_met_date": first_dt.strftime("%Y-%m-%d"),
            "last_interaction_date": last_dt.strftime("%Y-%m-%d"),
            "interaction_count": 1,
            "meeting_context": f"WhatsApp ({msg_count} msgs)",
        })
    db.close()
    return contacts


# ══════════════════════════════════════════════════════════════
# Extract person from event title
# ══════════════════════════════════════════════════════════════
def extract_person_from_title(title, wa_by_first):
    tl = title.lower().strip()
    for skip in SKIP_TITLES:
        if skip in tl:
            return None, None, None

    extracted = None

    # Try patterns
    for pattern in TITLE_PATTERNS:
        m = re.match(pattern, tl, re.IGNORECASE)
        if m:
            extracted = m.group(1).strip()
            break

    # Single/two-word title → check if known first name
    if not extracted:
        words = title.strip().split()
        if 1 <= len(words) <= 2:
            first = words[0].lower()
            if first in ["the", "a", "an", "le", "la", "les", "un", "une", "de", "du"]:
                return None, None, None
            if first in wa_by_first:
                extracted = words[0].strip()

    if not extracted:
        return None, None, None

    # Resolve against WhatsApp
    first = extracted.split()[0].lower()
    candidates = wa_by_first.get(first, [])

    if len(candidates) == 1:
        return extracted, candidates[0]["full_name"], candidates[0]["phone"]
    elif len(candidates) > 1:
        for c in candidates:
            if extracted.lower() in c["full_name"].lower() or c["full_name"].lower().startswith(extracted.lower()):
                return extracted, c["full_name"], c["phone"]
        return extracted, candidates[0]["full_name"], candidates[0]["phone"]

    return extracted, None, None


# ══════════════════════════════════════════════════════════════
# Load iMessage new contacts (first message >= March 16)
# ══════════════════════════════════════════════════════════════
def load_imessage_new_contacts(wa_by_full):
    db_path = os.path.expanduser("~/Library/Messages/chat.db")
    if not os.path.exists(db_path):
        return []
    try:
        db = sqlite3.connect(db_path)
    except Exception:
        return []

    march16_ns = MARCH_16_APPLE * 1000000000  # nanoseconds
    cursor = db.execute("""
        SELECT h.id, COUNT(m.rowid) as msg_count,
               MIN(m.date) as first_msg_raw,
               MAX(m.date) as last_msg_raw
        FROM message m
        JOIN handle h ON m.handle_id = h.rowid
        GROUP BY h.rowid
        HAVING first_msg_raw >= ?
        ORDER BY first_msg_raw ASC
    """, (march16_ns,))

    contacts = []
    for handle_id, msg_count, first_msg, last_msg in cursor:
        # Skip short codes (< 10 chars) and non-phone handles
        if not handle_id.startswith("+") or len(handle_id) < 11:
            continue
        # Skip single-message contacts (likely spam/verification)
        if msg_count < 2:
            continue

        first_dt = datetime.fromtimestamp(first_msg / 1e9 + 978307200)
        last_dt = datetime.fromtimestamp(last_msg / 1e9 + 978307200) if last_msg else first_dt
        phone = handle_id

        # Resolve name from WhatsApp contacts
        name = ""
        for wa_name, wa_phone in wa_by_full.items():
            if wa_phone and phone.endswith(wa_phone.lstrip("+")):
                name = wa_name.title()
                break
            if wa_phone == phone:
                name = wa_name.title()
                break

        if not name:
            # Try Apple Contacts (numbers may be formatted like "(504) 236-2750")
            try:
                import glob
                digits = re.sub(r'\D', '', phone)[-10:]  # last 10 digits
                ab_paths = glob.glob(os.path.expanduser("~/Library/Application Support/AddressBook/Sources/*/AddressBook-v22.abcddb"))
                for ab_path in ab_paths:
                    ab_db = sqlite3.connect(ab_path)
                    rows = ab_db.execute("""
                        SELECT r.ZFIRSTNAME, r.ZLASTNAME, p.ZFULLNUMBER
                        FROM ZABCDPHONENUMBER p
                        JOIN ZABCDRECORD r ON p.ZOWNER = r.Z_PK
                    """).fetchall()
                    ab_db.close()
                    for first, last, stored_num in rows:
                        stored_digits = re.sub(r'\D', '', stored_num or '')[-10:]
                        if stored_digits == digits:
                            name = f"{first or ''} {last or ''}".strip()
                            break
                    if name:
                        break
            except Exception:
                pass

        if not name:
            name = phone  # Fallback to phone number

        if is_family(name):
            continue

        contacts.append({
            "name": name,
            "phone": phone,
            "first_met_date": first_dt.strftime("%Y-%m-%d"),
            "last_interaction_date": last_dt.strftime("%Y-%m-%d"),
            "interaction_count": 1,
            "meeting_context": f"iMessage ({msg_count} msgs)",
        })
    db.close()
    return contacts


# ══════════════════════════════════════════════════════════════
# Load Apple Contacts created after March 16
# ══════════════════════════════════════════════════════════════
def load_apple_new_contacts():
    import glob as globmod
    ab_paths = globmod.glob(os.path.expanduser("~/Library/Application Support/AddressBook/Sources/*/AddressBook-v22.abcddb"))
    contacts = []
    seen = {}
    for ab_path in ab_paths:
        try:
            db = sqlite3.connect(ab_path)
            rows = db.execute("""
                SELECT r.ZFIRSTNAME, r.ZLASTNAME, r.ZCREATIONDATE, p.ZFULLNUMBER, e.ZADDRESS
                FROM ZABCDRECORD r
                LEFT JOIN ZABCDPHONENUMBER p ON p.ZOWNER = r.Z_PK
                LEFT JOIN ZABCDEMAILADDRESS e ON e.ZOWNER = r.Z_PK
                WHERE r.ZCREATIONDATE IS NOT NULL AND r.ZCREATIONDATE >= ?
                AND r.ZFIRSTNAME IS NOT NULL
            """, (MARCH_16_APPLE,)).fetchall()
            db.close()
            for first, last, created, phone, email in rows:
                full = f"{first or ''} {last or ''}".strip()
                if not full or is_family(full):
                    continue
                dt = datetime.fromtimestamp(created + 978307200)
                if full not in seen:
                    seen[full] = {"name": full, "created": dt, "phone": "", "email": ""}
                if phone and not seen[full]["phone"]:
                    seen[full]["phone"] = re.sub(r'[^\d+]', '', phone)
                    if not seen[full]["phone"].startswith("+"):
                        seen[full]["phone"] = "+" + seen[full]["phone"]
                if email and not seen[full]["email"]:
                    seen[full]["email"] = email
        except Exception:
            pass

    for name, info in seen.items():
        contacts.append({
            "name": info["name"],
            "phone": info["phone"],
            "email": info["email"],
            "first_met_date": info["created"].strftime("%Y-%m-%d"),
            "meeting_context": "Apple Contacts",
        })
    return contacts


# ══════════════════════════════════════════════════════════════
# Load LinkedIn DM contacts (personal conversations post March 16)
# ══════════════════════════════════════════════════════════════
def load_linkedin_contacts():
    msg_path = os.path.join(LINKEDIN_DIR, "messages.csv")
    conn_path = os.path.join(LINKEDIN_DIR, "Connections.csv")
    if not os.path.exists(msg_path):
        return []

    # Cold outreach patterns (sales / demo pitches you sent)
    COLD_PATTERNS = [
        "iteration speed", "improvement loop", "self improving",
        "think about iteration",
        "iteration loops", "feedback-to-improvement", "we cracked something",
        "helped a nasdaq", "7x their iteration", "basalt connects",
        "observability tool", "reads your traces",
        "schedule a demo", "our platform", "our solution",
        "real estate", "buying", "organisation commerciale",
        "pipeline", "recovered $",
        "calendly.com/basaltai", "applied for",
        "applied to", "ai engineer role",
    ]

    # Parse connections for company/position enrichment
    conn_info = {}
    if os.path.exists(conn_path):
        with open(conn_path, "r") as f:
            lines = f.readlines()
        header_idx = next((i for i, l in enumerate(lines) if l.startswith("First Name,")), None)
        if header_idx is not None:
            for row in csv.DictReader(lines[header_idx:]):
                full = "{} {}".format(row.get("First Name", "").strip(), row.get("Last Name", "").strip()).strip()
                conn_info[full.lower()] = {
                    "company": row.get("Company", "").strip(),
                    "position": row.get("Position", "").strip(),
                    "url": row.get("URL", "").strip(),
                    "email": row.get("Email Address", "").strip(),
                }

    # Parse messages — read BOTH FROM and TO to capture all participants
    conversations = defaultdict(lambda: {"participants": set(), "messages": [], "profile_urls": {}})
    with open(msg_path, "r") as f:
        for row in csv.DictReader(f):
            conv_id = row["CONVERSATION ID"]
            sender = row["FROM"].strip()
            recipient = row.get("TO", "").strip()
            content = row["CONTENT"].strip() if row["CONTENT"] else ""
            date_str = row["DATE"].strip()
            profile_url = row.get("SENDER PROFILE URL", "").strip()
            recipient_url = row.get("RECIPIENT PROFILE URLS", "").strip()
            conversations[conv_id]["participants"].add(sender)
            if recipient:
                conversations[conv_id]["participants"].add(recipient)
            conversations[conv_id]["messages"].append({"from": sender, "content": content, "date": date_str})
            if profile_url and not _participant_is_owner(sender):
                conversations[conv_id]["profile_urls"][sender] = profile_url
            if recipient_url and recipient and not _participant_is_owner(recipient):
                conversations[conv_id]["profile_urls"][recipient] = recipient_url

    # Keywords that indicate an actual in-person meeting happened
    MET_IN_PERSON = [
        "meeting you", "met you", "fun meeting", "nice meeting", "great meeting",
        "nice to meet", "great to meet", "good to meet",
        "let's stay in touch", "let's play", "let's grab", "let's get",
        "coffee", "café", "dinner", "drinks", "lunch", "poker", "tennis",
        "see you", "catch up",
    ]

    contacts = []
    cold_excluded = []
    for conv_id, conv in conversations.items():
        others = [p for p in conv["participants"] if not _participant_is_owner(p)]
        if not others:
            continue

        post_msgs = [m for m in conv["messages"] if m["date"] >= CUTOFF]
        if not post_msgs:
            continue

        # Must have at least one message from the owner
        owner_msgs = [m for m in post_msgs if _participant_is_owner(m["from"])]
        if not owner_msgs:
            continue

        # For one-way conversations (only owner sent), require evidence of in-person meeting
        other_msgs = [m for m in post_msgs if not _participant_is_owner(m["from"])]
        if not other_msgs:
            all_content_lower = " ".join(m["content"].lower() for m in owner_msgs)
            if not any(p in all_content_lower for p in MET_IN_PERSON):
                continue  # Skip generic one-way messages

        # Skip group conversations with 3+ other people
        if len(others) > 2:
            continue

        # Check for cold outreach
        all_content = " ".join(m["content"].lower() for m in post_msgs)
        is_cold = any(p in all_content for p in COLD_PATTERNS)

        dates = sorted(m["date"] for m in post_msgs)
        first_date = dates[0][:10]
        last_date = dates[-1][:10]

        for person in others:
            linkedin_url = conv["profile_urls"].get(person, "")
            info = conn_info.get(person.lower(), {})
            entry = {
                "name": person,
                "email": info.get("email", ""),
                "company": info.get("company", ""),
                "job_title": info.get("position", ""),
                "phone": "",
                "first_met_date": first_date,
                "last_interaction_date": last_date,
                "interaction_count": 1,
                "meeting_context": "LinkedIn DM",
                "linkedin": linkedin_url or info.get("url", ""),
                "notes": "",
                "source": "linkedin",
            }
            if is_cold:
                cold_excluded.append(entry)
            else:
                contacts.append(entry)

    return contacts, cold_excluded


# ══════════════════════════════════════════════════════════════
# Main
# ══════════════════════════════════════════════════════════════
def main():
    print("=" * 60)
    print("Personal CRM Builder v2")
    print("=" * 60)

    wa_by_first, wa_by_full = load_whatsapp_lookup()

    # ── Unified contacts dict (key = normalized identifier) ──
    contacts = {}

    def add_or_merge(key, data):
        """Add or merge into contacts dict."""
        key = key.lower().strip()
        if key in contacts:
            existing = contacts[key]
            # Merge: fill blanks
            for field in ["company", "phone", "linkedin", "email", "job_title"]:
                if data.get(field) and not existing.get(field):
                    existing[field] = data[field]
            # Append meeting context
            if data.get("meeting_context"):
                ctx = existing.get("meeting_context", "")
                new_ctx = data["meeting_context"]
                if new_ctx not in ctx:
                    existing["meeting_context"] = f"{ctx} | {new_ctx}".strip(" |")[:500]
            # Earlier date wins
            if data.get("first_met_date") and (not existing.get("first_met_date") or data["first_met_date"] < existing["first_met_date"]):
                existing["first_met_date"] = data["first_met_date"]
            # Last interaction: latest date wins
            if data.get("last_interaction_date"):
                if not existing.get("last_interaction_date") or data["last_interaction_date"] > existing["last_interaction_date"]:
                    existing["last_interaction_date"] = data["last_interaction_date"]
            # Interaction count: sum
            existing["interaction_count"] = existing.get("interaction_count", 0) + data.get("interaction_count", 0)
        else:
            contacts[key] = data.copy()

    # ── 1) Calendar: attendees ──
    cal_files = [
        f"{DATA_DIR}/cal_data_basalt.json",
        f"{DATA_DIR}/cal_data_personal.json",
    ]
    all_events = []
    for cf in cal_files:
        if not os.path.exists(cf):
            print(f"  WARNING: calendar data missing: {cf}")
            continue
        raw = json.load(open(cf))
        if isinstance(raw, list) and raw and "text" in raw[0]:
            all_events.extend(json.loads(raw[0]["text"]).get("events", []))
        elif isinstance(raw, dict) and "events" in raw:
            all_events.extend(raw["events"])
        elif isinstance(raw, list):
            all_events.extend(raw)

    attendee_count = 0
    for evt in all_events:
        start = evt.get("start", {})
        date = start.get("dateTime", start.get("date", ""))[:10]
        if date < CUTOFF:
            continue

        for att in evt.get("attendees", []):
            email = att.get("email", "")
            if not email or is_excluded_email(email):
                continue
            name = att.get("displayName", "")
            if not name:
                name = clean_name_from_email(email.split("@")[0])
            if is_family(name):
                continue

            meeting_title = evt.get("summary", "")
            key = email.lower()
            phone = wa_by_full.get(name.lower(), "")

            add_or_merge(key, {
                "name": name,
                "email": email,
                "company": company_from_email(email),
                "phone": phone,
                "first_met_date": date,
                "last_interaction_date": date,
                "interaction_count": 1,
                "meeting_context": meeting_title,
                "linkedin": "",
                "job_title": "",
                "notes": "",
                "source": "calendar",
            })
            attendee_count += 1

    print(f"\n[1] Calendar attendees: {len(contacts)} unique contacts")

    # ── 2) Calendar: title-based ──
    title_count = 0
    for evt in all_events:
        start = evt.get("start", {})
        date = start.get("dateTime", start.get("date", ""))[:10]
        if date < CUTOFF:
            continue

        # Skip events that already have external attendees
        attendees = evt.get("attendees", [])
        email_skip = EXCLUDE_EMAIL + ADDITIONAL_EMAIL_EXCLUDE
        external = [a for a in attendees if not any(s in a.get("email", "") for s in email_skip)]
        if external:
            continue

        title = evt.get("summary", "")
        extracted, wa_name, phone = extract_person_from_title(title, wa_by_first)
        if not extracted:
            continue
        if is_family(extracted) or (wa_name and is_family(wa_name)):
            continue

        resolved_name = wa_name or extracted.title()
        key = resolved_name.lower()

        add_or_merge(key, {
            "name": resolved_name,
            "email": "",
            "company": "",
            "phone": phone or "",
            "first_met_date": date,
            "last_interaction_date": date,
            "interaction_count": 1,
            "meeting_context": title,
            "linkedin": "",
            "job_title": "",
            "notes": "",
            "source": "calendar-title",
        })
        title_count += 1

    print(f"[2] Calendar title matches: {title_count} events → {len(contacts)} total contacts")

    # ── 3) WhatsApp new contacts ──
    wa_new = load_whatsapp_new_contacts(wa_by_full)
    wa_added = 0
    for wc in wa_new:
        key = wc["name"].lower()
        # Check if already exists (by name match in any existing contact)
        exists = False
        for k, existing in contacts.items():
            if existing["name"].lower() == key:
                exists = True
                # Enrich with phone and last interaction
                if wc.get("phone") and not existing.get("phone"):
                    existing["phone"] = wc["phone"]
                lid = wc.get("last_interaction_date", wc["first_met_date"])
                if lid and (not existing.get("last_interaction_date") or lid > existing["last_interaction_date"]):
                    existing["last_interaction_date"] = lid
                existing["interaction_count"] = existing.get("interaction_count", 0) + 1
                break

        if not exists:
            add_or_merge(key, {
                "name": wc["name"],
                "email": "",
                "company": "",
                "phone": wc.get("phone", ""),
                "first_met_date": wc["first_met_date"],
                "last_interaction_date": wc.get("last_interaction_date", wc["first_met_date"]),
                "interaction_count": 1,
                "meeting_context": wc["meeting_context"],
                "linkedin": "",
                "job_title": "",
                "notes": "",
                "source": "whatsapp",
            })
            wa_added += 1

    print(f"[3] WhatsApp new contacts: {wa_added} added → {len(contacts)} total contacts")

    # ── 3b) iMessage new contacts ──
    imsg = load_imessage_new_contacts(wa_by_full)
    imsg_added = 0
    for ic in imsg:
        key = ic["name"].lower()
        # Check if already exists
        exists = False
        for k, existing in contacts.items():
            if existing["name"].lower() == key or (ic.get("phone") and existing.get("phone") == ic["phone"]):
                exists = True
                if ic.get("phone") and not existing.get("phone"):
                    existing["phone"] = ic["phone"]
                # Append iMessage context
                ctx = existing.get("meeting_context", "")
                new_ctx = ic["meeting_context"]
                if new_ctx not in ctx:
                    existing["meeting_context"] = f"{ctx} | {new_ctx}".strip(" |")[:500]
                # Update last interaction
                lid = ic.get("last_interaction_date", ic["first_met_date"])
                if lid and (not existing.get("last_interaction_date") or lid > existing["last_interaction_date"]):
                    existing["last_interaction_date"] = lid
                existing["interaction_count"] = existing.get("interaction_count", 0) + 1
                break

        if not exists:
            add_or_merge(key, {
                "name": ic["name"],
                "email": "",
                "company": "",
                "phone": ic.get("phone", ""),
                "first_met_date": ic["first_met_date"],
                "last_interaction_date": ic.get("last_interaction_date", ic["first_met_date"]),
                "interaction_count": 1,
                "meeting_context": ic["meeting_context"],
                "linkedin": "",
                "job_title": "",
                "notes": "",
                "source": "imessage",
            })
            imsg_added += 1

    print(f"[3b] iMessage new contacts: {imsg_added} added → {len(contacts)} total contacts")

    # ── 3b2) Apple Contacts (created after March 16) ──
    apple_new = load_apple_new_contacts()
    apple_added = 0
    for ac in apple_new:
        key = ac["name"].lower()
        # Check if already exists by name or phone
        exists = False
        for k, existing in contacts.items():
            name_match = existing["name"].lower() == key or normalize_name(existing["name"]) == normalize_name(ac["name"])
            phone_match = False
            if ac.get("phone") and existing.get("phone"):
                ac_digits = re.sub(r'\D', '', ac["phone"])[-10:]
                ex_digits = re.sub(r'\D', '', existing["phone"])[-10:]
                phone_match = ac_digits == ex_digits and len(ac_digits) >= 7
            if name_match or phone_match:
                exists = True
                if ac.get("phone") and not existing.get("phone"):
                    existing["phone"] = ac["phone"]
                if ac.get("email") and not existing.get("email"):
                    existing["email"] = ac["email"]
                break

        if not exists:
            add_or_merge(key, {
                "name": ac["name"],
                "email": ac.get("email", ""),
                "company": "",
                "phone": ac.get("phone", ""),
                "first_met_date": ac["first_met_date"],
                "last_interaction_date": ac["first_met_date"],
                "interaction_count": 1,
                "meeting_context": ac["meeting_context"],
                "linkedin": "",
                "job_title": "",
                "notes": "",
                "source": "apple-contacts",
            })
            apple_added += 1

    print(f"[3b2] Apple Contacts new: {apple_added} added → {len(contacts)} total contacts")

    # ── 3b3) Gmail contacts (extracted by weekly task via MCP) ──
    gmail_contacts_path = os.path.join(DATA_DIR, "gmail_contacts.json")
    if os.path.exists(gmail_contacts_path):
        gmail_contacts = json.load(open(gmail_contacts_path))
        gmail_added = 0
        for gc in gmail_contacts:
            key = gc["name"].lower()
            exists = any(
                existing["name"].lower() == key or normalize_name(existing["name"]) == normalize_name(gc["name"])
                or (gc.get("email") and existing.get("email", "").lower() == gc["email"].lower())
                for existing in contacts.values()
            )
            if not exists:
                add_or_merge(key, {
                    "name": gc["name"],
                    "email": gc.get("email", ""),
                    "company": gc.get("company", ""),
                    "phone": "",
                    "first_met_date": gc.get("first_met_date", ""),
                    "last_interaction_date": gc.get("first_met_date", ""),
                    "interaction_count": 1,
                    "meeting_context": gc.get("context", GMAIL_CONTEXT_DISPLAY),
                    "linkedin": "",
                    "job_title": "",
                    "notes": "",
                    "source": "gmail",
                })
                gmail_added += 1
        print(f"[3b3] Gmail contacts: {gmail_added} added → {len(contacts)} total contacts")

    # ── 3c) LinkedIn DM contacts ──
    li_contacts, li_cold_excluded = load_linkedin_contacts()
    li_added = 0
    for lc in li_contacts:
        key = lc["name"].lower()
        norm_key = normalize_name(lc["name"])
        # Check if already exists by name (exact or normalized)
        exists = False
        for k, existing in contacts.items():
            existing_norm = normalize_name(existing["name"])
            if existing["name"].lower() == key or existing_norm == norm_key or norm_key in existing_norm or existing_norm in norm_key:
                exists = True
                # Enrich with LinkedIn URL and company
                if lc.get("linkedin") and not existing.get("linkedin"):
                    existing["linkedin"] = lc["linkedin"]
                if lc.get("company") and not existing.get("company"):
                    existing["company"] = lc["company"]
                if lc.get("email") and not existing.get("email"):
                    existing["email"] = lc["email"]
                if lc.get("job_title") and not existing.get("job_title"):
                    existing["job_title"] = lc["job_title"]
                # Append LinkedIn context
                ctx = existing.get("meeting_context", "")
                if "LinkedIn" not in ctx:
                    existing["meeting_context"] = f"{ctx} | LinkedIn DM".strip(" |")[:500]
                # Update last interaction
                lid = lc.get("last_interaction_date", lc["first_met_date"])
                if lid and (not existing.get("last_interaction_date") or lid > existing["last_interaction_date"]):
                    existing["last_interaction_date"] = lid
                existing["interaction_count"] = existing.get("interaction_count", 0) + 1
                break

        if not exists:
            add_or_merge(key, {
                "name": lc["name"],
                "email": lc.get("email", ""),
                "company": lc.get("company", ""),
                "job_title": lc.get("job_title", ""),
                "phone": "",
                "first_met_date": lc["first_met_date"],
                "last_interaction_date": lc.get("last_interaction_date", lc["first_met_date"]),
                "interaction_count": 1,
                "meeting_context": lc["meeting_context"],
                "linkedin": lc.get("linkedin", ""),
                "notes": "",
                "source": "linkedin",
            })
            li_added += 1

    print(f"[3c] LinkedIn DM contacts: {li_added} added → {len(contacts)} total contacts")

    # ── 3d) Rescue cold-filtered LinkedIn contacts that have personal follow-ups ──
    # If a cold LinkedIn outreach led to a personal email or
    # calendar event, the contact should be kept.
    # The gmail_rescued.json file is populated by the weekly task via Gmail MCP.
    rescued_path = os.path.join(DATA_DIR, "gmail_rescued.json")
    gmail_rescued = set()
    if os.path.exists(rescued_path):
        gmail_rescued = set(n.lower() for n in json.load(open(rescued_path)))

    # Also check if cold-excluded contacts already exist in another source
    rescued_count = 0
    for lc in li_cold_excluded:
        name_lower = lc["name"].lower()
        name_norm = normalize_name(lc["name"])
        # Rescue if: (1) in gmail_rescued, (2) already in contacts from another source
        in_other_source = any(
            existing["name"].lower() == name_lower or normalize_name(existing["name"]) == name_norm
            for existing in contacts.values()
        )
        in_gmail = name_lower in gmail_rescued or name_norm in gmail_rescued

        if in_other_source or in_gmail:
            key = name_lower
            exists = False
            for k, existing in contacts.items():
                if existing["name"].lower() == name_lower or normalize_name(existing["name"]) == name_norm:
                    exists = True
                    if lc.get("linkedin") and not existing.get("linkedin"):
                        existing["linkedin"] = lc["linkedin"]
                    if lc.get("company") and not existing.get("company"):
                        existing["company"] = lc["company"]
                    break
            if not exists:
                add_or_merge(key, lc)
                rescued_count += 1
            print(f"  Rescued from cold filter: {lc['name']} (personal follow-up found)")

    if li_cold_excluded:
        print(f"[3d] LinkedIn cold outreach: {len(li_cold_excluded)} excluded, {rescued_count} rescued")

    # ── 4) Clean names ──
    for key, c in contacts.items():
        name = c["name"]
        # If name looks like an email prefix, clean it
        if "." in name and " " not in name and "@" not in name:
            c["name"] = clean_name_from_email(name)
        # Remove leading emoji/special chars
        c["name"] = re.sub(r"^[^\w]+", "", c["name"]).strip()

    # ── 4b) Auto-detect pre-existing contacts ──
    # Signal 1: LinkedIn connection before Jan 2026
    # Signal 2: WhatsApp messages before March 16
    li_conn_dates = {}
    conn_path = os.path.join(LINKEDIN_DIR, "Connections.csv")
    if os.path.exists(conn_path):
        with open(conn_path, "r") as f:
            lines = f.readlines()
        header_idx = next((i for i, l in enumerate(lines) if l.startswith("First Name,")), None)
        if header_idx is not None:
            for row in csv.DictReader(lines[header_idx:]):
                full = "{} {}".format(row.get("First Name", "").strip(), row.get("Last Name", "").strip()).strip()
                ds = row.get("Connected On", "").strip()
                if ds:
                    try:
                        li_conn_dates[full.lower()] = datetime.strptime(ds, "%d %b %Y")
                    except ValueError:
                        pass

    wa_pre_names = set()
    try:
        wa_path = _wa_chat_db()
        if not wa_path:
            raise OSError("no whatsapp db")
        wa_db = sqlite3.connect(wa_path)
        for name, _ in wa_db.execute("""
            SELECT cs.ZPARTNERNAME, MIN(m.ZMESSAGEDATE)
            FROM ZWACHATSESSION cs JOIN ZWAMESSAGE m ON m.ZCHATSESSION = cs.Z_PK
            WHERE cs.ZPARTNERNAME IS NOT NULL AND length(cs.ZPARTNERNAME) > 0
            AND cs.ZCONTACTJID NOT LIKE '%@g.us'
            GROUP BY cs.Z_PK HAVING MIN(m.ZMESSAGEDATE) < ?
        """, (MARCH_16_APPLE,)):
            wa_pre_names.add(name.strip().lower())
        wa_db.close()
    except Exception:
        pass

    # Signal 3: Apple Contacts created before March 16
    apple_pre_names = set()
    try:
        import glob as globmod
        ab_paths = globmod.glob(os.path.expanduser("~/Library/Application Support/AddressBook/Sources/*/AddressBook-v22.abcddb"))
        for ab_path in ab_paths:
            ab_db = sqlite3.connect(ab_path)
            for first, last, created in ab_db.execute("""
                SELECT ZFIRSTNAME, ZLASTNAME, ZCREATIONDATE FROM ZABCDRECORD
                WHERE ZFIRSTNAME IS NOT NULL AND ZCREATIONDATE IS NOT NULL AND ZCREATIONDATE < ?
            """, (MARCH_16_APPLE,)):
                full = f"{first or ''} {last or ''}".strip().lower()
                if full:
                    apple_pre_names.add(full)
                    apple_pre_names.add(normalize_name(full))
            ab_db.close()
    except Exception:
        pass

    auto_flagged = []
    cutoff_li_date = datetime(2026, 1, 1)
    for key, c in contacts.items():
        name_lower = c["name"].lower()
        name_norm = normalize_name(c["name"])
        if name_lower in PRE_EXISTING or name_norm in PRE_EXISTING or name_lower in PRE_EXISTING_OVERRIDE_KEEP or name_norm in PRE_EXISTING_OVERRIDE_KEEP:
            continue
        li_date = li_conn_dates.get(name_lower) or li_conn_dates.get(name_norm)
        li_old = li_date and li_date < cutoff_li_date
        wa_old = name_lower in wa_pre_names or name_norm in wa_pre_names
        apple_old = name_lower in apple_pre_names or name_norm in apple_pre_names
        if li_old or wa_old or apple_old:
            reasons = []
            if li_old:
                reasons.append(f"LinkedIn {li_date.strftime('%b %Y')}")
            if wa_old:
                reasons.append("WhatsApp before Mar 16")
            if apple_old:
                reasons.append("Apple Contact pre-existing")
            auto_flagged.append((c["name"], reasons))

    if auto_flagged:
        print(f"\n[!] AUTO-DETECTED possible pre-existing contacts (not removed, review needed):")
        for name, reasons in auto_flagged:
            print(f"  ⚠ {name} — {', '.join(reasons)}")

    # ── 5) Filter out professional-only contacts ──
    filtered = {}
    removed = []
    for key, c in contacts.items():
        email = c.get("email", "").lower()
        name = c.get("name", "").lower()
        name_norm = normalize_name(c.get("name", ""))
        if email in PROFESSIONAL_EMAILS:
            removed.append(f"  [pro] {c['name']} ({email})")
            continue
        is_pre = name in PRE_EXISTING or name_norm in PRE_EXISTING
        is_override = name in PRE_EXISTING_OVERRIDE_KEEP or name_norm in PRE_EXISTING_OVERRIDE_KEEP
        if is_pre and not is_override:
            removed.append(f"  [pre-existing] {c['name']}")
            continue
        filtered[key] = c

    print(f"\n[5] Removed {len(removed)} professional/pre-existing contacts:")
    for r in removed:
        print(r)
    contacts = filtered

    # ── 6) Merge known duplicates ──
    # Each rule: (keep_key, remove_key, final_name)
    MERGE_RULES = [
        # JB De La Fage: calendar + WhatsApp (WhatsApp has "Faye" typo)
        ("jb@getrevox.com", "jean baptiste de la faye", "Jean-Baptiste De La Fage"),
        # Margaux B. (Nabla) + Margaux Benoit (WhatsApp)
        ("margauxb@nabla.com", "margaux benoit", "Margaux Benoit"),
        # André Woon: WhatsApp + calendar (email key)
        ("andré woon", "andre.j.woon@gmail.com", "André Woon"),
        # Emile Geeraert: calendar (Hexa) + WhatsApp
        ("emile@hexa.com", "emile geeraert", "Emile Geeraert"),
        # Karl Rafidimanana: WhatsApp + calendar (Linear)
        ("karl.rafidimanana@linear.app", "karl  rafidimanana", "Karl Rafidimanana"),
        # Pierre-Alexandre Kamienny: 3 entries → merge into one
        ("pierrealexandre.kam@gmail.com", "pierre alexandre  kamienny", "Pierre-Alexandre Kamienny"),
        ("pierrealexandre.kam@gmail.com", "pierre-alexandre kamienny", "Pierre-Alexandre Kamienny"),
        # Stan: calendar (Cursor) + title-based duplicate
        ("stan@cursor.com", "stan", "Stan"),
        # Stanislas Beckers is the same as Stan (Cursor)
        ("stan@cursor.com", "stanislas beckers", "Stanislas Beckers"),
        # Paul Joly: RPotential email + personal gmail (both Diablo Trail)
        ("paul@rpotential.ai", "paul.joly9659@gmail.com", "Paul Joly"),
    ]

    for keep_key, remove_key, final_name in MERGE_RULES:
        if keep_key in contacts and remove_key in contacts:
            src = contacts[remove_key]
            dst = contacts[keep_key]
            for field in ["phone", "email", "company", "linkedin"]:
                if src.get(field) and not dst.get(field):
                    dst[field] = src[field]
            if src.get("meeting_context"):
                ctx = dst.get("meeting_context", "")
                new_ctx = src["meeting_context"]
                if new_ctx not in ctx:
                    dst["meeting_context"] = f"{ctx} | {new_ctx}".strip(" |")[:500]
            if src.get("first_met_date") and (not dst.get("first_met_date") or src["first_met_date"] < dst["first_met_date"]):
                dst["first_met_date"] = src["first_met_date"]
            dst["name"] = final_name
            del contacts[remove_key]
            print(f"  Merged: {final_name}")

    # ── 6b) Merge LinkedIn duplicates ──
    # These arise because LinkedIn uses name keys while calendar uses email keys
    LI_MERGE_RULES = [
        # Claire Gouze: calendar (email key) + LinkedIn (name key)
        ("claire@getnao.io", "claire gouze", "Claire Gouze"),
        # Elea Bach: WhatsApp (no accent) + LinkedIn (with accent)
        ("elea bach", "eléa bach", "Eléa Bach"),
        # JB: merge after name fix creates a dup
        ("jb@getrevox.com", "jean-baptiste de la fage", "Jean-Baptiste De La Fage"),
        # Camille: calendar (email key) + LinkedIn (Dr ... M.D.)
        ("camille.francois-talpaert.ext@doctolib.com", "dr camille françois-talpaert m.d.", "Camille François-Talpaert"),
    ]
    for keep_key, remove_key, final_name in LI_MERGE_RULES:
        if keep_key in contacts and remove_key in contacts:
            src = contacts[remove_key]
            dst = contacts[keep_key]
            for field in ["phone", "email", "company", "linkedin"]:
                if src.get(field) and not dst.get(field):
                    dst[field] = src[field]
            if src.get("meeting_context"):
                ctx = dst.get("meeting_context", "")
                new_ctx = src["meeting_context"]
                if new_ctx not in ctx:
                    dst["meeting_context"] = f"{ctx} | {new_ctx}".strip(" |")[:500]
            if src.get("first_met_date") and (not dst.get("first_met_date") or src["first_met_date"] < dst["first_met_date"]):
                dst["first_met_date"] = src["first_met_date"]
            dst["name"] = final_name
            del contacts[remove_key]
            print(f"  Merged (LinkedIn): {final_name}")

    # Enrich ALL contacts with LinkedIn URLs from Connections.csv
    conn_path = os.path.join(LINKEDIN_DIR, "Connections.csv")
    if os.path.exists(conn_path):
        with open(conn_path, "r") as f:
            lines = f.readlines()
        header_idx = next((i for i, l in enumerate(lines) if l.startswith("First Name,")), None)
        if header_idx is not None:
            conn_map = {}
            for row in csv.DictReader(lines[header_idx:]):
                full = "{} {}".format(row.get("First Name", "").strip(), row.get("Last Name", "").strip()).strip()
                conn_map[full.lower()] = {
                    "url": row.get("URL", "").strip(),
                    "company": row.get("Company", "").strip(),
                    "position": row.get("Position", "").strip(),
                    "email": row.get("Email Address", "").strip(),
                }
                conn_map[normalize_name(full)] = conn_map[full.lower()]
            for key, c in contacts.items():
                name_lower = c["name"].lower()
                name_norm = normalize_name(c["name"])
                info = conn_map.get(name_lower) or conn_map.get(name_norm)
                if info:
                    if info["url"] and not c.get("linkedin"):
                        c["linkedin"] = info["url"]
                    if info["company"] and not c.get("company"):
                        c["company"] = info["company"]
                    if info["position"] and not c.get("job_title"):
                        c["job_title"] = info["position"]
                    if info["email"] and not c.get("email"):
                        c["email"] = info["email"]

    # Theo (Elba) + Theo Rouer (title-based, same phone) — keep Elba, drop title-based
    theo_cal = "theo@elba.security"
    theo_title = "theo rouer"
    if theo_cal in contacts and theo_title in contacts:
        src = contacts[theo_title]
        dst = contacts[theo_cal]
        if src.get("phone") and not dst.get("phone"):
            dst["phone"] = src["phone"]
        del contacts[theo_title]
        dst["name"] = "Théo"
        print("  Merged: Théo (Elba + title-based)")

    # Name fixes
    NAME_FIXES = {
        "audreypriscillamarquard": "Audrey Priscilla Marquard",
        "paul joly9659": "Paul Joly",
        "cesar rouer": "César Rouer",
        "gregoire  viasnoff": "Grégoire Viasnoff",
        "christopher robert": "Christopher Robert",
        "camille francois talpaert ext": "Camille François-Talpaert",
        "dr camille françois-talpaert m.d.": "Camille François-Talpaert",
        "carlota": "Carlota Armero",
        "candice": "Candice Pequegnot",
        "claire": "Claire Gouze",
        "shayan": "Shayan Zakerzadeh",
        "théo": "Théo Rouer",
        "theo": "Théo Rouer",
        "david garnek": "David Garnek",
        "eléa bach": "Eléa Bach",
        "eleonore sidos vicat": "Eléonore Sidos Vicat",
        "nicolas baudry 🍌": "Nicolas Baudry",
    }
    for key, c in contacts.items():
        clean = c["name"].lower().strip()
        if clean in NAME_FIXES:
            c["name"] = NAME_FIXES[clean]

    # ── 6c) Second filter pass — catch merged contacts that are pre-existing ──
    post_merge_removed = []
    for key in list(contacts.keys()):
        c = contacts[key]
        name = c.get("name", "").lower()
        name_norm = normalize_name(c.get("name", ""))
        is_pre = name in PRE_EXISTING or name_norm in PRE_EXISTING
        is_override = name in PRE_EXISTING_OVERRIDE_KEEP or name_norm in PRE_EXISTING_OVERRIDE_KEEP
        if is_pre and not is_override:
            post_merge_removed.append(c["name"])
            del contacts[key]
    if post_merge_removed:
        print(f"\n[6c] Post-merge filter removed {len(post_merge_removed)} pre-existing:")
        for n in post_merge_removed:
            print(f"  [pre-existing] {n}")

    # ── 7) Auto-tags ──
    FOUNDER_COMPANIES = {
        "kinro.ai", "revox", "nabla", "nao", "omnidock", "elba", "dashdoc",
        "kickmaker", "inbolt", "parley", "twill", "prolific machines inc.",
        "prop shop", "flow traders", "reecall",
    }
    INVESTOR_COMPANIES = {"anti fund", "alphastar capital", "hexa", "matis"}
    TECH_COMPANIES = {
        "snowflake", "shopify", "notion", "cursor", "palantir technologies",
        "doctolib", "pigment", "superhuman", "linear", "clay", "verily",
        "hg insights",
    }
    for key, c in contacts.items():
        tags = set()
        company = (c.get("company") or "").lower()
        job_title = (c.get("job_title") or "").lower()
        context = (c.get("meeting_context") or "").lower()

        # Role-based tags from job title
        if any(w in job_title for w in ["founder", "ceo", "co-founder", "cofounder"]):
            tags.add("Founder")
        elif any(w in job_title for w in ["investor", "partner", "vc", "venture", "capital"]):
            tags.add("Investor")
        # Company-based tags
        if company in FOUNDER_COMPANIES:
            tags.add("Founder")
        if company in INVESTOR_COMPANIES:
            tags.add("Investor")
        if company in TECH_COMPANIES:
            tags.add("Tech")
        # Community tags
        if "french founders" in context or "french founders" in company:
            tags.add("French Community")
        # Source-based
        if c.get("phone"):
            tags.add("Has Phone")
        if c.get("email"):
            tags.add("Has Email")

        c["tags"] = sorted(tags)

    print(f"\n[7] Auto-tagged {sum(1 for c in contacts.values() if c.get('tags'))} contacts")

    # ── 8) Upload to Notion ──
    final = sorted(contacts.values(), key=lambda c: c["name"].lower())

    # Save locally
    json.dump(final, open(f"{DATA_DIR}/crm_final_v2.json", "w"), indent=2, ensure_ascii=False)

    print(f"\n{'=' * 60}")
    print(f"Uploading {len(final)} contacts to Notion...")
    print(f"{'=' * 60}\n")

    # ── 8a) Read existing Notion pages — full two-way sync ──
    print("Reading existing Notion entries for two-way sync...")
    existing_pages = []
    has_more = True
    cursor = None
    while has_more:
        body = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        resp = requests.post(f"https://api.notion.com/v1/databases/{DB_ID}/query", headers=NOTION_HEADERS, json=body)
        data = resp.json()
        existing_pages.extend(data.get("results", []))
        has_more = data.get("has_more", False)
        cursor = data.get("next_cursor")

    # Extract ALL field values from each Notion page (user may have enriched any field)
    def extract_rt(props, field):
        arr = props.get(field, {}).get("rich_text", [])
        return arr[0]["plain_text"] if arr else ""

    notion_data = {}  # name_lower → {all fields from Notion}
    notion_names = set()
    for page in existing_pages:
        props = page.get("properties", {})
        title_arr = props.get("Name", {}).get("title", [])
        name = title_arr[0]["plain_text"] if title_arr else ""
        if not name:
            continue
        notion_names.add(name.lower())
        notion_data[name.lower()] = {
            "company": extract_rt(props, "Company"),
            "job_title": extract_rt(props, "Job Title"),
            "email": (props.get("Email", {}).get("email") or ""),
            "phone": (props.get("Phone", {}).get("phone_number") or ""),
            "linkedin": (props.get("LinkedIn", {}).get("url") or ""),
            "notes": extract_rt(props, "Notes"),
            "meeting_context": extract_rt(props, "Meeting Context"),
            "tags": [t["name"] for t in props.get("Tags", {}).get("multi_select", [])],
        }

    # ── 8a2) Detect manual deletions — respect them ──
    suppressed_path = os.path.join(DATA_DIR, "crm_suppressed.json")
    suppressed = set()
    if os.path.exists(suppressed_path):
        suppressed = set(n.lower() for n in json.load(open(suppressed_path)))

    # Load previous run's contact list to detect what was deleted from Notion
    prev_path = os.path.join(DATA_DIR, "crm_final_v2.json")
    if os.path.exists(prev_path) and existing_pages:
        prev_contacts = json.load(open(prev_path))
        prev_names = set(c["name"].lower() for c in prev_contacts)
        # Contacts that were uploaded last time but are no longer in Notion → user deleted them
        newly_deleted = prev_names - notion_names - suppressed
        if newly_deleted:
            suppressed.update(newly_deleted)
            json.dump(sorted(suppressed), open(suppressed_path, "w"), indent=2, ensure_ascii=False)
            print(f"  Detected {len(newly_deleted)} manual deletions — will not re-add:")
            for n in sorted(newly_deleted):
                print(f"    ✕ {n}")

    # Remove suppressed contacts from final list
    before_count = len(final)
    final = [c for c in final if c["name"].lower() not in suppressed]
    if len(final) < before_count:
        print(f"  Suppressed {before_count - len(final)} previously deleted contacts")

    # ── 8a3) Merge Notion values back — Notion wins for manually-enriched fields ──
    enriched_count = 0
    for c in final:
        nd = notion_data.get(c["name"].lower())
        if not nd:
            continue
        changed = False
        # For each field: if Notion has a value and script doesn't, or Notion value differs
        # from what script computed → Notion wins (user may have enriched it)
        for field in ["company", "job_title", "email", "phone", "linkedin", "notes"]:
            notion_val = nd.get(field, "")
            script_val = c.get(field, "")
            if notion_val and notion_val != script_val:
                c[field] = notion_val
                changed = True
        # Tags: union of auto-tags + any manual tags from Notion
        if nd.get("tags"):
            existing_tags = set(c.get("tags", []))
            existing_tags.update(nd["tags"])
            c["tags"] = sorted(existing_tags)
            changed = True
        if changed:
            enriched_count += 1

    if enriched_count:
        print(f"  Preserved enrichments for {enriched_count} contacts")

    # ── 8b) Ensure new DB columns exist ──
    new_props = {}
    db_resp = requests.get(f"https://api.notion.com/v1/databases/{DB_ID}", headers=NOTION_HEADERS)
    db_schema = db_resp.json().get("properties", {})
    if "Last Interaction" not in db_schema:
        new_props["Last Interaction"] = {"date": {}}
    if "Interactions" not in db_schema:
        new_props["Interactions"] = {"number": {"format": "number"}}
    if "Tags" not in db_schema:
        new_props["Tags"] = {"multi_select": {"options": []}}
    if "Job Title" not in db_schema:
        new_props["Job Title"] = {"rich_text": {}}
    if new_props:
        resp = requests.patch(f"https://api.notion.com/v1/databases/{DB_ID}", headers=NOTION_HEADERS,
                              json={"properties": new_props})
        if resp.status_code == 200:
            print(f"  Added new columns: {', '.join(new_props.keys())}")
        else:
            print(f"  WARNING: Could not add columns: {resp.status_code} {resp.text[:200]}")

    # ── 8c) Clear existing entries ──
    print("Clearing existing entries...")
    for page in existing_pages:
        requests.patch(f"https://api.notion.com/v1/pages/{page['id']}", headers=NOTION_HEADERS, json={"archived": True})
        time.sleep(0.15)
    print(f"  Cleared {len(existing_pages)} existing entries")

    # ── 8d) Upload contacts ──
    success = 0
    for i, c in enumerate(final):
        props = {"Name": {"title": [{"type": "text", "text": {"content": c["name"][:2000]}}]}}
        if c.get("company"):
            props["Company"] = {"rich_text": [{"type": "text", "text": {"content": c["company"]}}]}
        if c.get("job_title"):
            props["Job Title"] = {"rich_text": [{"type": "text", "text": {"content": c["job_title"]}}]}
        if c.get("email"):
            props["Email"] = {"email": c["email"]}
        if c.get("phone"):
            props["Phone"] = {"phone_number": c["phone"]}
        if c.get("first_met_date") and re.match(r"\d{4}-\d{2}-\d{2}", c["first_met_date"]):
            props["First Met Date"] = {"date": {"start": c["first_met_date"][:10]}}
        if c.get("last_interaction_date") and re.match(r"\d{4}-\d{2}-\d{2}", c["last_interaction_date"]):
            props["Last Interaction"] = {"date": {"start": c["last_interaction_date"][:10]}}
        if c.get("interaction_count"):
            props["Interactions"] = {"number": c["interaction_count"]}
        if c.get("meeting_context"):
            props["Meeting Context"] = {"rich_text": [{"type": "text", "text": {"content": c["meeting_context"][:2000]}}]}
        if c.get("linkedin") and c["linkedin"].startswith("http"):
            props["LinkedIn"] = {"url": c["linkedin"]}
        if c.get("notes"):
            props["Notes"] = {"rich_text": [{"type": "text", "text": {"content": c["notes"][:2000]}}]}
        if c.get("tags"):
            props["Tags"] = {"multi_select": [{"name": t} for t in c["tags"]]}

        resp = requests.post("https://api.notion.com/v1/pages", headers=NOTION_HEADERS, json={"parent": {"database_id": DB_ID}, "properties": props})
        if resp.status_code == 200:
            success += 1
            src = c.get("source", "?")
            lid = c.get("last_interaction_date", "")
            ic = c.get("interaction_count", 0)
            print(f"  [{i+1}/{len(final)}] {c['name']:35s} | {c.get('company',''):15s} | last:{lid:10s} | ×{ic} | {src}")
        else:
            print(f"  ERROR {c['name']}: {resp.status_code} {resp.text[:100]}")
        time.sleep(0.35)

    print(f"\n{'=' * 60}")
    print(f"Done! {success}/{len(final)} contacts uploaded")
    print(f"{'=' * 60}")

    # ── 9) Follow-up alerts ──
    today = datetime.now()
    stale_threshold = 21  # 3 weeks
    stale = []
    for c in final:
        lid = c.get("last_interaction_date", "")
        if not lid:
            stale.append((c["name"], "no date", c.get("company", "")))
            continue
        try:
            last_dt = datetime.strptime(lid[:10], "%Y-%m-%d")
            days_ago = (today - last_dt).days
            if days_ago >= stale_threshold:
                stale.append((c["name"], f"{days_ago}d ago", c.get("company", "")))
        except ValueError:
            pass

    if stale:
        stale.sort(key=lambda x: x[1], reverse=True)
        print(f"\n{'=' * 60}")
        print(f"⏰ FOLLOW-UP ALERTS — {len(stale)} contacts with no interaction in 3+ weeks:")
        print(f"{'=' * 60}")
        for name, age, company in stale:
            comp = f" ({company})" if company else ""
            print(f"  • {name}{comp} — last interaction: {age}")


if __name__ == "__main__":
    main()
