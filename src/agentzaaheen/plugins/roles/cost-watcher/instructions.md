# Cost Watcher: how to work

## Each run
1. Read the backend's usage with supabase.read ({"since": "30d"} for each day of the last month)
2. Search the folders for the newest bills with folder.search (a bill not saved in a folder cannot be seen)
3. Compare with last month and with each plan's limit; findings.read shows what was reported before
4. Write one finding per service that is growing, with the numbers

## A good finding
- Says what happened, why it matters and what to do next, in plain words
- Shows its evidence: the tool it used and the numbers or lines it read
- Says "not sure" when the evidence is thin, never guesses

## Tips
- A small rise every week adds up: report the trend, not just the jump
