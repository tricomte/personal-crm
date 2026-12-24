"""Offline tests on made-up people: python3 test_build_crm.py"""
import csv
import datetime as dt
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import build_crm as crm  # noqa: E402


def apple(day, hour=12):
    return dt.datetime.fromisoformat(f"{day}T{hour:02}:00:00").timestamp() - crm.APPLE_EPOCH


def database(path, tables):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    for name, (columns, rows) in tables.items():
        db.execute(f"CREATE TABLE {name} ({columns})")
        db.executemany(f"INSERT INTO {name} VALUES ({','.join('?' * len(columns.split(',')))})", rows)
    db.commit()
    db.close()


def sheet(path, header, rows, before=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(before)
        csv.writer(f).writerows([header, *rows])


def make_life(home):
    """A small made-up life: a calendar, three address books, two message histories and a LinkedIn export."""
    data = home / "crm-data"
    data.mkdir(parents=True)

    def event(day, title, *guests):
        return {"start": {"dateTime": f"{day}T10:00:00Z"}, "summary": title,
                "attendees": [{"email": e, **({"displayName": n} if n else {})} for e, n in guests]}

    me = ("sam@mycompany.example", "Sam Owner")
    (data / "cal_data_work.json").write_text(json.dumps({"events": [
        event("2026-01-10", "Acme <> Sam", me, ("jane.doe@acme.example", "")),
        event("2026-02-01", "Second call", me, ("jane.doe@acme.example", ""), ("kim@mycompany.example", "Kim Colleague")),
        event("2026-02-03", "Intro", me, ("lm@example.com", "lea.martin")),
        event("2026-01-12", "Bank", me, ("account.manager@bank.example", "Bank Person")),
        event("2025-11-02", "Before", me, ("too.early@acme.example", "Too Early"))]}))
    (data / "cal_data_home.json").write_text(json.dumps({"events": [
        event("2026-01-15", "Coffee with Zoe"), event("2026-01-16", "Dinner workshop"),
        event("2026-01-17", "Marco"), event("2026-01-18", "Dinner with Aunt Owner"),
        {**event("2026-01-20", "Priya <> Sam, trail run"), "attendees": [{"email": "sam.other@example.com", "self": True}]}]}))
    wa = home / "Library/Group Containers/group.net.whatsapp.WhatsApp.shared"
    database(wa / "ContactsV2.sqlite", {"ZWAADDRESSBOOKCONTACT": ("ZFULLNAME, ZPHONENUMBER", [
        ("Zoe B", "+14155550101"), ("Marco Rossi", "+14155550102"), ("Old Friend", "+14155550109"), ("Lina Park", "+14155550104")])})
    chats = [(1, "14155550101@s.whatsapp.net", "Zoe B", 12, apple("2026-01-14"), apple("2026-02-10")),
             (2, "14155550109@s.whatsapp.net", "Old Friend", 900, apple("2026-01-05"), apple("2026-02-11")),
             (3, "14155550102@s.whatsapp.net", "Marco Rossi", 40, apple("2025-06-01"), apple("2026-02-12")),
             (4, "123@g.us", "A group", 99, apple("2026-01-05"), apple("2026-02-12")),
             (5, "14155550105@s.whatsapp.net", "Noor", 5, apple("2026-01-22"), apple("2026-01-23")),
             (6, "14155550108@s.whatsapp.net", "Uncle Owner", 7, apple("2026-01-02"), apple("2026-02-12"))]
    database(wa / "ChatStorage.sqlite", {
        "ZWACHATSESSION": ("Z_PK, ZCONTACTJID, ZPARTNERNAME, ZMESSAGECOUNTER, ZLASTMESSAGEDATE", [(c[0], c[1], c[2], c[3], c[5]) for c in chats]),
        "ZWAMESSAGE": ("ZCHATSESSION, ZMESSAGEDATE", [(c[0], d) for c in chats for d in c[4:]])})
    database(home / "Library/Messages/chat.db", {
        "handle": ("id", [("+14155550104",), ("+14155550106",), ("22000",), ("+14155550107",), ("+14155550103",), ("+14155550105",)]),
        "message": ("handle_id, date", [(h, int(apple(d) * 1e9)) for h, d in (
            (1, "2026-01-08"), (1, "2026-01-09"), (2, "2026-01-11"), (2, "2026-01-30"), (3, "2026-01-08"), (3, "2026-01-09"), (4, "2026-01-08"),
            (5, "2025-05-01"), (5, "2026-02-20"), (6, "2026-01-24"), (6, "2026-01-28"))])})
    database(home / "Library/Application Support/AddressBook/Sources/X1/AddressBook-v22.abcddb", {
        "ZABCDRECORD": ("Z_PK, ZFIRSTNAME, ZLASTNAME, ZCREATIONDATE", [
            (1, "Theo", "Blanc", apple("2024-01-01")), (2, "Ines", "Costa", apple("2026-01-25")), (3, "Marco", "Rossi", apple("2025-05-01"))]),
        "ZABCDPHONENUMBER": ("ZOWNER, ZFULLNUMBER", [(1, "(415) 555-0106"), (2, "+1 415 555 0103")]),
        "ZABCDEMAILADDRESS": ("ZOWNER, ZADDRESS", [(2, "ines@costa.example")])})
    sheet(data / "linkedin_data/Connections.csv", ["First Name", "Last Name", "URL", "Email Address", "Company", "Position", "Connected On"], [
        ["Jane", "Doe", "https://linkedin.example/in/jane", "", "Acme Holding", "Founder & CEO", "12 Jan 2026"],
        ["Marco", "Rossi", "https://linkedin.example/in/marco", "", "Example Capital", "Principal", "03 Feb 2020"],
        ["Omar", "Haddad", "https://linkedin.example/in/omar", "omar@example.com", "Beta", "Engineer", "20 Jan 2026"]],
        before="Notes:\n\"A note LinkedIn puts first\"\n\n")
    sheet(data / "linkedin_data/messages.csv", ["CONVERSATION ID", "FROM", "TO", "DATE", "CONTENT", "SENDER PROFILE URL", "RECIPIENT PROFILE URLS"], [
        ["c1", "Sam Owner", "Omar Haddad", "2026-01-21 10:00:00 UTC", "Great to see your talk", "", "https://linkedin.example/in/omar"],
        ["c1", "Omar Haddad", "Sam Owner", "2026-01-22 10:00:00 UTC", "Thanks!", "https://linkedin.example/in/omar", ""],
        ["c2", "Sam Owner", "Cold Lead", "2026-01-21 10:00:00 UTC", "Want to schedule a demo?", "", ""],
        ["c2", "Cold Lead", "Sam Owner", "2026-01-22 10:00:00 UTC", "No thanks", "", ""],
        ["c3", "Sam Owner", "No Answer", "2026-01-21 10:00:00 UTC", "Hello", "", ""],
        ["c4", "Sam Owner", "Met Once", "2026-01-21 10:00:00 UTC", "Nice meeting you yesterday", "", ""],
        ["c7", "Sam Owner", "Last Year", "2025-05-21 10:00:00 UTC", "Great to meet you", "", ""],
        ["c7", "Last Year", "Sam Owner", "2025-05-22 10:00:00 UTC", "Likewise", "", ""],
        ["c5", "Seller", "Sam Owner", "2026-01-21 10:00:00 UTC", "Buy this", "", ""],
        ["c6", "Sam Owner", "Rescued Lead", "2026-01-21 10:00:00 UTC", "Schedule a demo?", "", ""],
        ["c6", "Rescued Lead", "Sam Owner", "2026-01-23 10:00:00 UTC", "Sure, email me", "", ""]])
    (data / "gmail_rescued.json").write_text('["Rescued Lead"]')
    (data / "gmail_contacts.json").write_text(json.dumps([{"name": "Gina Mail", "email": "gina@example.com", "company": "Gamma", "first_met_date": "2026-01-19"}]))
    return data


class FakeNotion:
    """The few calls the script makes, on a dict."""

    def __init__(self):
        self.pages, self.columns, self.calls = {}, {"Name": {}}, []

    def add(self, **fields):
        self.pages[str(len(self.pages))] = crm.to_notion({"name": "", **fields})

    def __call__(self, method, path, body=None):
        self.calls.append((method, path))
        if path.endswith("/query"):
            start = int(body.get("start_cursor", 0))
            pages = [{"id": i, "properties": self.read(p)} for i, p in list(self.pages.items())[start:start + 3]]
            return {"results": pages, "has_more": start + 3 < len(self.pages), "next_cursor": str(start + 3)}
        if path.startswith("databases/"):
            self.columns.update((body or {}).get("properties", {}))
            return {"properties": self.columns}
        if method == "POST":
            self.pages[str(len(self.pages))] = body["properties"]
        else:
            self.pages[path.split("/")[1]].update(body["properties"])

    @staticmethod
    def read(props):
        return {n: {k: [{"plain_text": t["text"]["content"]} for t in v] if k in ("title", "rich_text") else v for k, v in p.items()} for n, p in props.items()}

    def names(self):
        return sorted(p["Name"]["title"][0]["text"]["content"] for p in self.pages.values())


class CRM(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        self.data = make_life(self.home)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        for name in ("CRM_DATA_DIR", "CRM_PRIVATE_CONFIG"):
            os.environ.pop(name, None)
        self.cfg = crm.load_config(HERE / "crm_private.example.json")

    def build(self):
        self.printed = io.StringIO()
        with redirect_stdout(self.printed):
            people = crm.build(self.cfg)
        return {c["name"]: c for c in people}

    def test_who_is_in_and_who_is_not(self):
        self.assertEqual(sorted(self.build()), sorted([
            "Jane Doe", "Zoé Bernard", "Marco Rossi", "Priya", "Noor", "Lina Park", "Theo Blanc", "Ines Costa",
            "Gina Mail", "Omar Haddad", "Met Once", "Rescued Lead", "Lea Martin"]))
        # Left out: a colleague, the bank, family, an old friend, a group, a short code, a single message, a workshop,
        # anything before the start, a cold lead, a message nobody answered, a seller.

    def test_one_person_from_several_sources(self):
        people = self.build()
        zoe = people["Zoé Bernard"]
        self.assertEqual((zoe["phone"], zoe["first_met_date"], zoe["last_interaction_date"]), ("+14155550101", "2026-01-15", "2026-02-10"))
        jane = people["Jane Doe"]
        self.assertEqual((jane["company"], jane["interaction_count"], jane["last_interaction_date"]), ("Acme", 2, "2026-02-01"))
        self.assertEqual(jane["meeting_context"], "Acme <> Sam | Second call")
        self.assertEqual(jane["linkedin"], "https://linkedin.example/in/jane")
        self.assertEqual(people["Theo Blanc"]["phone"], "+14155550106")  # the name comes from Apple Contacts
        self.assertEqual(people["Ines Costa"]["email"], "ines@costa.example")

    def test_same_phone_is_the_same_person(self):
        self.assertEqual(self.build()["Noor"]["last_interaction_date"], "2026-01-28")  # iMessage only had the number

    def test_names_compare_without_accents_or_titles(self):
        self.assertEqual(crm.normalize("Dr. Zoé  Doe"), "zoe doe")

    def test_message_databases_are_read_only(self):
        path = self.home / "Library/Messages/chat.db"
        before = path.read_bytes()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(crm.query(path, "CREATE TABLE oops (x)"), [])
        self.assertEqual(path.read_bytes(), before)

    def test_last_contact_counts_older_conversations(self):
        people = self.build()
        self.assertEqual(people["Marco Rossi"]["last_interaction_date"], "2026-02-12")  # WhatsApp since 2025
        self.assertEqual(people["Ines Costa"]["last_interaction_date"], "2026-02-20")  # iMessage since 2025

    def test_merge_rule(self):
        self.cfg["merge"] = [["Noor", "Priya", "Noor Priya"]]
        people = self.build()
        self.assertNotIn("Priya", people)
        both = people["Noor Priya"]
        self.assertEqual((both["phone"], both["first_met_date"], both["interaction_count"]), ("+14155550105", "2026-01-20", 2))

    def test_tags(self):
        people = self.build()
        self.assertEqual(people["Jane Doe"]["tags"], ["Founder", "Has Email"])
        self.assertEqual(people["Marco Rossi"]["tags"], ["Has Phone", "Investor"])
        self.assertEqual(people["Priya"]["tags"], ["Running"])

    def test_people_you_knew_before_are_flagged_not_removed(self):
        self.assertIn("Marco Rossi", self.build())
        self.assertIn("Known before? Marco Rossi: LinkedIn since 03 Feb 2020, older WhatsApp messages, older Apple contact", self.printed.getvalue())

    def test_missing_sources_are_fine(self):
        shutil.rmtree(self.home / "Library")
        shutil.rmtree(self.data / "linkedin_data")
        self.assertIn("Jane Doe", self.build())

    def test_a_typo_in_the_config_stops_the_run(self):
        path = self.home / "bad.json"
        path.write_text('{"sinse": "2026-01-01"}')
        with self.assertRaises(SystemExit):
            crm.load_config(path)

    def test_follow_ups_longest_silence_first(self):
        people = list(self.build().values())
        quiet = crm.follow_ups(people, 21, dt.date(2026, 2, 14))
        self.assertEqual(quiet[0][0], max(d for d, _ in quiet))
        self.assertTrue(all(d >= 21 for d, _ in quiet))
        self.assertNotIn("Zoé Bernard", [c["name"] for _, c in quiet])

    # Notion

    def sync(self, fake, previous=()):
        with mock.patch.object(crm, "notion", fake), redirect_stdout(io.StringIO()):
            return crm.sync(list(self.build().values()), self.cfg, {n.lower() for n in previous})

    def test_sync_adds_then_updates_in_place(self):
        fake = FakeNotion()
        first = self.sync(fake)
        self.assertEqual(fake.names(), sorted(c["name"] for c in first))
        self.assertIn("Phone", fake.columns)  # missing columns are created
        count = len(fake.pages)
        second = self.sync(fake, [c["name"] for c in first])
        self.assertEqual((len(second), len(fake.pages)), (len(first), count))

    def test_what_you_typed_in_notion_wins(self):
        fake = FakeNotion()
        fake.add(name="Jane Doe", company="Acme Labs", notes="Met through Omar", tags=["Climbing"])
        fake.add(name="Someone I Added", notes="by hand")
        jane = next(c for c in self.sync(fake) if c["name"] == "Jane Doe")
        self.assertEqual((jane["company"], jane["notes"]), ("Acme Labs", "Met through Omar"))
        self.assertIn("Climbing", jane["tags"])
        self.assertIn("Someone I Added", fake.names())  # never touched

    def test_a_person_you_deleted_stays_deleted(self):
        fake = FakeNotion()
        first = [c["name"] for c in self.sync(fake)]
        gone = next(i for i, p in fake.pages.items() if p["Name"]["title"][0]["text"]["content"] == "Noor")
        del fake.pages[gone]
        fake.pages = {str(i): p for i, p in enumerate(fake.pages.values())}
        second = [c["name"] for c in self.sync(fake, first)]
        self.assertNotIn("Noor", second)
        self.assertNotIn("Noor", [c["name"] for c in self.sync(fake, second)])

    def test_an_empty_notion_never_suppresses_everyone(self):
        names = [c["name"] for c in self.sync(FakeNotion(), ["Jane Doe", "Noor"])]
        self.assertTrue({"Jane Doe", "Noor"} <= set(names))


if __name__ == "__main__":
    unittest.main()
