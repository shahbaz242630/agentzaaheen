"""Clearwater Accounting: a made-up firm of 40 people. Everything here is invented.

Clients appear only as numbers, as the firm's own rule asks: an agent never sees or writes a client's name.
"""
# ruff: noqa: E501  # prose: a sentence is easier to read and correct in one piece

from __future__ import annotations

from desk.portal.samples.parts import (
    WEEK,
    WORKDAYS,
    Advice,
    Agent,
    Answer,
    Asked,
    Business,
    CardOf,
    Chain,
    Correction,
    Every,
    Flag,
    Folder,
    Lesson,
    Number,
    Outage,
    Proposal,
    Provider,
    Review,
    Round,
    Say,
    Scout,
    Talk,
    When,
    Work,
)  # fmt: skip

SITE = "https://clearwater-accounting.example"
READY = Review("ready", "Every date and count is in the file it names.")

HEAD = Agent(
    role="head-of-operations",
    title="Head of Operations",
    cap=1_500,
    cost=52,
    minutes=6,
    model="Claude Sonnet",
    asked=(
        Asked(
            "Which three client files should the Tuesday meeting talk about?",
            When(1, "16:10"),
            Answer(
                "Files 0418, 0227 and 0533",
                "- **0418**: the VAT return is due in 6 days and the bank statements are still missing. Two reminders went "
                "out [1]\n- **0227**: moved to a new accountant in week two; nobody wrote down who signs [2]\n- **0533**: "
                "three questions from the client wait for longer than our own rule of two working days [1]\n\n"
                "Everything else is on time.",
                ("folder: work/deadlines.csv", "folder: work/handover.csv"),
            ),
        ),
    ),
)

DEADLINES = Agent(
    role="compliance-checker",
    title="Deadline Checker",
    cap=900,
    cost=24,
    minutes=7,
    asked=(
        Asked(
            "Check that every client file has a signed engagement letter for this year.",
            When(3, "10:20"),
            Answer(
                "284 of 291 files have one; 7 do not",
                "**7 files have no signed letter for this year** [1]: 0119, 0204, 0227, 0361, 0402, 0533 and 0610.\n\nOur "
                "rule: no work begins without it [2]. In three of the seven (0204, 0402, 0610) hours are already booked, so "
                "those come first.",
                ("folder: work/letters.csv", "folder: rules/how-we-work.md"),
            ),
        ),
    ),
)

RESEARCH = Agent(
    role="research-competitors",
    title="Tax News Research",
    cap=1_000,
    cost=45,
    minutes=12,
    every=Every("05:10", WORKDAYS),
    task="Read the public pages on our source list for new tax and reporting rules. For each: what changed, from when, "
    "which kind of client it touches, and the page.",
    works=(
        Work(
            (
                Answer(
                    "One change touches our clients: a new form for small firms",
                    "**What changed:** the sample authority's page now asks small firms to file a short form of their accounts "
                    "together with the return [1].\n\n**From when:** periods that begin after the page's date.\n\n**Who:** about "
                    "**60 of our 291 files**, by turnover [2].\n\n**Not sure:** the page does not say whether a firm that files late "
                    "for the first time gets a warning or a fine. I found no second source, so please do not put it in a letter to "
                    "clients yet.",
                    ("https://tax-authority.example/news/short-form", "folder: work/files.csv"),
                ),
            ),
            Review(
                "ready",
                "It keeps what is known apart from what is not.",
            ),
            decision="board",
            unseen=True,
        ),
        Work(
            (
                Answer(
                    "No new rule; one page only changed its wording",
                    "One page on VAT refunds was rewritten in plainer words [1]. Compared line by line, no date, rate or condition "
                    "moved.",
                    ("https://tax-authority.example/vat/refunds",),
                ),
            ),
            READY,
            back=2,
            decision="board",
        ),
    ),
)

CONTENT = Agent(role="content-writer", title="Guide Writer", cap=1_000, cost=40, minutes=11)

ANALYTICS = Agent(
    role="analytics",
    title="Website Analytics",
    cap=400,
    cost=13,
    minutes=4,
    every=Every("06:40", ("monday", "wednesday", "friday")),
    task="Which pages bring people who ask for a quote? Two dated numbers for each claim.",
    works=(
        Work(
            (
                Answer(
                    "Two guides bring most of the quote requests",
                    "**1,904 visits and 23 quote requests** in the last 7 days [1].\n\n"
                    "- “Corporate tax for a new company”: 9 requests from 310 visits\n"
                    "- “What to bring to your first meeting”: 6 requests from 122 visits\n"
                    "- The first page: 2 requests from 840 visits\n\n**What it means:** a visitor who reads a guide asks for a quote "
                    "about 14 times as often as one who sees only the first page. The numbers are small, so look again in a month.",
                    ("supabase.read: site visits, last 7 days",),
                ),
            ),
            READY,
            decision="board",
            earlier=(
                Round(
                    Answer(
                        "Our guides are very successful",
                        "The guides bring many visitors and a lot of quote requests. We should "
                        "write more of them.",
                    ),
                    Review(
                        "needs_changes",
                        "There is no number in it.",
                        (
                            "Which guides, how many visits, how many requests?",
                            "Compare with the first page, or nobody can tell if it is a lot.",
                        ),
                    ),
                ),
            ),
            unseen=True,
        ),
        Work(
            (
                Answer(
                    "Half of all visitors read on a phone",
                    "51% used a phone in the last 7 days, 44% a month ago [1]. The quote form has 11 fields; on a phone, 6 of 10 who "
                    "start it stop at the seventh.",
                    ("supabase.read: site visits, last 30 days",),
                ),
            ),
            READY,
            back=1,
            decision="accepted",
        ),
    ),
)

MONITORING = Agent(
    role="monitoring",
    title="Uptime and Maintenance",
    cap=300,
    cost=9,
    minutes=3,
    every=Every("22:20"),
    task="Check the website, the client upload page, the certificates and the daily backup.",
    works=(
        Work(
            (
                Answer(
                    "All good: 5 pages, 2 certificates and the backup",
                    "- 5 of 5 pages answer; the client upload page takes 0.5 s [1]\n- Certificates: 71 and 83 days left [2]\n- "
                    "The backup ended at 21:14 and is about as large as yesterday's [3]\n\nNothing to do.",
                    ("uptime.read: 5 pages", "certs.read: 2 names", "healthchecks.read: daily-backup"),
                ),
            ),
            READY,
            decision="board",
        ),
        Work(
            (
                Answer(
                    "All good, and the backup is as large as it should be",
                    "- 5 of 5 pages answer [1]\n- The backup ended at 21:12: **4.1 GB, against 4.0 GB the day before** [2]\n\n"
                    "Nothing to do.",
                    ("uptime.read: 5 pages", "healthchecks.read: daily-backup"),
                ),
            ),
            READY,
            back=6,
            decision="board",
            earlier=(
                Round(
                    Answer(
                        "The backup is fine",
                        "The backup ran and everything is fine.",
                        ("healthchecks.read: daily-backup",),
                    ),
                    Review(
                        "needs_changes",
                        "A backup that ran can still be empty.",
                        ("How large is the backup, and how large was the one before?",),
                    ),
                ),
            ),
        ),
        Work(
            (
                Answer(
                    "The upload page was slow for an hour",
                    "The upload page took **3.8 s from 14:00 to 15:00**, against 0.5 s on other days [1]. Clients sent 26 files in that "
                    "hour, three times as many as usual [1].\n\n**Do next:** nothing now. If it comes back, a larger plan helps.",
                    ("uptime.read: 5 pages",),
                ),
            ),
            READY,
            back=7,
            decision="board",
            earlier=(
                Round(
                    Answer(
                        "The upload page is slow",
                        "Clients may find the upload page slow.",
                        ("uptime.read: 5 pages",),
                    ),
                    Review(
                        "needs_changes",
                        "It gives no time and no number.",
                        ("How slow, from when to when, and is it slow now?",),
                    ),
                ),
            ),
        ),
    ),
)

DEADLINE_WATCH = Chain(
    key="deadline-watch",
    name="Deadline watch",
    task="Go through all client files. List what is due within 10 working days and what is still missing for it. Then give "
    "the partners one page: who must do what today.",
    steps=("compliance-checker", "head-of-operations"),
    every=Every("06:15", (*WORKDAYS[1:], WEEK[6])),
    works=(
        Work(
            (
                Answer(
                    "17 returns due within 10 working days; 4 miss papers",
                    "**17 VAT returns** are due within 10 working days [1]. For 13 everything is here. **4 miss papers:** 0418, "
                    "0290, 0377 and 0512.",
                    ("folder: work/deadlines.csv",),
                ),
                Answer(
                    "Four files need a call today",
                    "**17 returns** are due within 10 working days, and 13 are ready to be checked [1]. These four are not:\n\n"
                    "1. **0418**, 6 days left: no bank statements. Two reminders went out, so this one needs a call\n"
                    "2. **0290**, 7 days left: one supplier invoice cannot be read\n3. **0377**, 8 days left: the client must "
                    "confirm the total\n4. **0512**, 9 days left: waiting for the partner's own signature\n\n**Work is spread "
                    "unevenly:** team B holds 9 of the 17, team A holds 3.",
                    ("folder: work/deadlines.csv", "folder: work/teams.csv"),
                ),
            ),
            READY,
            decision="board",
            earlier=(
                Round(
                    Answer(
                        "Some returns are due soon",
                        "17 returns are due soon and some clients have not sent everything. The teams should follow up with them.",
                        ("folder: work/deadlines.csv",),
                    ),
                    Review(
                        "needs_changes",
                        "A partner would have to ask three questions after reading it.",
                        (
                            "Which files, how many days are left, and what is missing?",
                            "Say which one needs a call and which one only a reminder.",
                        ),
                    ),
                ),
            ),
        ),
        Work(
            (
                Answer(
                    "15 returns due; 2 miss papers",
                    "15 VAT returns are due within 10 working days, 2 miss papers [1].",
                    ("folder: work/deadlines.csv",),
                ),
                Answer(
                    "Two files need a reminder, none needs a call",
                    "**0290** and **0466** each miss one invoice, with 8 and 9 days left [1]. A reminder is enough today.",
                    ("folder: work/deadlines.csv",),
                ),
            ),
            READY,
            back=1,
            decision="board",
        ),
        Work(
            (
                Answer(
                    "14 returns due; all papers are here",
                    "14 VAT returns are due within 10 working days, nothing is missing [1].",
                    ("folder: work/deadlines.csv",),
                ),
                Answer(
                    "Nothing is missing today",
                    "All 14 files are complete [1]. Two can go out as soon as a partner signs: 0151 "
                    "and 0408.",
                    ("folder: work/deadlines.csv",),
                ),
            ),
            READY,
            back=3,
            decision="board",
        ),
    ),
)

GUIDE = Chain(
    key="guide",
    name="Guide of the week",
    task="Choose the question clients ask most this week. Write a guide of at most 400 words in plain words, check it against "
    "our rules, and tell me whether it is ready for a partner to read.",
    steps=("research-competitors", "content-writer", "compliance-checker", "head-of-operations"),
    every=Every("09:30", ("tuesday", "thursday")),
    works=(
        Work(
            (
                Answer(
                    "The question of the week: which papers to keep, and for how long",
                    "14 of 63 questions this week were about keeping papers [1].",
                    ("folder: work/questions.csv",),
                ),
                Answer(
                    "Draft: which papers to keep",
                    "A guide of 340 words with one list.",
                    ("folder: rules/words.md",),
                ),
                Answer(
                    "The draft follows our rules; one sentence needs a source",
                    "“Digital copies are always enough” has no source. I ask to take it out [1].",
                    ("folder: rules/words.md",),
                ),
                Answer(
                    "Which papers to keep: a list for your desk",
                    "**Keep every paper that explains a number in your accounts.** If you are not sure, keep it.\n\n**The short "
                    "list**\n- Invoices you sent and invoices you paid\n- Bank statements of every account of the company\n- "
                    "Contracts: rent, staff, loans\n- Papers from customs for what you bring in\n\n**How to keep them**\n- One "
                    "folder for each month, one file for each paper\n- Name it: date, who, amount\n- Keep a second copy in "
                    "another place\n\n**How long?** Longer than most people think. Ask your accountant before you throw anything "
                    "away; we will tell you the date for your company.\n\n*This guide is general. It does not replace advice on "
                    "your own case.*",
                    ("folder: work/questions.csv", "folder: rules/words.md"),
                ),
            ),
            Review(
                "ready",
                "Plain, useful and careful: it sends the reader to us for the exact number of years.",
                ("Clients will act on it, so a partner should read it before it goes out.",),
            ),
            decision="accepted",
        ),
        Work(
            (
                Answer(
                    "The question of the week: the first meeting",
                    "11 of 58 questions were about it [1].",
                    ("folder: work/questions.csv",),
                ),
                Answer(
                    "Draft: your first meeting with us", "A guide of 210 words.", ("folder: rules/words.md",)
                ),
                Answer(
                    "The draft follows our rules",
                    "No promise, no name, no number without a source.",
                    ("folder: rules/words.md",),
                ),
                Answer(
                    "What to bring to your first meeting",
                    "Bring your trade licence, last year's accounts if there are any, and the last three bank statements. If one "
                    "is missing, come anyway: we will make a list together [1].",
                    ("folder: rules/how-we-work.md",),
                ),
            ),
            Review("ready", "Short and friendly. Nothing in it can be misread."),
            back=1,
            decision="accepted",
        ),
    ),
)

BUSINESS = Business(
    id="clearwater",
    name="Clearwater Accounting",
    summary="Accounting firm, 40 people",
    cap=5_000,
    agents=(HEAD, DEADLINES, RESEARCH, CONTENT, ANALYTICS, MONITORING),
    chains=(DEADLINE_WATCH, GUIDE),
    proposals=(
        Proposal(
            "partner-list",
            "head-of-operations",
            "the firm's calendar",
            "Remind Team B of two calls today",
            {
                "10:00": "Call client 0418: the bank statements are missing",
                "10:15": "Call client 0290: one invoice cannot be read",
            },
            When(0, "06:44"),
        ),
        Proposal(
            "letters",
            "compliance-checker",
            "the firm's calendar",
            "Remind the partners to sign three letters",
            {"When": "Tomorrow, 09:00", "Files": "0204, 0402 and 0610"},
            When(3, "10:40"),
            status="sent",
        ),
    ),
    lessons=(
        Lesson(
            "who-does-what",
            "head-of-operations",
            "For each file say what is missing, how many days are left, and whether it needs a call or a reminder.",
            "chain.review",
            (
                Correction(
                    "review",
                    When(0, "06:32"),
                    points=("Which files, how many days, and what is missing?",),
                    verdict="needs_changes",
                ),
                Correction("review", When(7, "06:32"), points=("Who must do it?",), verdict="needs_changes"),
            ),
        ),
        Lesson(
            "plain-words",
            "content-writer",
            "Write for a reader who never studied tax. Explain every special word once, or leave it out.",
            "draft.edited",
            (
                Correction(
                    "edit",
                    When(17, "13:00"),
                    before="Input VAT is recoverable subject to apportionment.",
                    after="You can often get back the VAT you paid. How much depends on what you sell.",
                ),
                Correction(
                    "edit",
                    When(21, "15:30"),
                    before="Please find below the applicable retention requirements.",
                    after="Here is what to keep.",
                ),
            ),
            status="active",
            since=When(16, "09:00"),
            helped=4,
        ),
        Lesson(
            "file-numbers",
            "compliance-checker",
            "Always write the file number, never the client's name.",
            "person.taught",
            status="active",
            since=When(22, "08:45"),
            helped=14,
        ),
    ),
    talks=(
        Talk(
            "short-form",
            "board",
            When(0, "05:31"),
            (
                Say(
                    "research-competitors",
                    "The new short form touches about 60 files. Should the Guide Writer prepare a letter to these "
                    "clients, for a partner to read? It would have to say that one point is still open.",
                    asks=True,
                ),
            ),
        ),
        Talk(
            "team-b",
            "team-office",
            When(0, "06:33"),
            (
                Say(
                    "head-of-operations",
                    "Team B holds 9 of the 17 returns that are due. Is that so every month?",
                    asks=True,
                ),
                Say(
                    "compliance-checker",
                    "In each of the last three months, yes: 8, 9 and 9. The files were shared out by client "
                    "number, not by date.",
                    after=2,
                ),
            ),
        ),
        Talk(
            "daily",
            "board",
            When(1, "06:35"),
            (
                Say(
                    "head-of-operations",
                    "Two files need a reminder, none needs a call. The upload page was used 31 times yesterday, "
                    "and all files arrived.",
                ),
            ),
        ),
        Talk(
            "weekly",
            "board",
            When(5, "06:35"),
            (
                Say(
                    "head-of-operations",
                    "This week 41 returns went out, all on time. The longest wait for a client's answer was four "
                    "days.",
                ),
            ),
        ),
        Talk(
            "phone-form",
            "team-growth",
            When(2, "06:52"),
            (
                Say(
                    "analytics",
                    "On a phone, 6 of 10 people who start the quote form stop at the seventh field. What does it ask?",
                    asks=True,
                ),
                Say(
                    "content-writer",
                    "The company's registration number. Few people know it by heart. A guide could say where to find "
                    "it.",
                    after=4,
                ),
            ),
        ),
        Talk(
            "words",
            "project",
            When(6, "14:20"),
            (
                Say(
                    None,
                    "Clients liked the last guide because it was short. Please keep them under 400 words.",
                ),
                Say("content-writer", "Noted. The task of the weekly chain says 400 words now.", after=1_150),
            ),
        ),
    ),
    cards=(
        CardOf(
            "work",
            "Client work",
            "Work folder",
            (
                Number("Returns due in 10 working days", "count", 17, 1, 2),
                Number("Miss papers", "count", 4, 0, 1),
                Number("Client files", "count", 291),
            ),
            flags=(
                Flag(
                    "File 0466 passed our own two-day rule for an answer.",
                    When(9, "06:22"),
                    until=When(8, "12:00"),
                ),
            ),
            notes=(("All returns of last week went out on time.", When(1, "18:00")),),
        ),
        CardOf(
            "analytics",
            "Website visits",
            "Analytics",
            (
                Number("Visits this week", "count", 1_904, 12, 60),
                Number("Asked for a quote", "count", 23, 0, 3),
            ),
        ),
        CardOf(
            "content",
            "Guides",
            "Agents",
            (
                Number("Guides on the website", "count", 26),
                Number("Questions from clients this week", "count", 63, 1, 5),
            ),
        ),
    ),
    outages=(Outage("The client upload page", When(16, "13:02"), 4),),
    pages=5,
    scout=Scout(
        "An accounting firm with 291 client files, a website with guides and an upload page for clients. The work turns "
        "around dates, so the agents that watch deadlines and missing papers matter most.",
        (
            Advice(
                "compliance-checker",
                True,
                "Deadlines, letters and rules are kept as files that can be compared every day.",
                ("work/deadlines.csv", "rules/how-we-work.md"),
            ),
            Advice(
                "head-of-operations",
                True,
                "Two teams share the files, and the partners need one short page.",
                ("work/teams.csv",),
            ),
            Advice(
                "research-competitors", True, "The guides depend on rules that change.", ("rules/sources.md",)
            ),
            Advice(
                "content-writer",
                True,
                "The website has 26 guides, and clients send about 60 questions a week.",
                ("site/guides/index.md", "work/questions.csv"),
            ),
            Advice("analytics", True, "Visits and quote requests are counted.", ("site/analytics.ts",)),
            Advice(
                "monitoring", True, "Clients send papers through an upload page.", ("site/upload/page.ts",)
            ),
            Advice("revenue-tracker", False, "No payment service was found: clients pay by bank transfer."),
        ),
        "Clearwater Accounting looks after the books and returns of 291 companies, with 40 people in two teams and four "
        "partners.\n\nWhat matters most: every return goes out on time, and every client hears from us within two working "
        "days.\n\nRules: write the file number, never a client's name. Never give tax advice in a guide; send the reader to "
        "us. A partner reads everything that goes to clients.",
        ("rules/how-we-work.md", "rules/words.md", "rules/sources.md"),
        When(26, "11:00"),
    ),
    repo="sample-clearwater/website",
    languages={"Astro": 143_000, "TypeScript": 97_400, "MDX": 126_800, "CSS": 38_100},
    providers=(
        Provider("github", "GitHub", "code", (".github/workflows/deploy.yml",)),
        Provider("cloudflare", "Cloudflare", "hosting", ("wrangler.toml",)),
        Provider("supabase", "Supabase", "data", ("package.json: @supabase/supabase-js",)),
        Provider("healthchecks", "Healthchecks", "monitoring", ("jobs/daily-backup.sh",)),
    ),
    folders=(
        Folder(
            "C:\\Clearwater\\Work",
            "our_server",
            {
                "work/deadlines.csv": "file,return,days_left,missing\n0418,VAT,6,bank statements\n0290,VAT,7,one invoice\n0377,VAT,8,client confirms total\n0512,VAT,9,partner signs\n0151,VAT,9,\n0408,VAT,10,\n0112,VAT,6,\n0137,VAT,6,\n0186,VAT,7,\n0233,VAT,7,\n0259,VAT,7,\n0318,VAT,8,\n0342,VAT,8,\n0455,VAT,9,\n0471,VAT,9,\n0588,VAT,10,\n0602,VAT,10,\n",
                "work/letters.csv": "file,signed_this_year\n0119,no\n0204,no\n0227,no\n0361,no\n0402,no\n0533,no\n0610,no\n0151,yes\nthe other 283 files,yes\n",
                "work/teams.csv": "team,returns_due\nA,3\nB,9\nPartners,5\n",
                "work/files.csv": "group,files\nsmall by turnover,60\nmiddle,174\nlarge,57\n",
                "work/handover.csv": "file,from,to,signs\n0227,team A,team B,\n",
                "work/questions.csv": "subject,this_week\nWhich papers to keep,14\nCorporate tax,12\nFirst meeting,9\nVAT refunds,8\n"
                "Other,20\n",
                "rules/how-we-work.md": "# How we work\n\nNo work begins without a signed engagement letter.\nA client hears from us "
                "within two working days.\nWe write file numbers, not names.\n",
                "rules/words.md": "# Words in our guides\n\nShort sentences. No Latin.\nNo promise and no number without a source.\n"
                "End with: this guide is general.\n",
                "rules/sources.md": "# Pages we follow\n\nThe tax authority's news page.\nThe ministry's page on company accounts.\n",
            },
            blocked=("work/clients-names.xlsx",),
            passages=(When(0, "06:20"), When(1, "06:20"), When(3, "10:24")),
        ),
    ),
)
