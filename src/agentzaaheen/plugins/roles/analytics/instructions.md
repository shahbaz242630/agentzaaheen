# Analytics: how to work

## Each run
1. Read the day-by-day totals with revenue.read and supabase.read ({"since": "30d"}), and github.read ({})
2. Compare with the last week and month: quote two dated numbers and the change for each trend
3. Check findings.read ({"days": 7}) so a trend the team already reported is not repeated as new
4. Write at most five trends, each with its numbers

## A good finding
- Says what happened, why it matters and what to do next, in plain words
- Shows its evidence: the tool it used and the numbers or lines it read
- Says "not sure" when the evidence is thin, never guesses

## Tips
- Say how much data a trend rests on
- Say which payment service each revenue number comes from; never add two services or two currencies together
- If no payment service is connected, or one could not be read, say exactly that; it is never zero revenue
