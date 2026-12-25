"""Palm Grove Pharmacies: a made-up group with six branches and 120 staff.

Everything here is invented: branches, numbers, products, rivals and addresses (``.example`` never exists).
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

SITE = "https://palm-grove.example"
READY = Review("ready", "Each number is in the file it names, and it says what to do first.")

MONITORING = Agent(
    role="monitoring",
    title="Uptime and Maintenance",
    cap=400,
    cost=12,
    minutes=4,
    every=Every("05:40"),
    task="Check every page, the booking form, the certificates and the scheduled jobs. One finding per problem, with "
    "since when and the evidence.",
    works=(
        Work(
            (
                Answer(
                    "All six branch pages answer; one certificate ends in 24 days",
                    "**What I checked:** 14 pages, the booking form, 3 scheduled jobs and 2 certificates.\n\n"
                    "- Every page answers. The slowest is **Mirdif** at 1.9 s; the others take 0.3 to 0.6 s [1]\n"
                    "- The certificate of the booking page ends in **24 days**. It should renew by itself 30 days before, "
                    "and it did not [2]\n"
                    "- The stock export of all six branches arrived on time [3]\n\n"
                    "**Do next:** ask whoever looks after the website to renew the booking certificate this week.",
                    (
                        f"{SITE}/branches/mirdif",
                        "certs.read: book.palm-grove.example",
                        "healthchecks.read: stock-export",
                    ),
                ),
            ),
            READY,
            decision="board",
            unseen=True,
        ),
        Work(
            (
                Answer(
                    "The booking page was away for 6 minutes",
                    "The booking page gave no answer for **6 minutes**. It came back by itself, and no booking was lost: the "
                    "form keeps what a visitor typed [1]. The same thing happened once last month, also just after the site "
                    "was updated.\n\n**Do next:** move updates of the booking page to 03:00, when nearly nobody books.",
                    ("uptime.read: book.palm-grove.example",),
                ),
            ),
            READY,
            back=4,
            decision="board",
        ),
    ),
)

STOCK = Agent(
    role="stock-watcher",
    title="Stock Watcher",
    cap=900,
    cost=31,
    minutes=9,
    every=None,
    asked=(
        Asked(
            "Which branches could lend Deira infant paracetamol until the order arrives?",
            When(1, "13:20"),
            Answer(
                "Jumeirah can lend 18, Mirdif 10",
                "Deira has **3 bottles** left and sells about 5 a day [1]. The order arrives in 3 days, so it needs "
                "about 15.\n\n- **Jumeirah**: 42 bottles, sells 4 a day. It can lend 18 and still has six days [2]\n"
                "- **Mirdif**: 26 bottles, sells 3 a day. It can lend 10 [3]\n- **Karama**: 9 bottles. Leave it alone\n\n"
                "Jumeirah alone is enough.",
                ("folder: stock/deira.csv", "folder: stock/jumeirah.csv", "folder: stock/mirdif.csv"),
            ),
        ),
    ),
)

COMPLIANCE = Agent(
    role="compliance-checker",
    title="Compliance Checker",
    cap=900,
    cost=28,
    minutes=8,
    every=Every("06:50", WORKDAYS),
    task="Compare yesterday's fridge logs, licences and training records with our own rules in the policies folder. "
    "Name the branch, the record and the rule.",
    works=(
        Work(
            (
                Answer(
                    "Al Barsha's fridge log misses one reading; two licences to renew",
                    "**Fridge logs:** five branches have all three readings of yesterday. **Al Barsha has two**: the 14:00 "
                    "reading is not there [1]. Our rule asks for three a day, and for a note when one is missed [2].\n\n"
                    "**Licences:** two pharmacists' licences end within 60 days: one in Karama (41 days) and one in Marina "
                    "(55 days) [3].\n\n**Do next**\n- Al Barsha: write the note for the missed reading today\n"
                    "- Karama: start the renewal this week, because it took 5 weeks last time",
                    (
                        "folder: records/fridge-log.csv",
                        "folder: policies/cold-chain.md",
                        "folder: records/licences.csv",
                    ),
                ),
            ),
            READY,
            decision="board",
            earlier=(
                Round(
                    Answer(
                        "Fridge logs are fine and some licences end soon",
                        "The fridge logs look fine in nearly all branches. Some licences will end soon and should be "
                        "renewed in good time.",
                        ("folder: records/fridge-log.csv",),
                    ),
                    Review(
                        "needs_changes",
                        "It cannot be acted on: it names no branch, no date and no rule.",
                        (
                            "“Nearly all branches” hides the one that matters. Which branch, and which reading?",
                            "Give the number of days left for each licence.",
                            "Name the rule in our own policy that was not met.",
                        ),
                    ),
                ),
            ),
            unseen=True,
        ),
        Work(
            (
                Answer(
                    "First-aid training: 4 people are past the date",
                    "Our rule asks for a first-aid refresher every 24 months [1]. **4 of 118** staff are past it: 2 in Deira, 1 "
                    "in Karama, 1 in Jumeirah [2]. The next course has 6 free places.\n\n**Do next:** book the four on the next "
                    "course.",
                    ("folder: policies/training.md", "folder: records/training.csv"),
                ),
            ),
            READY,
            back=2,
            decision="board",
        ),
    ),
)

REVENUE = Agent(
    role="revenue-tracker",
    title="Sales Tracker",
    cap=500,
    cost=14,
    minutes=4,
    every=Every("23:10"),
    task="Report today's online sales, orders and failed payments, and what changed since yesterday and last week.",
    works=(
        Work(
            (
                Answer(
                    "Online sales 4% up on last week; three payments failed",
                    "**This week so far:** AED 48,620 from 412 orders, 4% more than the same days last week [1].\n\n"
                    "- The average order is AED 118, about the same\n"
                    "- **3 payments failed**, all with the same reason: the card needs the bank's extra step [1]\n"
                    "- Vitamins make up 31% of the growth, sun care 22% [1]\n\n"
                    "**Not sure:** whether the growth will last. One large order of AED 2,140 is in it.",
                    ("revenue.read: stripe, last 14 days",),
                ),
            ),
            READY,
            decision="board",
        ),
    ),
)

CONTENT = Agent(
    role="content-writer",
    title="Content Writer",
    cap=700,
    cost=36,
    minutes=11,
    asked=(
        Asked(
            "Write a short notice for the website about free blood pressure checks in Mirdif, Tuesdays 10:00 to 13:00.",
            When(2, "11:05"),
            Answer(
                "Free blood pressure checks in Mirdif, every Tuesday",
                "**Every Tuesday, 10:00 to 13:00, Mirdif branch**\n\nCome in and have your blood pressure measured by one "
                "of our pharmacists. It takes about five minutes, it is free, and you do not need an appointment.\n\n"
                "Please sit down for a few minutes before the check, and bring the names of any medicines you take.\n\n"
                "*This check does not replace a visit to your doctor.*",
                ("folder: policies/website-words.md", "folder: branches/hours.md"),
            ),
        ),
    ),
)

RESEARCH = Agent(
    role="research-competitors",
    title="Market Research",
    cap=800,
    cost=42,
    minutes=13,
    every=Every("03:15", ("sunday", "wednesday")),
    task="Read the public pages of the five pharmacies on our watch list. Say what changed in offers, delivery and "
    "opening hours, each with its page and date.",
    works=(
        Work(
            (
                Answer(
                    "Two rivals now promise delivery within 60 minutes",
                    "**What changed since the last look**\n\n"
                    "- **Oasis Chemists** shows “delivered in 60 minutes” on its first page. Before, it said “same day” [1]\n"
                    "- **Blue Dune Pharmacy** has the same promise, from AED 75, in four areas [2]\n"
                    "- The other three changed nothing that matters\n\n"
                    "**Why it matters:** our own page says “same day” and names no time [3]. Our delivery log shows that 7 of 10 "
                    "orders arrive within 90 minutes, so we could honestly say more than we do [4].\n\n"
                    "**Decision for you:** put “most orders within 90 minutes” on our delivery page?",
                    (
                        "https://oasis-chemists.example/",
                        "https://blue-dune-pharmacy.example/delivery",
                        f"{SITE}/delivery",
                        "folder: records/deliveries.csv",
                    ),
                ),
            ),
            Review(
                "ready",
                "Well supported, with both pages and our own log.",
            ),
            decision="board",
            unseen=True,
        ),
        Work(
            (
                Answer(
                    "Nobody on the list opens later than we do",
                    "All five close at 23:00 or earlier. Our Marina and Karama branches close at midnight, and our website does not "
                    "say so on its first page [1].",
                    (f"{SITE}/", "https://oasis-chemists.example/hours"),
                ),
            ),
            READY,
            back=1,
            decision="board",
        ),
    ),
)

COSTS = Agent(
    role="cost-watcher",
    title="Cost Watcher",
    cap=300,
    cost=11,
    minutes=5,
    every=Every("04:20", ("monday",)),
    task="Compare this month's bills and usage with last month and with each plan's limit. One finding per service "
    "that is growing.",
    works=(
        Work(
            (
                Answer(
                    "The text message bill grew by a third",
                    "Text messages cost **AED 1,310** last month, up from AED 980 [1]. The reason is in the log: since the new "
                    "booking form, a customer gets three messages for one booking instead of two [2].\n\n"
                    "- Taking out the second message brings it back to about AED 990\n- Nothing else moved by more than 3%\n\n"
                    "**Do next:** ask the website team to drop “we have received your booking”; the confirmation says the same.",
                    ("folder: bills/messages.csv", "findings.read: last 30 days"),
                ),
            ),
            READY,
            decision="accepted",
        ),
    ),
)

HEAD = Agent(
    role="head-of-operations",
    title="Head of Operations",
    cap=1_200,
    cost=55,
    minutes=6,
    model="Claude Sonnet",
)

STOCK_FIRST = Answer(
    "Six branches read, five products to move",
    "I read the stock lists of all six branches [1].\n\n- **Runs out within 3 days:** infant paracetamol (Deira), "
    "saline spray (Karama)\n- **Ends within 45 days:** 64 packs of one vitamin C in Marina, 20 sun creams in Jumeirah\n"
    "- **Too much:** Mirdif holds 90 days of allergy tablets",
    ("folder: stock/ (6 files)",),
)
STOCK_RULES = Answer(
    "Two of the moves need a fridge or a pharmacist's signature",
    "Four of the five products may move between branches as they are. **Saline spray** is fine too. The sun creams must "
    "stay below 25°C on the way [1]. No controlled medicine is on the list, so nothing needs a second signature [2].",
    ("folder: policies/moving-stock.md", "folder: policies/controlled.md"),
)

STOCK_CHECK = Chain(
    key="stock-check",
    name="Branch stock check",
    task="Read the stock list of each branch. Find what runs out within 3 days or ends within 45 days, check our rules "
    "for moving stock, and give me one short list: what goes from where to where.",
    steps=("stock-watcher", "compliance-checker", "head-of-operations"),
    every=Every("02:30"),
    works=(
        Work(
            (
                STOCK_FIRST,
                STOCK_RULES,
                Answer(
                    "Three moves for today, worth about AED 3,900",
                    "**1. Jumeirah → Deira: 18 infant paracetamol.** Deira runs out tomorrow [1]\n"
                    "**2. Mirdif → Karama: 12 saline spray.** Karama has 2 left [1]\n"
                    "**3. Marina → Al Barsha: 40 vitamin C.** They end in 38 days, and Al Barsha sells 9 a day against 1 in Marina "
                    "[1]\n\n"
                    "**Leave where they are:** the sun creams. They end in 45 days, and Jumeirah will sell them by then.\n\n"
                    "One van trip covers all three. The rules for moving stock are met [2].",
                    ("folder: stock/ (6 files)", "folder: policies/moving-stock.md"),
                ),
            ),
            READY,
            decision="board",
            earlier=(
                Round(
                    Answer(
                        "Five products to move between branches",
                        "Please move paracetamol, saline spray, vitamin C, sun cream and allergy tablets between the "
                        "branches as needed, so that every branch has enough.",
                        ("folder: stock/ (6 files)",),
                    ),
                    Review(
                        "needs_changes",
                        "A driver could not work from this list.",
                        (
                            "Say how many, from which branch and to which branch.",
                            "Allergy tablets are only too many, not close to their end. Leave them out or say why.",
                            "Put the one that runs out first at the top.",
                        ),
                    ),
                ),
            ),
            unseen=True,
        ),
        Work(
            (
                STOCK_FIRST,
                STOCK_RULES,
                Answer(
                    "One move for today: eye drops to Marina",
                    "**Karama → Marina: 10 eye drops.** Marina has 1 left and sells 3 a day; Karama has 31 [1].\n\nAll other "
                    "branches have at least four days of everything that sells daily.",
                    ("folder: stock/ (6 files)",),
                ),
            ),
            READY,
            back=1,
            decision="board",
        ),
        Work(
            (
                STOCK_FIRST,
                STOCK_RULES,
                Answer(
                    "Two moves, and one order that is late",
                    "**Al Barsha → Deira: 24 cough syrup** and **Mirdif → Jumeirah: 8 thermometers** [1].\n\nThe order for baby "
                    "formula should have come yesterday. All branches together still have six days of it.",
                    ("folder: stock/ (6 files)", "folder: stock/orders.csv"),
                ),
            ),
            READY,
            back=3,
            decision="board",
        ),
        Work(
            (
                STOCK_FIRST,
                STOCK_RULES,
                Answer(
                    "Two moves for today, the urgent one first",
                    "**1. Marina → Deira: 14 saline spray.** Deira has 1 left [1]\n**2. Mirdif → Karama: 6 thermometers** "
                    "[1]\n\nBoth fit in the van that goes out at 11:00.",
                    ("folder: stock/ (6 files)",),
                ),
            ),
            READY,
            back=6,
            decision="board",
            earlier=(
                Round(
                    Answer(
                        "Some stock should move to Deira",
                        "Deira is low on saline spray. Some stock from other branches would help.",
                        ("folder: stock/ (6 files)",),
                    ),
                    Review(
                        "needs_changes",
                        "Nobody can pack a van from this.",
                        ("“Some stock” is not a number. How many, and from which branch?",),
                    ),
                ),
            ),
        ),
        Work(
            (
                STOCK_FIRST,
                STOCK_RULES,
                Answer(
                    "One move for today: baby formula to Jumeirah",
                    "**Mirdif → Jumeirah: 10 baby formula.** Jumeirah has 2 left and sells 4 a day; Mirdif has 38 [1].",
                    ("folder: stock/ (6 files)",),
                ),
            ),
            READY,
            back=7,
            decision="board",
            earlier=(
                Round(
                    Answer(
                        "Stock overview of all branches",
                        "Mirdif has the most stock this week. Jumeirah sells well. One product is nearly gone in Jumeirah.",
                        ("folder: stock/ (6 files)",),
                    ),
                    Review(
                        "needs_changes",
                        "The one urgent thing is in the last sentence.",
                        ("Start with what runs out today, and name the product.",),
                    ),
                ),
            ),
        ),
    ),
)

HEALTH_PAGE = Chain(
    key="health-page",
    name="Health page of the week",
    task="Pick one question our customers ask this season. Write a page of at most 300 words for our website, only from "
    "our own approved texts and public health pages, and check it against our rules for website words.",
    steps=("research-competitors", "content-writer", "compliance-checker"),
    every=Every("10:10", ("monday", "thursday")),
    works=(
        Work(
            (
                Answer(
                    "The question of the week: how to store insulin in the heat",
                    "Of the 212 questions typed into our website's search this week, **37 were about keeping medicine cool** "
                    "[1]. Our own policy already holds the answer, so nothing has to be made up [2].",
                    ("folder: records/site-search.csv", "folder: policies/cold-chain.md"),
                ),
                Answer(
                    "Draft: keeping insulin cool on a hot day",
                    "A page of 260 words with four short rules, from our own cold-chain policy.",
                    ("folder: policies/cold-chain.md",),
                ),
                Answer(
                    "Keeping insulin cool on a hot day",
                    "**Before you open it,** keep insulin in the fridge, between 2 and 8°C. Never in the freezer: insulin that "
                    "was frozen must be thrown away [1].\n\n**Once it is in use,** it may stay at room temperature, below "
                    "25°C, for as long as the leaflet in the box says [1].\n\n**On the way**\n- Use a small cool bag. Do not "
                    "let the pen touch the ice pack\n- Never leave it in a parked car, not even for a few minutes\n\n"
                    "**Not sure if it got too warm?** Do not guess. Bring it to any of our six branches, and a pharmacist "
                    "will look at it with you.\n\n*This page gives general information. Your doctor or pharmacist knows your "
                    "case.*",
                    ("folder: policies/cold-chain.md", "folder: policies/website-words.md"),
                ),
            ),
            Review(
                "ready",
                "Every rule on the page is in your own policy, and the wording follows your website rules.",
                (
                    "It speaks to patients about a medicine: a pharmacist should read it before it goes on the website.",
                ),
            ),
            decision=None,
            earlier=(
                Round(
                    Answer(
                        "Insulin and the summer heat",
                        "Our cool bags are the best way to keep insulin safe all day. Insulin that got warm can go back in "
                        "the fridge and be used as normal.",
                        ("folder: policies/website-words.md",),
                    ),
                    Review(
                        "do_not_use",
                        "One sentence in it could hurt a patient.",
                        (
                            "Our cold-chain policy does not say that warm insulin can be used again. Take it out, and send "
                            "the reader to a pharmacist.",
                            "“Best” and “safe all day” are promises. Our website rules do not allow them.",
                        ),
                    ),
                ),
            ),
            unseen=True,
        ),
        Work(
            (
                Answer(
                    "The question of the week: which sun cream for children",
                    "29 searches this week, twice as many as the week before [1].",
                    ("folder: records/site-search.csv",),
                ),
                Answer(
                    "Draft: sun cream for children",
                    "A page of 240 words.",
                    ("folder: policies/website-words.md",),
                ),
                Answer(
                    "Sun cream for children: four short answers",
                    "**Which number?** 50. **How much?** About a teaspoon for each arm, two for each leg. **How often?** Every "
                    "two hours, and after swimming. **From which age?** Keep babies under six months out of the sun instead "
                    "[1].",
                    ("folder: policies/website-words.md",),
                ),
            ),
            Review("ready", "Short, and all of it is in your approved texts."),
            back=1,
            decision="accepted",
            earlier=(
                Round(
                    Answer(
                        "The best sun creams for children",
                        "Our sun creams are the best and safest choice for every child and protect all day.",
                    ),
                    Review(
                        "do_not_use",
                        "It makes health promises that nobody can keep.",
                        (
                            "“Best”, “safest” and “all day” are promises. Our website rules do not allow them.",
                            "Say how often to put it on again.",
                        ),
                    ),
                ),
            ),
        ),
    ),
)

BUSINESS = Business(
    id="palm-grove",
    name="Palm Grove Pharmacies",
    summary="Pharmacy group, 6 branches, 120 staff",
    cap=6_000,
    agents=(HEAD, STOCK, COMPLIANCE, REVENUE, MONITORING, RESEARCH, CONTENT, COSTS),
    chains=(STOCK_CHECK, HEALTH_PAGE),
    proposals=(
        Proposal(
            "move-stock",
            "stock-watcher",
            "the branch task list",
            "Move stock between branches in one van trip",
            {
                "When": "Today, by 16:00",
                "First": "18 infant paracetamol, Jumeirah to Deira",
                "Second": "12 saline spray, Mirdif to Karama",
                "Third": "40 vitamin C, Marina to Al Barsha",
            },
            When(0, "03:07"),
        ),
        Proposal(
            "opening-hours",
            "monitoring",
            "the website editor",
            "Correct the holiday opening hours",
            {"Now": "Last year's holiday hours", "Change to": "This year's hours, as sent to all branches"},
            When(1, "08:15"),
            status="failed",
            outcome="mcp_call.day_limit",
        ),
        Proposal(
            "first-aid",
            "compliance-checker",
            "the branch task list",
            "Book four people on the first-aid course",
            {"Course": "First aid, next date", "Places": "2 for Deira, 1 for Karama, 1 for Jumeirah"},
            When(1, "07:20"),
            status="sent",
        ),
        Proposal(
            "call-back",
            "stock-watcher",
            "the branch task list",
            "Call a customer back",
            {
                "Branch": "Karama",
                "Why": "The saline spray is here",
                "Customer": "(name and number, held back)",
            },
            When(3, "03:05"),
            status="rejected",
            held=True,
        ),
    ),
    lessons=(
        Lesson(
            "numbers-first",
            "head-of-operations",
            "A list of moves must say how many, from which branch and to which branch, with the most urgent one first.",
            "chain.review",
            (
                Correction(
                    "review",
                    When(0, "02:58"),
                    points=(
                        "Say how many, from which branch and to which branch.",
                        "Put the one that runs out first at the top.",
                    ),
                    verdict="needs_changes",
                ),
                Correction(
                    "review",
                    When(6, "02:55"),
                    points=("“Some stock” is not a number. How many?",),
                    verdict="needs_changes",
                ),
                Correction(
                    "review",
                    When(9, "02:58"),
                    points=("Start with what runs out today.",),
                    verdict="needs_changes",
                ),
            ),
        ),
        Lesson(
            "opening-line",
            "content-writer",
            "Put the day, the hours and the branch in the first line of a notice.",
            "draft.edited",
            (
                Correction(
                    "edit",
                    When(2, "11:40"),
                    before="We are happy to announce that our friendly team now offers blood pressure checks.",
                    after="Every Tuesday, 10:00 to 13:00, Mirdif branch: free blood pressure checks.",
                ),
                Correction(
                    "edit",
                    When(8, "15:10"),
                    before="Good news for all our customers in Karama!",
                    after="Karama branch is open until midnight from Sunday.",
                ),
            ),
        ),
        Lesson(
            "no-promises",
            "content-writer",
            "Never use the words best, safest or guaranteed on a health page. Say what the product does and for how long.",
            "chain.review",
            (
                Correction(
                    "review",
                    When(4, "10:45"),
                    points=("“Best” and “safest” are promises.",),
                    verdict="do_not_use",
                ),
                Correction(
                    "review",
                    When(18, "10:45"),
                    points=("“Guaranteed” is not allowed by our own rules.",),
                    verdict="needs_changes",
                ),
            ),
            status="active",
            since=When(16, "12:20"),
            helped=3,
            corrected=1,
        ),
        Lesson(
            "name-the-rule",
            "compliance-checker",
            "Name the branch, the record and the rule in our own policy for every finding.",
            "chain.review",
            (
                Correction(
                    "review", When(24, "07:00"), points=("Which rule was not met?",), verdict="needs_changes"
                ),
                Correction(
                    "review", When(27, "07:00"), points=("Which branch is it?",), verdict="needs_changes"
                ),
            ),
            status="active",
            since=When(23, "09:30"),
            helped=9,
            corrected=1,
        ),
        Lesson(
            "ramadan-hours",
            "research-competitors",
            "During Ramadan, compare opening hours after sunset only. Before sunset they say nothing.",
            "person.taught",
            status="off",
            since=When(26, "14:00"),
            helped=0,
            corrected=2,
            retire=True,
        ),
    ),
    talks=(
        Talk(
            "delivery-words",
            "project",
            When(0, "09:05"),
            (
                Say(
                    "research-competitors",
                    "Two rivals promise 60 minutes now. Our log says 7 of 10 orders arrive within 90. May "
                    "the delivery page say “most orders within 90 minutes”? I will not hand it to the writer before you say so.",
                    asks=True,
                ),
            ),
        ),
        Talk(
            "stock-numbers",
            "help",
            When(0, "02:41"),
            (
                Say(
                    "compliance-checker",
                    "Which of the five products need to stay cool on the way? The stock list does not say.",
                    asks=True,
                ),
                Say(
                    "stock-watcher",
                    "Only the sun creams, below 25°C. I take it from the product sheet and will add it as a "
                    "column from tomorrow.",
                    after=2,
                ),
            ),
        ),
        Talk(
            "head-report",
            "board",
            When(0, "07:20"),
            (
                Say(
                    "head-of-operations",
                    "**Today in three lines**\n- Three moves between branches, one van trip\n- Al Barsha "
                    "missed one fridge reading: a note is needed\n- The holiday hours page still shows last year's times. It is "
                    "the only thing on the website that is wrong",
                ),
            ),
        ),
        Talk(
            "head-report-2",
            "board",
            When(3, "07:25"),
            (
                Say(
                    "head-of-operations",
                    "Quiet day. All fridge logs are complete, and nothing runs out before Thursday.",
                ),
            ),
        ),
        Talk(
            "messages",
            "team-finance",
            When(2, "09:40"),
            (
                Say(
                    "cost-watcher",
                    "The message bill grew by a third. Did the booking form change last month?",
                    asks=True,
                ),
                Say(
                    "monitoring",
                    "Yes, 33 days ago. Since then a booking sends three messages instead of two.",
                    after=6,
                ),
                Say("cost-watcher", "That explains all of it. I have written it up with the fix.", after=9),
            ),
        ),
        Talk(
            "owner-vitamins",
            "project",
            When(4, "17:30"),
            (
                Say(None, "Please keep the vitamins in Marina low from now on. The shelf is too small."),
                Say(
                    "stock-watcher",
                    "Noted for my runs: Marina gets at most 20 packs of each vitamin.",
                    after=540,
                ),
            ),
        ),
    ),
    cards=(
        CardOf(
            "revenue",
            "Online sales",
            "Stripe",
            (
                Number("Online sales this week", "AED", 4_862_000, 41_000, 230_000),
                Number("Orders", "count", 412, 3, 17),
                Number("Failed payments", "count", 3, 0, 1, "Last 7 days"),
            ),
        ),
        CardOf(
            "stock",
            "Stock",
            "Branch stock lists",
            (
                Number("Products watched", "count", 1_846, 2),
                Number("Run out within 3 days", "count", 2, 0, 1),
                Number("End within 45 days", "count", 4, 0, 1),
            ),
            notes=(("All six branch lists arrived.", When(0, "02:10")),),
        ),
        CardOf(
            "website",
            "Website",
            "Website check",
            (
                Number("Pages read", "count", 64),
                Number("Bookings this week", "count", 138, 1, 9),
            ),
            flags=(
                Flag("The holiday opening hours page still shows last year's times.", When(1, "06:05")),
                Flag(
                    "Two links on the vaccinations page led nowhere.",
                    When(12, "06:05"),
                    until=When(10, "11:30"),
                ),
            ),
        ),
        CardOf(
            "records",
            "Records",
            "Compliance folder",
            (
                Number("Fridge readings yesterday", "count", 17, detail="Of 18"),
                Number("Licences to renew", "count", 2, detail="Within 60 days"),
            ),
            flags=(
                Flag("Al Barsha: one fridge reading is missing.", When(0, "06:58")),
                Flag("Deira: the fridge log came a day late.", When(20, "06:58"), until=When(19, "06:58")),
            ),
        ),
    ),
    outages=(Outage("The booking page", When(4, "03:20"), 6),),
    pages=14,
    scout=Scout(
        "A pharmacy group with six branches, a website with online orders and bookings, and a folder of branch records. "
        "Stock, records and the website change every day; that is where agents help most.",
        (
            Advice(
                "stock-watcher",
                True,
                "Each branch exports a stock list every day, and nobody compares the six.",
                ("stock/deira.csv", "stock/marina.csv"),
            ),
            Advice(
                "compliance-checker",
                True,
                "There are written rules for fridges, training and licences, and daily "
                "records to hold against them.",
                ("policies/cold-chain.md", "records/fridge-log.csv"),
            ),
            Advice(
                "monitoring",
                True,
                "Bookings and online orders stop when a page is down.",
                ("site/booking/form.ts",),
            ),
            Advice("revenue-tracker", True, "Payments run through Stripe.", ("site/checkout/pay.ts",)),
            Advice(
                "content-writer",
                True,
                "The website has a health section with 41 pages.",
                ("site/health/index.md",),
            ),
            Advice(
                "research-competitors",
                True,
                "The delivery and offers pages name rivals to compare with.",
                ("site/delivery.md",),
            ),
            Advice("cost-watcher", True, "Bills are kept as files each month.", ("bills/messages.csv",)),
            Advice("head-of-operations", True, "Seven agents need one that checks and sums up."),
            Advice(
                "code-reviewer",
                False,
                "The website changes about twice a month: too little work for an agent.",
            ),
        ),
        "Palm Grove Pharmacies runs six branches in Dubai: Marina, Al Barsha, Deira, Jumeirah, Mirdif and Karama, with "
        "about 120 staff, a website with online orders, and a booking form for checks and vaccinations.\n\n"
        "What matters most: no branch runs out of what people need, the fridge and licence records are complete, and the "
        "website never says anything we cannot keep.\n\n"
        "Rules: never name a customer. Never give medical advice beyond our approved texts. A pharmacist reads every "
        "health page before it is published.",
        (
            "policies/cold-chain.md",
            "policies/moving-stock.md",
            "policies/website-words.md",
            "branches/hours.md",
        ),
        When(29, "15:00"),
        ("One file the model named does not exist, so its advice for that role was looked at again.",),
    ),
    repo="sample-palm-grove/website",
    languages={"TypeScript": 412_300, "Astro": 168_900, "CSS": 51_200, "MDX": 88_400, "Shell": 3_100},
    providers=(
        Provider("github", "GitHub", "code", (".github/workflows/deploy.yml",)),
        Provider("cloudflare", "Cloudflare", "hosting", ("wrangler.toml",)),
        Provider("stripe", "Stripe", "payments", ("package.json: stripe", "site/checkout/pay.ts")),
        Provider("supabase", "Supabase", "data", ("package.json: @supabase/supabase-js",)),
        Provider("healthchecks", "Healthchecks", "monitoring", ("jobs/stock-export.sh",)),
    ),
    folders=(
        Folder(
            "C:\\PalmGrove\\Operations",
            "our_server",
            {
                "policies/cold-chain.md": "# Cold chain\n\nKeep fridge medicine between 2 and 8°C.\nWrite down the temperature "
                "three times a day: 08:00, 14:00 and 20:00.\nIf a reading is missed, write a note the same day.\nInsulin that "
                "was frozen must be thrown away.\n",
                "policies/moving-stock.md": "# Moving stock between branches\n\nThe sending branch counts, the receiving branch "
                "counts again.\nSun care and creams stay below 25°C on the way.\nControlled medicine never moves this way.\n",
                "policies/controlled.md": "# Controlled medicine\n\nTwo signatures, always. It is ordered per branch and never "
                "lent.\n",
                "policies/training.md": "# Training\n\nFirst aid: every 24 months.\nVaccination refresher: every 12 months.\n",
                "policies/website-words.md": "# Words on our website\n\nNo promises: never best, safest, guaranteed.\nSay that "
                "the page does not replace a doctor.\nSun cream: factor 50, again every two hours and after swimming.\n",
                "branches/hours.md": "# Opening hours\n\nMarina, Karama: 08:00 to 24:00\nAl Barsha, Deira, Jumeirah, Mirdif: "
                "08:00 to 23:00\nHoliday hours: see the list for this year, sent to all branches.\n",
                "records/fridge-log.csv": "branch,08:00,14:00,20:00\nMarina,4.1,4.4,4.2\nAl Barsha,3.9,,4.0\nDeira,4.8,5.1,4.9\n"
                "Jumeirah,4.0,4.2,4.1\nMirdif,3.7,3.9,3.8\nKarama,5.0,5.2,5.1\n",
                "records/licences.csv": "branch,role,days_left\nKarama,pharmacist,41\nMarina,pharmacist,55\nDeira,pharmacist,210\n",
                "stock/deira.csv": "product,left,sold_a_day,days_to_end\nInfant paracetamol,3,5,420\nSaline spray,22,2,300\n"
                "Vitamin C 1000,18,3,260\n",
                "stock/jumeirah.csv": "product,left,sold_a_day,days_to_end\nInfant paracetamol,42,4,400\nSun cream 50,20,1,45\n",
                "stock/karama.csv": "product,left,sold_a_day,days_to_end\nSaline spray,2,3,280\nEye drops,21,1,190\n",
                "stock/marina.csv": "product,left,sold_a_day,days_to_end\nVitamin C 1000,64,1,38\nEye drops,11,3,200\n",
                "stock/mirdif.csv": "product,left,sold_a_day,days_to_end\nInfant paracetamol,26,3,410\nSaline spray,30,2,310\nAllergy tablets,270,3,240\n",
                "stock/al-barsha.csv": "product,left,sold_a_day,days_to_end\nVitamin C 1000,6,9,300\nCough syrup,58,4,350\n",
                "stock/orders.csv": "product,for,arrives_in_days\nInfant paracetamol,Deira,3\nBaby formula,all branches,1\n",
                "records/deliveries.csv": "within_minutes,orders\n60,118\n90,171\n120,82\nmore,41\n",
                "records/site-search.csv": "question,this_week\nkeep medicine cool,37\nsun cream children,29\nopening hours,26\nother,120\n",
                "records/training.csv": "branch,staff,first_aid_past_date\nMarina,24,0\nAl Barsha,18,0\nDeira,21,2\nJumeirah,19,1\nMirdif,17,0\nKarama,19,1\n",
                "bills/messages.csv": "month,messages,aed\nlast month,9360,1310\nmonth before,7000,980\n",
            },
            blocked=("records/staff-passwords.xlsx", "backup/orders.db"),
            passages=(When(0, "02:35"), When(0, "06:52"), When(1, "02:35"), When(2, "11:08")),
        ),
    ),
    slips=(
        Slip(
            When(0, "06:51"),
            "agent_answer_refused",
            "agent runner",
            "An answer of the Compliance Checker was refused by code and asked for again.",
            "It named a file it had not opened. Every source must really have been read.",
            "Nothing to do. The second answer named only files it had read.",
            role="compliance-checker",
        ),
        Slip(
            When(2, "02:12"),
            "connector_read_failed",
            "stock lists",
            "The stock list of Mirdif could not be read at 02:12.",
            "The branch computer was still writing the file.",
            "Nothing to do. It was read three minutes later, before the stock check began.",
        ),
    ),
)
