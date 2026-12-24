# Personal CRM

Who did I meet, when did we last talk, and who should I write to?

When I moved to San Francisco in March 2026, I was juggling intros from events, DMs and coffee chats across my calendar, WhatsApp, iMessage and LinkedIn, and a spreadsheet wasn't cutting it. This script reads them all, merges them into one list of people, and keeps a Notion database up to date.

One Python file, standard library only. Reading WhatsApp and iMessage needs a Mac.

## Try it

On made-up people, without touching your data:

```bash
git clone https://github.com/tricomte/personal-crm && cd personal-crm
python3 demo.py
```

```
13 people in crm_contacts.json
10 to write to, no contact for 21 days or more:
    51 days  Lina Park
    41 days  Gina Mail (Gamma)
    40 days  Priya
    ...
```

## Who gets in

| Source | Who |
|---|---|
| Calendar | Everyone invited with you. When nobody is, the name in "Coffee with Jane" or "Jane <> Sam" |
| WhatsApp, iMessage | People whose first message came after your start date |
| Apple Contacts | People you added after it |
| LinkedIn export | People who answered you, or who you told "nice meeting you" |
| Gmail | A short list you write yourself, in `gmail_contacts.json` |

The same person in four places becomes one line: matched by email, phone or name, with the oldest first meeting and the latest contact.

## What I learned

* **What you type in Notion wins.** The sync fills the gaps and never overwrites you.
* **Someone you delete in Notion stays deleted.** In my first version they came back at the next run, because the script overwrote its own list before comparing with it. There is a [test](test_build_crm.py) for that now.
* **People you already knew are flagged, and you decide.** An old WhatsApp thread or a LinkedIn connection from 2020 says you didn't just meet.
* **Cold outreach stays out,** unless you also know the person from somewhere else.
* **Your rules are data.** Who to merge, who to rename, who to ignore: it all sits in a private file, never in the code.

## Use it on your own life

1. Copy the config and fill it in. Leave a path empty and that source is skipped.

   ```bash
   cp crm_private.example.json crm_private.json
   ```

2. Put your exports in the `data_dir` you chose:
   * `cal_data_*.json`: events, as the Google Calendar API or a calendar connector returns them
   * `linkedin_data/messages.csv` and `Connections.csv`: from LinkedIn's "Get a copy of your data"
3. For WhatsApp and iMessage, give your terminal Full Disk Access in System Settings. Both are opened read-only.
4. Run it.

   ```bash
   python3 build_crm.py
   ```

5. For Notion, create an integration, share a database with it, set `notion_database_id`, then:

   ```bash
   export NOTION_API_KEY=...
   python3 build_crm.py --sync
   ```

It all runs on your computer. The only thing that leaves it is what `--sync` sends to your own Notion.

## What comes after

The CRM knows when we last talked. Who someone is, how we met and what we owe each other live in my [wiki](https://github.com/tricomte/personal-wiki).

[MIT](LICENSE)
