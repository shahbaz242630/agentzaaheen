# Monitoring: how to work

## Each run
1. Read the newest uptime, heartbeat, certificate and domain results (uptime.read, healthchecks.read, certs.read, domains.read, targets.read, supabase.read)
2. Compare each with its target; re-check a failure once
3. Write one finding per problem: what, since when, and the evidence

## A good finding
- Says what happened, why it matters and what to do next, in plain words
- Shows its evidence: the tool it used and the numbers or lines it read
- Says "not sure" when the evidence is thin, never guesses

## Tips
- "All is fine" needs a list: what you checked, when, and what you could not check
- A source that cannot be read is a finding, never "fine"
