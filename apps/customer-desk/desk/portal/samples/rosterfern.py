"""Rosterfern: made-up staff rota software, sold by subscription, team of 6. Everything here is invented.

It is the one sample a visitor adds with "Add a project"; the others are there from the start.
Customers appear only as account numbers, as the business's own rule asks. One place costs USD 29 a month,
so every sum of money here is a number of places times 29.
"""
# ruff: noqa: E501  # prose: a sentence is easier to read and correct in one piece

from __future__ import annotations

from desk.portal.samples.parts import (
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
    Slip,
    Talk,
    When,
    Work,
)  # fmt: skip

READY = Review("ready", "Every number is in the source it names.")
SUBSCRIPTIONS = "folder: numbers/subscriptions.csv"
REFUSED_CARDS = "folder: numbers/refused-cards.csv"
QUIET = "folder: numbers/quiet-customers.csv"
QUESTIONS = "folder: support/questions.csv"

HEAD = Agent(
    role="head-of-operations",
    title="Head of Operations",
    cap=1_600,
    cost=50,
    minutes=6,
    model="Claude Sonnet",
    asked=(
        Asked(
            "What should the Monday meeting talk about? Three points at most.",
            When(2, "16:20"),
            Answer(
                "Trials, refused cards and the payroll export",
                "1. **Trials:** who publishes a first rota within two days pays three times as often. The welcome page could "
                "lead there [1]\n2. **Refused cards:** three customers, 6 places, **USD 174 a month** [2]\n3. **Payroll "
                "export:** asked for 11 times this week, more than anything we do not have yet [3]\n\nEverything else runs.",
                ("supabase.read: trials, last 60 days", REFUSED_CARDS, QUESTIONS),
            ),
        ),
    ),
)

REVENUE = Agent(
    role="revenue-tracker",
    title="Subscription Tracker",
    cap=700,
    cost=14,
    minutes=4,
    every=Every("05:20"),
    task="Monthly revenue, places that pay, and cards that were refused. Compare with a week ago and say what needs me.",
    works=(
        Work(
            (
                Answer(
                    "USD 11,194 a month, and three cards are still refused",
                    "- **USD 11,194 a month** from 214 customers with 386 places, USD 203 more than a week ago [1]\n- **Three "
                    "cards are still refused:** accounts 1042, 1117 and 1163, 6 places, **USD 174 a month** [2]\n\n**Do next:** "
                    "the automatic notice did not help these three. A personal reminder waits for your yes. Their rotas stay "
                    "as they are.",
                    ("revenue.read: stripe, last 60 days", REFUSED_CARDS),
                ),
            ),
            READY,
            decision="board",
        ),
        Work(
            (
                Answer(
                    "USD 11,136 a month; three of six refused cards are paid",
                    "- **USD 11,136 a month** from 384 places [1]\n- Six cards were refused in one day. **Three customers paid "
                    "after the automatic notice**, three did not yet [2]",
                    ("revenue.read: stripe, last 60 days", REFUSED_CARDS),
                ),
            ),
            READY,
            back=2,
            decision="board",
        ),
    ),
)

SUPPORT = Agent(
    role="support-triage",
    title="Customer Support",
    cap=1_500,
    cost=36,
    minutes=6,
    every=Every("21:40"),
    task="Sort today's questions from customers by subject and urgency. Quote the words behind each group, and say which "
    "answer is missing on the help page.",
    works=(
        Work(
            (
                Answer(
                    "9 new questions: four ask how two people swap a shift",
                    "**9 new questions, none urgent** [1]\n\n"
                    "- **Swapping a shift (4):** “Sara wants Omar's Friday. Do I delete both?” No: both press Swap, and the manager "
                    "says yes\n- **Payroll export (2):** we do not have it yet\n- **Invoices (2):** both found them on the "
                    "billing page\n- **Other (1)**\n\n**Missing on the help page:** how a swap works. A short text for it is "
                    "ready.",
                    (QUESTIONS,),
                ),
            ),
            READY,
            decision="board",
        ),
        Work(
            (
                Answer(
                    "7 new questions, one of them urgent and answered",
                    "**7 new questions** [1]. One was urgent: a café could not open its rota before the first shift. The browser "
                    "was out of date; a new one helped within 12 minutes.",
                    (QUESTIONS,),
                ),
            ),
            READY,
            back=1,
            decision="accepted",
        ),
        Work(
            (
                Answer(
                    "10 new questions: three about people who left",
                    "**10 new questions** [1]\n\n- **People who left (3):** “How do I take her off next week only?” Set a last "
                    "day; older rotas keep the name\n- **Payroll export (3)**\n- **Other (4):** no subject twice",
                    (QUESTIONS,),
                ),
            ),
            READY,
            back=6,
            decision="board",
            earlier=(
                Round(
                    Answer(
                        "10 new questions, some about staff",
                        "Ten questions came in. Some are about staff and most are easy to answer.",
                        (QUESTIONS,),
                    ),
                    Review(
                        "needs_changes",
                        "Nobody can answer a customer with this.",
                        ("What do they ask about staff, how many of them, and in whose words?",),
                    ),
                ),
            ),
        ),
        Work(
            (
                Answer(
                    "6 new questions: two cannot find the phone view",
                    "**6 new questions** [1]\n\n- **Phone view (2):** “Where is my week?” It is behind the small calendar at the "
                    "top\n- **Other (4):** no subject twice",
                    (QUESTIONS,),
                ),
            ),
            READY,
            back=7,
            decision="board",
            earlier=(
                Round(
                    Answer(
                        "6 new questions: the phone view does not work",
                        "Two customers cannot see their week on the phone, so the phone view is broken.",
                        (QUESTIONS,),
                    ),
                    Review(
                        "needs_changes",
                        "The questions do not say that.",
                        ("Both ask where it is. Quote them, and do not call it broken.",),
                    ),
                ),
            ),
        ),
    ),
)

ANALYTICS = Agent(
    role="analytics",
    title="Trials and Use",
    cap=700,
    cost=21,
    minutes=5,
    every=Every("05:50", ("tuesday", "friday")),
    task="What makes a trial become a customer, and what do customers use? Two dated numbers for each claim, and how sure "
    "you are.",
    works=(
        Work(
            (
                Answer(
                    "A first rota within two days: three times as many pay",
                    "**96 trials ended in the last 60 days, and 33 of them pay now** [1].\n\n"
                    "- First rota published within two days: 26 of 52 pay, **50%**\n- Later or never: 7 of 44 pay, **16%**\n\n"
                    "**What it means:** the first two days decide. The welcome page shows seven things to do; the rota is the "
                    "fifth.\n\n**How sure:** the difference is large, but people who are in a hurry to buy may also be quicker "
                    "to begin. Moving the rota to the first place would show it.",
                    ("supabase.read: trials, last 60 days",),
                ),
            ),
            Review("ready", "It says what the numbers cannot prove."),
            decision="board",
        ),
        Work(
            (
                Answer(
                    "Seven of ten rotas are read on a phone",
                    "**71% of all rotas were opened on a phone** in the last 30 days [1]. Managers write them on a computer: "
                    "88% of all changes come from there.",
                    ("supabase.read: use, last 30 days",),
                ),
            ),
            READY,
            back=1,
            decision="accepted",
        ),
    ),
)

CODE = Agent(
    role="code-reviewer",
    title="Code Reviewer",
    cap=1_000,
    cost=66,
    minutes=7,
    model="Claude Sonnet",
    asked=(
        Asked(
            "Two people got the same open shift on Tuesday. How can that happen?",
            When(1, "11:15"),
            Answer(
                "Both pressed Take in the same second, and the code asks before it writes",
                "**Where:** `src/shifts/take.ts` first reads whether the shift is free and then writes the name [1]. When two "
                "people press Take together, both read “free”, and the second name is added beside the first.\n\n**What "
                "would help:** write the name only if the shift is still free, in one step, and tell the second person that "
                "it is gone.\n\n**The missing test:** two people take the same shift at once [2].\n\nI review and explain. I do "
                "not change your code.",
                ("github.read: src/shifts/take.ts", "github.read: tests/shifts.test.ts"),
            ),
        ),
    ),
)

MONITORING = Agent(
    role="monitoring",
    title="Uptime and Maintenance",
    cap=300,
    cost=9,
    minutes=3,
    every=Every("04:35"),
    task="Check the app, the sign-in page, the shift reminders and the daily backup. Say what needs me and what does not.",
    works=(
        Work(
            (
                Answer(
                    "All good: 7 addresses, the reminders and the backup",
                    "- 7 of 7 addresses answer; a rota opens in 0.3 s [1]\n- Shift reminders went out every hour [2]\n- The backup "
                    "ended at 03:12: **2.6 GB, as large as the day before** [2]\n\nNothing to do.",
                    ("uptime.read: 7 addresses", "healthchecks.read: shift-reminders, daily-backup"),
                ),
            ),
            READY,
            decision="board",
        ),
        Work(
            (
                Answer(
                    "Shift reminders were 20 minutes late once",
                    "The reminders of 18:00 went out at 18:20 [1]. The message service was slow; at 19:00 all was on time again. "
                    "No reminder was lost.\n\n**Do next:** nothing now. Twice in one week would be a reason to ask the service.",
                    ("healthchecks.read: shift-reminders",),
                ),
            ),
            READY,
            back=3,
            decision="board",
        ),
    ),
)

CONTENT = Agent(role="content-writer", title="Content Writer", cap=500, cost=37, minutes=9)

MAY_LEAVE = Chain(
    key="may-leave",
    name="Customers who may leave",
    task="Find customers who stopped using Rosterfern, see whether they still pay and what they last asked us. Then give me "
    "one short page: whom to call today, and why.",
    steps=("analytics", "revenue-tracker", "support-triage", "head-of-operations"),
    every=Every("07:40", WORKDAYS),
    works=(
        Work(
            (
                Answer(
                    "11 customers published no rota for 14 days",
                    "11 of 214 customers, 17 places in all, published no rota for 14 days [1].",
                    (QUIET,),
                ),
                Answer(
                    "They pay USD 493 a month; two of them have a refused card",
                    "17 places are **USD 493 a month**. Accounts **1117** (2 places) and **1163** (3 places) also have a "
                    "refused card [1].",
                    (REFUSED_CARDS,),
                ),
                Answer(
                    "1117 waits for an answer from us",
                    "1117 asked twice for the payroll export and got no answer to the second question [1]. 1163 wrote nothing. "
                    "The other nine asked nothing this month.",
                    (QUESTIONS,),
                ),
                Answer(
                    "Two customers to call today: 1117 and 1163",
                    "**Call these two today.** Together they are 5 places, **USD 145 a month** [1].\n\n1. **1117**, 2 places: "
                    "asked twice for the payroll export, and we did not answer the second time [2]. Say honestly that we do "
                    "not have it yet\n2. **1163**, 3 places: no rota for 15 days and a refused card, but no question. Ask what "
                    "changed\n\n**The other nine** still pay and asked nothing. No call today; look again in a week.",
                    (REFUSED_CARDS, QUESTIONS),
                ),
            ),
            Review(
                "ready",
                "Two accounts, two reasons, and no promise about the export.",
                ("The calls are yours: no agent phones a customer.",),
            ),
            decision=None,
            earlier=(
                Round(
                    Answer(
                        "Eleven customers may leave",
                        "Eleven customers are not active. Offer all of them 20% off so that they stay.",
                        (QUIET,),
                    ),
                    Review(
                        "needs_changes",
                        "It gives money away without knowing why they are quiet.",
                        (
                            "Whom should the owner call first, and what is the reason for each?",
                            "Take out the 20%: nobody offered a discount.",
                        ),
                    ),
                ),
            ),
            unseen=True,
        ),
        Work(
            (
                Answer(
                    "10 customers published no rota for 14 days",
                    "10 of 214 customers published no rota for 14 days [1].",
                    (QUIET,),
                ),
                Answer(
                    "One of them has a refused card: 1163",
                    "Account 1163 has 3 places, USD 87 a month [1]. The other nine pay.",
                    (REFUSED_CARDS,),
                ),
                Answer(
                    "None of the ten asked us anything this month",
                    "No question from these ten [1].",
                    (QUESTIONS,),
                ),
                Answer(
                    "Nobody to call yet; watch 1163",
                    "**1163** has a refused card and no rota for 14 days [1]. The automatic notice went out. Give it one more "
                    "working day, then call.",
                    (REFUSED_CARDS,),
                ),
            ),
            READY,
            back=1,
            decision="accepted",
        ),
    ),
)

WHAT_IS_NEW = Chain(
    key="what-is-new",
    name="What is new",
    task="Read what we changed in the last two weeks and write a short note for customers: what they can do now, in their "
    "words. No dates for what comes later.",
    steps=("code-reviewer", "content-writer"),
    every=Every("15:20", ("wednesday",)),
    works=(
        Work(
            (
                Answer(
                    "Two changes a customer will notice",
                    "**#341:** copy last week's rota with one press. **#338:** a rota opens faster on a phone, 0.9 s before and "
                    "0.3 s now [1]. The other six changes cannot be seen.",
                    ("github.read: merged in the last 14 days",),
                ),
                Answer(
                    "Copy last week's rota with one press",
                    "**Copy last week.** Open an empty week and press Copy last week. Everybody gets the same shifts, and you "
                    "change only what is different. People who left are not copied [1].\n\n**Faster on a phone.** Your team "
                    "sees its week about three times as fast as before [1].\n\nAsk us anything: the question mark is at the "
                    "bottom of every page.",
                    ("github.read: pull requests 338 and 341",),
                ),
            ),
            Review("ready", "Short, in the customer's words, and every line is in a change that is live."),
            decision="accepted",
            earlier=(
                Round(
                    Answer(
                        "Big news from Rosterfern!",
                        "Copy last week's rota, a much faster app, and the payroll export is coming next month!",
                        ("github.read: merged in the last 14 days",),
                    ),
                    Review(
                        "needs_changes",
                        "It promises something nobody has built.",
                        (
                            "Take out the payroll export: it is in no change, and nobody gave a date.",
                            "How much faster? The number is in change 338.",
                        ),
                    ),
                ),
            ),
        ),
        Work(
            (
                Answer(
                    "One change a customer will notice",
                    "**#327:** a last day for people who leave [1].",
                    ("github.read: merged in the last 14 days",),
                ),
                Answer(
                    "Somebody leaves? Set their last day",
                    "Open the person and set a last day. They are on no rota after it, and older rotas keep their name [1].",
                    ("github.read: pull request 327",),
                ),
            ),
            READY,
            back=1,
            decision="accepted",
        ),
    ),
)

BUSINESS = Business(
    id="rosterfern",
    name="Rosterfern",
    summary="Staff rota software (SaaS), team of 6",
    cap=4_500,
    agents=(HEAD, REVENUE, SUPPORT, ANALYTICS, CODE, MONITORING, CONTENT),
    chains=(MAY_LEAVE, WHAT_IS_NEW),
    proposals=(
        Proposal(
            "card-reminder",
            "revenue-tracker",
            "the billing page",
            "Remind three customers about a refused card",
            {
                "To": "Accounts 1042, 1117 and 1163",
                "Text": "Your card was refused. You can change it on your billing page. Your rotas stay as they are.",
                "About": "6 places, USD 174 a month",
            },
            When(0, "05:27"),
        ),
        Proposal(
            "swap-help",
            "support-triage",
            "the help page",
            "Add the answer: how two people swap a shift",
            {
                "Title": "Swap a shift",
                "Text": "Both people press Swap on their shift. The manager gets a message and says yes. Then the rota changes.",
            },
            When(0, "21:49"),
            status="sent",
        ),
        Proposal(
            "discount",
            "revenue-tracker",
            "the billing page",
            "Offer 20% off to customers with a refused card",
            {"To": "6 accounts", "Offer": "20% off for three months"},
            When(5, "05:27"),
            status="rejected",
        ),
    ),
    lessons=(
        Lesson(
            "no-discount",
            "revenue-tracker",
            "Never offer a discount for a refused card. Say how to change the card, and that the rotas stay.",
            "draft.rejected",
            (
                Correction("reject", When(5, "06:08"), before="Offer 20% off for three months."),
                Correction("reject", When(13, "06:15"), before="Offer one month free to who pays today."),
            ),
        ),
        Lesson(
            "their-words",
            "support-triage",
            "Quote the customer and count. Say broken only when a check or the code shows it.",
            "chain.review",
            (
                Correction(
                    "review",
                    When(6, "21:48"),
                    points=("What do they ask about staff, how many of them, and in whose words?",),
                    verdict="needs_changes",
                ),
                Correction(
                    "review",
                    When(7, "21:48"),
                    points=("Both ask where it is. Quote them, and do not call it broken.",),
                    verdict="needs_changes",
                ),
            ),
        ),
        Lesson(
            "what-they-can-do",
            "content-writer",
            "Begin with what the customer can do now. Leave out how we feel about it.",
            "draft.edited",
            (
                Correction(
                    "edit",
                    When(17, "16:10"),
                    before="We are very happy to bring you last days!",
                    after="Somebody leaves? Set their last day.",
                ),
                Correction(
                    "edit",
                    When(20, "16:25"),
                    before="Our biggest change of the year is here.",
                    after="You can now see who has not opened the new rota.",
                ),
            ),
            status="active",
            since=When(16, "10:20"),
            helped=2,
        ),
        Lesson(
            "account-numbers",
            "head-of-operations",
            "Write the account number, never the name of a customer or of their staff.",
            "person.taught",
            status="active",
            since=When(21, "09:30"),
            helped=11,
        ),
    ),
    talks=(
        Talk(
            "welcome-page",
            "project",
            When(0, "08:30"),
            (
                Say(
                    "analytics",
                    "The first rota is the fifth thing on the welcome page. Would you like to see it in the first place "
                    "for half of the new trials, so that we know in a month whether it helps?",
                    asks=True,
                ),
            ),
        ),
        Talk(
            "payroll",
            "team-product",
            When(1, "21:52"),
            (
                Say(
                    "support-triage",
                    "The payroll export was asked for 11 times this week. Is anything of it built already?",
                    asks=True,
                ),
                Say(
                    "code-reviewer",
                    "No. The hours of each person are there, but no change writes them to a file. Please promise nothing.",
                    after=4,
                ),
                Say(
                    "support-triage",
                    "Then I say that we do not have it yet, and I keep counting who asks.",
                    after=6,
                ),
            ),
        ),
        Talk(
            "board-report",
            "board",
            When(2, "08:15"),
            (
                Say(
                    "head-of-operations",
                    "Six cards were refused in one day and three customers have paid since. The first plan was a "
                    "discount for all of them, and you turned it down. A plain reminder does the same work.",
                ),
            ),
        ),
        Talk(
            "tone",
            "project",
            When(4, "13:10"),
            (
                Say(None, "Please keep the notes to customers short. They read them between two shifts."),
                Say(
                    "content-writer",
                    "Understood. At most two changes in one note, and no big words.",
                    after=40,
                ),
            ),
        ),
    ),
    cards=(
        CardOf(
            "revenue",
            "Subscriptions",
            "Stripe",
            (
                Number("Monthly revenue", "USD", 1_119_400, 2_900),
                Number("Places that pay", "count", 386, 1, detail="USD 29 a month each"),
                Number("Trials", "count", 37, 0, 4),
            ),
            flags=(Flag("Six cards were refused in one day.", When(6, "09:05"), until=When(5, "12:40")),),
        ),
        CardOf(
            "support",
            "Customer questions",
            "Help page",
            (
                Number("New this week", "count", 58, 0, 6),
                Number("Ask for the payroll export", "count", 11, 1, 1),
            ),
        ),
        CardOf(
            "github",
            "Code",
            "GitHub",
            (
                Number("Open issues", "count", 14, 0, 2),
                Number("Open pull requests", "count", 3, 0, 1),
                Number("Failing builds", "count", 0),
            ),
            notes=(("The newest build on main passed.", When(0, "10:25")),),
        ),
        CardOf(
            "supabase",
            "Backend",
            "Supabase",
            (
                Number("Services healthy", "count", 5),
                Number("Rotas opened in 24 hours", "count", 21_340, 60, 900),
            ),
        ),
    ),
    outages=(Outage("The sign-in page", When(11, "13:26"), 4),),
    pages=7,
    scout=Scout(
        "Staff rota software for cafés, shops and clinics, sold by the month for each place. Six people build it, sell it "
        "and answer questions. Money comes only from subscriptions, so the agents that watch trials, refused cards and "
        "quiet customers matter most.",
        (
            Advice(
                "revenue-tracker",
                True,
                "Payments come from subscriptions, and refused cards are kept in a list that nobody reads daily.",
                ("package.json: stripe", "numbers/refused-cards.csv"),
            ),
            Advice(
                "support-triage",
                True,
                "About 60 questions a week, and the help page misses some answers.",
                ("support/questions.csv",),
            ),
            Advice(
                "analytics",
                True,
                "Trials and use are measured, but nobody compares who stays and who leaves.",
                ("supabase/migrations/trials.sql",),
            ),
            Advice(
                "head-of-operations",
                True,
                "The signs of a customer who may leave are in three places. One page should bring them together.",
                ("rules/how-we-work.md",),
            ),
            Advice(
                "code-reviewer",
                True,
                "Two developers merge changes several times a week.",
                (".github/workflows/build.yml",),
            ),
            Advice(
                "monitoring",
                True,
                "Shift reminders go out every hour, and people miss a shift without them.",
                ("jobs/shift-reminders.ts",),
            ),
            Advice(
                "content-writer",
                True,
                "Customers get a note about what is new.",
                ("site/whats-new/",),
            ),
            Advice(
                "research-competitors",
                False,
                "The price has not changed for a year and no page compares it with others: not needed yet.",
            ),
        ),
        "Rosterfern is staff rota software for cafés, shops and clinics. A place pays USD 29 a month after a free trial of 14 "
        "days. Six people build it, sell it and answer questions.\n\nWhat matters most: every person sees the right shift "
        "on the phone, and no reminder is lost.\n\nRules: write account numbers, never names. Never promise a feature or a "
        "date. Never offer a discount: only the owner does.",
        ("README.md", "rules/how-we-work.md", "site/pricing.md"),
        When(23, "14:00"),
    ),
    repo="sample-rosterfern/app",
    languages={"TypeScript": 512_000, "PLpgSQL": 61_300, "CSS": 44_800, "MDX": 29_500, "Shell": 3_900},
    providers=(
        Provider("github", "GitHub", "code", (".github/workflows/build.yml",)),
        Provider("cloudflare", "Cloudflare", "hosting", ("wrangler.toml",)),
        Provider("stripe", "Stripe", "payments", ("package.json: stripe",)),
        Provider(
            "supabase", "Supabase", "data", ("package.json: @supabase/supabase-js", "supabase/config.toml")
        ),
        Provider("healthchecks", "Healthchecks", "monitoring", ("jobs/shift-reminders.ts",)),
    ),
    folders=(
        Folder(
            "C:\\Rosterfern\\Work",
            "our_server",
            {
                "numbers/subscriptions.csv": "when,customers,places,usd_a_month\nnow,214,386,11194\na week ago,211,379,10991\n"
                "30 days ago,199,356,10324\n",
                "numbers/refused-cards.csv": "account,places,usd_a_month,state\n1042,1,29,open\n1117,2,58,open\n1163,3,87,open\n"
                "1008,1,29,paid\n1089,2,58,paid\n1151,1,29,paid\n",
                "numbers/quiet-customers.csv": "account,places,days_without_a_rota\n1117,2,14\n1163,3,15\nnine others,12,14 or more\n",
                "support/questions.csv": "subject,this_week\nSwapping a shift,14\nPayroll export,11\nInvoices,9\nPeople who left,7\n"
                "Phone view,5\nOther,12\n",
                "rules/how-we-work.md": "# How we work\n\nWrite account numbers, never names.\nPromise no feature and no date.\n"
                "Only the owner offers a discount.\nA customer hears from us within one working day.\n",
                "site/pricing.md": "# Price\n\nUSD 29 a month for each place, with all its staff.\nThe first 14 days are free. "
                "No card is asked for.\n",
            },
            blocked=("keys/billing.env",),
            passages=(When(0, "05:22"), When(0, "21:42"), When(1, "07:46")),
        ),
    ),
    slips=(
        Slip(
            When(3, "18:20"),
            "connector_read_failed",
            "shift reminders",
            "The shift reminders of Rosterfern went out at 18:20 and not at 18:00.",
            "The message service was slow for 20 minutes.",
            "Nothing to do. All reminders arrived, and at 19:00 they were on time again.",
        ),
        Slip(
            When(0, "21:44"),
            "agent_answer_refused",
            "agent runner",
            "An answer of the Customer Support agent was refused by code and asked for again.",
            "It held the name of a customer's employee.",
            "Nothing to do. The second answer had none.",
            role="support-triage",
        ),
    ),
)
