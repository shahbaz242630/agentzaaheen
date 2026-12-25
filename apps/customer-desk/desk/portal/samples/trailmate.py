"""Trailmate: a made-up hiking app, built and run by one person. Everything here is invented."""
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

SITE = "https://trailmate.example"
READY = Review("ready", "Short, right and checked against the source it names.")

CODE = Agent(
    role="code-reviewer",
    title="Code Reviewer",
    cap=1_200,
    cost=64,
    minutes=7,
    model="Claude Sonnet",
    asked=(
        Asked(
            "Why did the build on the offline maps branch fail?",
            When(1, "18:40"),
            Answer(
                "The build ran out of time while packing map tiles",
                "The failing step is **pack-tiles**. It stopped after 20 minutes, which is its limit [1].\n\n"
                "**Cause:** the branch adds the maps of three new regions, 1.8 GB in all, and packs them again on every "
                "build, also when no map changed [2].\n\n**What would help:** keep the packed tiles between builds and pack "
                "only what changed. The last good build shows the step took 4 minutes with one region.\n\nI review and "
                "explain. I do not change your code.",
                ("github.read: failing build, step pack-tiles", "github.read: scripts/pack-tiles.ts"),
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
    every=Every("04:45"),
    task="Check the map server, the sign-in page, the weather job and the backend's disk. Say what needs me and what "
    "does not.",
    works=(
        Work(
            (
                Answer(
                    "Everything answers; the backend's disk is 71% full",
                    "- 6 of 6 addresses answer; the map server takes 0.4 s [1]\n- The weather job checked in every hour [2]\n"
                    "- The backend's disk is **71% full**. It grew 2% this week, so it reaches 90% in about nine weeks [3]\n\n"
                    "**Nothing needs you today.** Look at the old track recordings before the end of next month: they take 40% of "
                    "the disk.",
                    ("uptime.read: 6 addresses", "healthchecks.read: weather-hourly", "supabase.read: disk"),
                ),
            ),
            READY,
            decision="board",
        ),
        Work(
            (
                Answer(
                    "The weather job missed two hours",
                    "The weather job did not check in at 14:00 and 15:00 [1]. The weather service answered “too many requests”; at "
                    "16:00 it worked again. Hikers saw the 13:00 forecast in between, with its time next to it.\n\n**Do next:** "
                    "ask the service once an hour for all regions together, not once for each region.",
                    ("healthchecks.read: weather-hourly",),
                ),
            ),
            READY,
            back=2,
            decision="board",
        ),
    ),
)

FEEDBACK = Agent(
    role="app-feedback",
    title="App Feedback",
    cap=700,
    cost=33,
    minutes=8,
    every=Every("21:30"),
    task="Read today's new reviews in both app stores. Group them by subject, count them and quote the words behind "
    "each group.",
    works=(
        Work(
            (
                Answer(
                    "11 new reviews: battery use is the top complaint again",
                    "**11 new reviews, 4.4 stars on average** [1] [2]\n\n"
                    "- **Battery (4 reviews):** “My phone was dead before the summit.” All four recorded a hike of more than 5 "
                    "hours\n- **Offline maps (3):** “Worked in the wadi with no signal at all.” All positive\n"
                    "- **Price (2):** both ask for a family plan\n- **Other (2)**\n\n"
                    "**What is new:** the battery complaints all name version 3.8. Before that version there was about one a "
                    "week.",
                    (
                        "https://store-a.example/trailmate/reviews",
                        "https://store-b.example/trailmate/reviews",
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
                    "6 new reviews, nothing new in them",
                    "Six reviews, 4.7 stars. Two thank you for the Arabic trail names, one asks for a watch app [1].",
                    ("https://store-a.example/trailmate/reviews",),
                ),
            ),
            READY,
            back=1,
            decision="board",
        ),
        Work(
            (
                Answer(
                    "9 new reviews: three hikers lost the map after an update",
                    "**9 new reviews, 4.1 stars on average** [1]\n\n- **Maps gone after the update (3):** “Had to download all of "
                    "Hatta again.”\n- **Arabic trail names (4):** all thankful\n- **Other (2)**",
                    ("https://store-a.example/trailmate/reviews",),
                ),
            ),
            READY,
            back=6,
            decision="board",
            earlier=(
                Round(
                    Answer(
                        "9 new reviews, mostly happy",
                        "Nine reviews came in. Most hikers are happy and a few had problems.",
                        ("https://store-a.example/trailmate/reviews",),
                    ),
                    Review(
                        "needs_changes",
                        "It hides the part that matters.",
                        ("“A few had problems”: how many, which problem, and in whose words?",),
                    ),
                ),
            ),
        ),
        Work(
            (
                Answer(
                    "7 new reviews: two ask how to share a hike",
                    "**7 new reviews, 4.6 stars on average** [1]\n\n- **Sharing a hike (2):** “Where is the button?” It is in the menu "
                    "of a finished hike\n- **Other (5):** no subject twice",
                    ("https://store-b.example/trailmate/reviews",),
                ),
            ),
            READY,
            back=7,
            decision="board",
            earlier=(
                Round(
                    Answer(
                        "7 new reviews: sharing is broken",
                        "Two hikers cannot share a hike, so sharing does not work.",
                        ("https://store-b.example/trailmate/reviews",),
                    ),
                    Review(
                        "needs_changes",
                        "The reviews do not say that.",
                        ("Both ask where the button is. Quote them, and do not call it broken.",),
                    ),
                ),
            ),
        ),
    ),
)

ANALYTICS = Agent(
    role="analytics",
    title="Analytics",
    cap=600,
    cost=19,
    minutes=5,
    every=Every("05:25", ("monday", "thursday")),
    task="At most five trends in subscribers, trials and use, each with two dated numbers and how sure you are.",
    works=(
        Work(
            (
                Answer(
                    "Trials from the free trail pages turn into subscribers twice as often",
                    "**1. Subscribers:** 628, about 15 more than a week ago [1]\n"
                    "**2. Where trials come from:** of the 41 open trials, 17 began on a free trail page. Last month, **38% of "
                    "those** became subscribers, against 19% of the others [1] [2]\n"
                    "**3. Use:** 184,000 requests a day, 6% more than last week; Friday is the peak [2]\n\n"
                    "**How sure:** the second one rests on 52 trials in all, so take it as a hint, not as proof.",
                    ("revenue.read: revenuecat, last 60 days", "supabase.read: last 30 days"),
                ),
            ),
            Review(
                "ready",
                "Honest about how little data the second trend has.",
            ),
            decision="board",
            unseen=True,
        ),
        Work(
            (
                Answer(
                    "Yearly plans went past monthly ones",
                    "For the first time there are more yearly subscribers (309) than monthly ones (302) [1]. Yearly ones leave far "
                    "less often.",
                    ("revenue.read: revenuecat, last 60 days",),
                ),
            ),
            READY,
            back=1,
            decision="accepted",
        ),
    ),
)

RESEARCH = Agent(
    role="research-competitors",
    title="Market Research",
    cap=800,
    cost=44,
    minutes=12,
    asked=(
        Asked(
            "Do other hiking apps have a family plan, and what does it cost?",
            When(2, "20:15"),
            Answer(
                "Three of the five I found have one, at about 1.6 times the single price",
                "- **Ridgeway**: 5 people, USD 59 a year; one person pays USD 36 [1]\n- **Peakbook**: 4 people, USD "
                "48; one person USD 30 [2]\n- **Northbound**: 6 people, USD 65; one person USD 40 [3]\n\nThe other two have "
                "none. Prices read on their public pages on the day of this task.",
                (
                    "https://ridgeway-app.example/pricing",
                    "https://peakbook.example/plans",
                    "https://northbound.example/family",
                ),
            ),
        ),
        Asked(
            "Read all release notes of the five apps for the last two years and list every feature.",
            When(5, "22:00"),
            code="run.time_budget",
        ),
    ),
)

CONTENT = Agent(role="content-writer", title="Content Writer", cap=700, cost=38, minutes=10)

COSTS = Agent(
    role="cost-watcher",
    title="Cost Watcher",
    cap=200,
    cost=8,
    minutes=3,
    on=False,
    every=Every("06:05", ("sunday",)),
    task="Compare the map server and backend bills with last month. Warn me before a plan's limit.",
    works=(
        Work(
            (
                Answer(
                    "Map traffic is at 64% of the plan with ten days to go",
                    "Map traffic stands at **64%** of this month's plan [1]. At this pace the month ends at about 92%. The three new "
                    "regions will need the next plan, about USD 20 a month more.",
                    ("folder: bills/maps.csv",),
                ),
            ),
            READY,
            decision="board",
        ),
    ),
)

RELEASE = Chain(
    key="release-check",
    name="Release check",
    task="Read every pull request that is open or was merged since yesterday. Say what could break for a hiker without "
    "signal, then check that what is live still answers.",
    steps=("code-reviewer", "monitoring"),
    every=Every("07:15", WORKDAYS),
    works=(
        Work(
            (
                Answer(
                    "Two pull requests read: one is fine, one can lose a recorded hike",
                    "**#212, Arabic trail names:** fine.\n\n**#214, new recorder:** when the phone closes the app during a hike, "
                    "the last 10 minutes are kept only in memory [1]. A hiker who comes back to the app loses them.",
                    ("github.read: pull request 214, src/recorder/session.ts",),
                ),
                Answer(
                    "Hold #214 until the recorder saves as it goes; all that is live answers",
                    "**Before you merge #214**\n- `src/recorder/session.ts` keeps points in memory and writes them every 10 "
                    "minutes [1]. If the phone closes the app, those points are gone\n- There is a test for a hike that ends, "
                    "but none for a hike that is cut off\n\n**#212** (Arabic trail names) can go.\n\n**Live now:** 6 of 6 "
                    "addresses answer, and the last build on main passed [2].",
                    ("github.read: pull request 214", "uptime.read: 6 addresses"),
                ),
            ),
            Review(
                "ready",
                "The risk is real and the file is named.",
                ("Merging is always your step. The Board never decides on code.",),
            ),
            decision=None,
            earlier=(
                Round(
                    Answer(
                        "The new recorder may have some problems",
                        "Pull request 214 changes the recorder a lot. There may be problems with data, so please test it well "
                        "before the release.",
                        ("github.read: pull request 214",),
                    ),
                    Review(
                        "needs_changes",
                        "“Test it well” is not a review.",
                        (
                            "Which data can be lost, when, and in which file?",
                            "Say which test is missing.",
                        ),
                    ),
                ),
            ),
            unseen=True,
        ),
        Work(
            (
                Answer(
                    "One pull request read, no risk found",
                    "**#209, faster start:** loads the map after the list. Fine.",
                    ("github.read: pull request 209",),
                ),
                Answer(
                    "Nothing holds #209 back",
                    "The change only moves when the map loads, and two tests cover it [1]. All 6 "
                    "addresses answer.",
                    ("github.read: pull request 209",),
                ),
            ),
            READY,
            back=1,
            decision="accepted",
        ),
    ),
)

VOICES = Chain(
    key="what-hikers-say",
    name="What hikers say",
    task="Take this week's reviews, check them against our numbers, see how other apps solve the top complaint, and write "
    "me one page: what to fix first and what to tell the hikers.",
    steps=("app-feedback", "analytics", "research-competitors", "content-writer"),
    every=Every("16:00", ("friday",)),
    works=(
        Work(
            (
                Answer(
                    "Battery is the complaint of the week: 13 of 47 reviews",
                    "13 of 47 reviews name the battery, 12 of them on version 3.8 [1].",
                    ("https://store-a.example/trailmate/reviews",),
                ),
                Answer(
                    "The numbers agree: long hikes are cut short since 3.8",
                    "Recorded hikes of more than 5 hours that end early went from 4% to 11% since version 3.8 [1].",
                    ("supabase.read: last 30 days",),
                ),
                Answer(
                    "Others ask the phone for its place less often on straight paths",
                    "Two apps say in their notes that they ask every 15 seconds on straight paths and more often in turns "
                    "[1] [2].",
                    ("https://ridgeway-app.example/notes", "https://peakbook.example/changelog"),
                ),
                Answer(
                    "Fix the battery first. Here is what to tell the hikers",
                    "**Fix first: battery use while recording.** 13 of 47 reviews this week name it, and long hikes that end "
                    "early went from 4% to 11% since version 3.8 [1] [2]. Two other apps ask for the place less often on "
                    "straight paths [3].\n\n**What to tell them, ready to paste under the reviews:**\n\n*“You are right: "
                    "since version 3.8 the recorder uses too much battery on long hikes. We are working on it. Until then, "
                    "“Save battery” in the settings gives you about two hours more. Thank you for telling us.”*",
                    (
                        "https://store-a.example/trailmate/reviews",
                        "supabase.read: last 30 days",
                        "https://ridgeway-app.example/notes",
                    ),
                ),
            ),
            Review("ready", "One clear choice, and the note to hikers promises no date."),
            decision="accepted",
            earlier=(
                Round(
                    Answer(
                        "Battery fix coming next week!",
                        "Dear hikers, great news: the battery problem will be fixed next week, "
                        "and version 3.9 will use half the battery.",
                    ),
                    Review(
                        "needs_changes",
                        "It promises a date and a number nobody gave it.",
                        (
                            "Take out “next week” and “half the battery”: neither is in any source.",
                            "Tell hikers what they can do today.",
                        ),
                    ),
                ),
            ),
        ),
    ),
)

BUSINESS = Business(
    id="trailmate",
    name="Trailmate",
    summary="Hiking app, run by one person",
    cap=3_500,
    agents=(CODE, FEEDBACK, ANALYTICS, MONITORING, RESEARCH, CONTENT, COSTS),
    chains=(RELEASE, VOICES),
    proposals=(
        Proposal(
            "battery-card",
            "app-feedback",
            "the idea board",
            "Put the battery problem at the top of the list",
            {
                "List": "Fix next",
                "Card": "Recorder uses too much battery since version 3.8",
                "Why": "13 of 47 reviews this week name it",
            },
            When(0, "21:42"),
            status="sent",
            outside=True,
        ),
        Proposal(
            "watch-card",
            "app-feedback",
            "the idea board",
            "Add the idea of a watch app",
            {"List": "Maybe later", "Why": "Asked for in 3 reviews this month"},
            When(6, "21:42"),
            status="rejected",
            outside=True,
        ),
    ),
    lessons=(
        Lesson(
            "no-dates",
            "content-writer",
            "Never give hikers a date or a number for a fix unless it is in the task. Tell them what they can do today.",
            "chain.review",
            (
                Correction(
                    "review",
                    When(1, "16:52"),
                    points=("Take out “next week” and “half the battery”.",),
                    verdict="needs_changes",
                ),
                Correction(
                    "review",
                    When(15, "16:52"),
                    points=("Nobody promised a release on Monday.",),
                    verdict="needs_changes",
                ),
            ),
        ),
        Lesson(
            "name-the-file",
            "code-reviewer",
            "Name the file, what can go wrong for a hiker, and the test that is missing.",
            "chain.review",
            (
                Correction("review", When(19, "07:24"), points=("Which file?",), verdict="needs_changes"),
                Correction(
                    "review",
                    When(22, "07:24"),
                    points=("What would the hiker see?",),
                    verdict="needs_changes",
                ),
            ),
            status="active",
            since=When(18, "12:10"),
            helped=8,
            corrected=1,
        ),
        Lesson(
            "small-numbers",
            "analytics",
            "Say how many people a trend rests on. Below 100, call it a hint.",
            "person.taught",
            status="active",
            since=When(20, "10:00"),
            helped=5,
        ),
    ),
    talks=(
        Talk(
            "battery",
            "team-product",
            When(0, "21:44"),
            (
                Say(
                    "app-feedback",
                    "All four battery reviews today name version 3.8. Did the recorder change in it?",
                    asks=True,
                ),
                Say(
                    "code-reviewer",
                    "Yes. Since 3.8 it asks the phone for its place every 2 seconds, before it was 10. Pull request "
                    "198 changed it for tighter turns.",
                    after=3,
                ),
                Say(
                    "app-feedback",
                    "Then that is the likely cause. I have put it on a card for the owner.",
                    after=5,
                ),
            ),
        ),
        Talk(
            "family-plan",
            "project",
            When(1, "08:30"),
            (
                Say(
                    "analytics",
                    "Two reviews a week ask for a family plan, and three of five other apps have one. Should I work out "
                    "what it could bring? I need to know the price you have in mind.",
                    asks=True,
                ),
            ),
        ),
        Talk(
            "board-report",
            "board",
            When(2, "17:05"),
            (
                Say(
                    "content-writer",
                    "This week's page is ready: the battery first, then nothing else. The first try promised a date "
                    "and was sent back. The second one tells hikers what they can do today.",
                ),
            ),
        ),
        Talk(
            "thanks",
            "project",
            When(3, "12:15"),
            (
                Say(None, "Please leave the watch app for now. I will not build it this year."),
                Say(
                    "app-feedback",
                    "Understood. I still count the reviews that ask for it, but I will not bring it up.",
                    after=555,
                ),
            ),
        ),
    ),
    cards=(
        CardOf(
            "revenue",
            "Subscriptions",
            "RevenueCat",
            (
                Number("Monthly revenue", "USD", 314_000, 1_250, 600),
                Number("Active subscribers", "count", 628, 2, 2),
                Number("Trials", "count", 41, 0, 5),
            ),
        ),
        CardOf(
            "github",
            "Code",
            "GitHub",
            (
                Number("Open issues", "count", 9, 0, 2),
                Number("Open pull requests", "count", 2, 0, 1),
                Number("Failing builds", "count", 0),
            ),
            flags=(
                Flag(
                    "The build of the offline maps branch failed.", When(1, "18:20"), until=When(1, "20:10")
                ),
            ),
            notes=(("The newest build on main passed.", When(0, "06:40")),),
        ),
        CardOf(
            "reviews",
            "App reviews",
            "App stores",
            (
                Number("New this week", "count", 47, 0, 9),
                Number("Name the battery", "count", 13, 1, 1),
            ),
        ),
        CardOf(
            "supabase",
            "Backend",
            "Supabase",
            (
                Number("Services healthy", "count", 5),
                Number("Requests in 24 hours", "count", 184_220, 1_480, 9_000),
            ),
        ),
    ),
    outages=(Outage("The map server", When(9, "11:48"), 3),),
    pages=6,
    scout=Scout(
        "A hiking app for phones with offline maps, a recorder and a yearly plan. One person builds and runs all of it, so "
        "the agents that save the most time read reviews, check changes and watch the servers.",
        (
            Advice(
                "code-reviewer",
                True,
                "One person writes and merges all changes; nobody reads them a second time.",
                ("src/recorder/session.ts", ".github/workflows/build.yml"),
            ),
            Advice(
                "app-feedback",
                True,
                "The app is in two stores and answers reviews by hand.",
                ("store/listing.md",),
            ),
            Advice(
                "analytics",
                True,
                "Subscriptions and use are measured, but nobody sums them up.",
                ("package.json: react-native-purchases",),
            ),
            Advice(
                "monitoring",
                True,
                "Hikers depend on the map server and the hourly weather job.",
                ("jobs/weather-hourly.ts",),
            ),
            Advice(
                "research-competitors", True, "The price page compares with other apps.", ("site/pricing.md",)
            ),
            Advice(
                "content-writer",
                True,
                "Release notes and trail pages are written each week.",
                ("site/trails/",),
            ),
            Advice("cost-watcher", True, "Map traffic is paid by use.", ("infra/maps.md",)),
            Advice(
                "head-of-operations",
                False,
                "Seven agents and one owner who reads everything: not needed yet.",
            ),
        ),
        "Trailmate is a hiking app for iPhone and Android with offline maps, a hike recorder and weather warnings. One person "
        "builds and runs it. It earns money with a yearly and a monthly plan.\n\nWhat matters most: a hiker without signal "
        "must never lose a map or a recorded hike.\n\nRules: never promise a date or a feature. Never merge or release "
        "anything. Be honest about small numbers.",
        ("README.md", "docs/recorder.md", "site/pricing.md"),
        When(24, "19:00"),
    ),
    repo="sample-trailmate/app",
    languages={"TypeScript": 684_000, "Swift": 71_500, "Kotlin": 66_200, "PLpgSQL": 24_900, "Shell": 4_300},
    providers=(
        Provider("github", "GitHub", "code", (".github/workflows/build.yml",)),
        Provider("app-store", "App Store", "stores", ("ios/Podfile",)),
        Provider("google-play", "Google Play", "stores", ("android/app/build.gradle",)),
        Provider("revenuecat", "RevenueCat", "payments", ("package.json: react-native-purchases",)),
        Provider(
            "supabase", "Supabase", "data", ("package.json: @supabase/supabase-js", "supabase/config.toml")
        ),
        Provider("healthchecks", "Healthchecks", "monitoring", ("jobs/weather-hourly.ts",)),
    ),
    folders=(
        Folder(
            "C:\\Trailmate\\Notes",
            "local_only",
            {
                "bills/maps.csv": "month,traffic_gb,plan_gb,usd\nthis month,640,1000,49\nlast month,702,1000,49\n",
                "ideas/family-plan.md": "# Family plan\n\nUp to 5 people.\nOpen question: one bill, or each their own?\n",
                "ideas/watch.md": "# Watch app\n\nNot this year.\n",
                "docs/recorder.md": "# The recorder\n\nAsks the phone for its place every 2 seconds since version 3.8.\nBefore 3.8: "
                "every 10 seconds.\nPoints are written to disk every 10 minutes.\n",
            },
            blocked=("keys/store-signing.p12",),
        ),
    ),
    slips=(
        Slip(
            When(2, "14:00"),
            "connector_read_failed",
            "weather job",
            "The weather job of Trailmate did not check in at 14:00.",
            "The weather service answered “too many requests”.",
            "Nothing to do. It works again since 16:00; the agent wrote down how to avoid it.",
        ),
        Slip(
            When(0, "21:33"),
            "agent_answer_refused",
            "agent runner",
            "An answer of the App Feedback agent was refused by code and asked for again.",
            "One quote was not word for word in any review it had read.",
            "Nothing to do. The second answer had only real quotes.",
            role="app-feedback",
        ),
    ),
)
