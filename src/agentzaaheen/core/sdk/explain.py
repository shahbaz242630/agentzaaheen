"""The error catalogue: every reason code in plain English (what broke, why, what to do).

Codes stay short and machine-safe (``net.timeout``); this turns one into words
a non-engineer can act on. Logs, the dashboard and alerts all render the same
text from here, so a failure reads the same wherever it is seen.

``{vendor}`` in the text becomes the source's name ("Paddle"), or "the
service" when there is none. An unknown code still gets an answer that says
so, never an empty line.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Explanation:
    """One code in words. ``what`` broke, the likely ``why``, and ``fix``: what to do now."""

    code: str
    what: str
    why: str
    fix: str

    def line(self) -> str:
        """All three parts as one readable line."""
        return f"{self.what} Why: {self.why} What to do: {self.fix}"


# Vendor-neutral on purpose: where the key is made differs per vendor (each connector's manifest says how).
_NEW_KEY = (
    "Create a new read-only key in {vendor}'s settings, "
    "with only the access its connector lists, and save it."
)
_WAIT = (
    "Nothing yet: Agent Zaaheen retries on the next scheduled sync. "
    "If it keeps happening, check {vendor}'s status page."
)
_TELL_CLAUDE = "Report it to Claude with the code; it needs a code fix, not a retry."
_TELL_IF_REPEATS = "Report it to Claude with the code if it repeats."

# code: (what, why, fix)
_CATALOGUE: dict[str, tuple[str, str, str]] = {
    # ---- network: one outbound call
    "net.blocked": (
        "Agent Zaaheen refused to send a request to {vendor}.",
        "The address broke a safety rule (not https, not on the allowlist, or a redirect).",
        "Do not loosen the rule. " + _TELL_CLAUDE,
    ),
    "net.timeout": (
        "{vendor} took too long to answer.",
        "{vendor} is slow or overloaded, or the internet connection is poor.",
        _WAIT,
    ),
    "net.unavailable": (
        "Agent Zaaheen could not reach {vendor}.",
        "No internet connection, a DNS problem, or {vendor} is down.",
        "Check this machine's internet connection. " + _WAIT,
    ),
    "net.auth": (
        "{vendor} refused our API key.",
        "The key has expired, was revoked, or lacks read permission.",
        _NEW_KEY,
    ),
    "net.rate_limited": (
        "{vendor} asked us to slow down.",
        "Too many requests in a short time; we kept getting 'try later' after every retry.",
        _WAIT,
    ),
    "net.server_error": (
        "{vendor} had an error on its side.",
        "{vendor}'s servers failed (a 5xx error) on every retry.",
        _WAIT,
    ),
    "net.retry_busy": (
        "{vendor} asked us to slow down, so Agent Zaaheen waits and tries again.",
        "Too many requests in a short time (a 429, or a 'slow down' 403); one wait usually clears it.",
        "Nothing to do unless it keeps failing; then a 'slow down' error follows with its own fix.",
    ),
    "net.retry_server_error": (
        "{vendor} had a short error on its side, so Agent Zaaheen waits and tries again.",
        "{vendor}'s servers failed once (a 5xx error); this is usually brief and the retry works.",
        "Nothing to do unless it keeps failing; then a 'server error' follows with its own fix.",
    ),
    "net.client_error": (
        "{vendor} rejected our request.",
        "The request no longer matches what {vendor} expects; its API may have changed.",
        _TELL_CLAUDE,
    ),
    "net.too_large": (
        "{vendor} sent more data than Agent Zaaheen accepts in one answer.",
        "The response was over the size cap, which protects this machine.",
        _TELL_CLAUDE,
    ),
    "net.bad_response": (
        "{vendor} sent an answer Agent Zaaheen could not read.",
        "It was not the JSON we expect; possibly an outage page or an API change.",
        _WAIT,
    ),
    # ---- source: a connector, after the network layer
    "source.unavailable": (
        "{vendor} could not be read just now.",
        "A timeout, a dropped connection or an error on {vendor}'s side.",
        _WAIT,
    ),
    "source.refused": (
        "The request to {vendor} was refused.",
        "A safety rule blocked it, or {vendor} rejected the request.",
        _TELL_CLAUDE,
    ),
    "source.auth": (
        "{vendor} refused our API key.",
        "The key has expired, was revoked, or lacks read permission.",
        _NEW_KEY,
    ),
    "source.rate_limited": (
        "{vendor} asked us to slow down.",
        "Too many requests in a short time.",
        _WAIT,
    ),
    "source.bad_response": (
        "{vendor}'s data broke one of our rules, so none of it was saved.",
        "An answer was unreadable or did not add up (for example, tax larger than the amount).",
        _TELL_CLAUDE,
    ),
    "source.unknown_value": (
        "{vendor} sent a value Agent Zaaheen does not know yet, so none of it was saved.",
        "{vendor} has probably added a new status or type.",
        _TELL_CLAUDE,
    ),
    "source.too_much_data": (
        "{vendor} had more data than one sync may read.",
        "We stop at a page limit so one sync cannot run forever.",
        _TELL_CLAUDE,
    ),
    # ---- store: the database
    "store.unavailable": (
        "Agent Zaaheen could not reach its database.",
        "The database is stopped, restarting or out of resources.",
        "Check that the database is running (on the laptop: uv run python -m tools.dev_db up).",
    ),
    "store.conflict": (
        "The database refused a duplicate record.",
        "The same item was written twice at once.",
        "Usually harmless; the next sync repairs it. " + _TELL_IF_REPEATS,
    ),
    "store.rejected": (
        "The database refused a record that broke one of its rules.",
        "The data failed a safety check stored in the database itself.",
        _TELL_CLAUDE,
    ),
    "store.denied": (
        "The database refused permission.",
        "Agent Zaaheen tried something its database role may not do (by design, e.g. deleting history).",
        _TELL_CLAUDE,
    ),
    "store.failed": (
        "A database operation failed.",
        "An unexpected database error.",
        "Check the database is healthy and has free disk space. " + _TELL_CLAUDE,
    ),
    "store.schema_mismatch": (
        "The database layout does not match this version of Agent Zaaheen.",
        "The database is newer or older than the code, or set up by hand.",
        "Do not start the agents. " + _TELL_CLAUDE,
    ),
    "store.migration_changed": (
        "A past database change has been edited.",
        "Someone altered a migration that already ran; history must never change.",
        "Do not start the agents. " + _TELL_CLAUDE,
    ),
    "store.naive_time": (
        "A time without a timezone reached the database.",
        "A bug in Agent Zaaheen's code.",
        _TELL_CLAUDE,
    ),
    # ---- vault: secrets
    "vault.bad_key_file": (
        "The vault's master key file is unreadable.",
        "It is missing, damaged or in the wrong format.",
        "Restore the master key file from its offline backup. "
        "Do not create a new one: old secrets would be lost.",
    ),
    "vault.key_file_too_open": (
        "The vault refused to use its master key file.",
        "Other users on this machine can read the file.",
        "Restrict the file so only the Agent Zaaheen account can read it.",
    ),
    "vault.unknown_key": (
        "A secret was sealed with a master key this machine does not have.",
        "The key was rotated away, or the secret came from another machine.",
        "Restore the older master key from backup, or save the secret again.",
    ),
    "vault.tampered_or_wrong_slot": (
        "A stored secret failed its integrity check, so it was not used.",
        "The sealed data was altered, or copied to the wrong slot.",
        "Save the secret again. If you did not change anything, treat this as a possible break-in.",
    ),
    "vault.secret_too_large": (
        "A secret is too large to store.",
        "Something that is not a key was pasted in.",
        "Copy just the key and save it again.",
    ),
    "vault.secret_empty": (
        "An empty secret was refused.",
        "Nothing was pasted in.",
        "Copy the key again and save it.",
    ),
    "vault.unsupported_format": (
        "A stored secret is in a format this version cannot read.",
        "It was sealed by a newer or damaged version.",
        "Save the secret again. " + _TELL_IF_REPEATS,
    ),
    # ---- credentials: the key-expiry check and the broker
    "credential.expiring": (
        "The {vendor} API key expires within 14 days.",
        "Vendor keys are issued with an end date; after it, every sync will fail.",
        _NEW_KEY + " Do it before the date shown.",
    ),
    "credential.expired": (
        "The {vendor} API key has expired, so {vendor} numbers will stop updating.",
        "The key passed its end date.",
        _NEW_KEY,
    ),
    "credential.refused": (
        "{vendor} refused our API key on the last sync.",
        "The key has expired, was revoked, or lost read permission.",
        _NEW_KEY,
    ),
    "credential.no_date": (
        "We do not know when the {vendor} API key expires.",
        "No end date was recorded when the key was saved.",
        "Look up the key's end date in {vendor} and save the key again with that date.",
    ),
    "credential.missing": (
        "No {vendor} API key is saved, so {vendor} cannot be read.",
        "The key was never saved for this project, or was removed.",
        _NEW_KEY,
    ),
    # ---- collector, freshness, policy
    "collect.crashed": (
        "The {vendor} sync crashed.",
        "A bug in Agent Zaaheen's code, not an outage.",
        _TELL_CLAUDE,
    ),
    "freshness.stale": (
        "{vendor} numbers are out of date, so they show as unknown.",
        "No successful sync for over twice the schedule.",
        "Look at the last sync error for {vendor}; it says what failed.",
    ),
    "freshness.alert": (
        "{vendor} numbers have been out of date for a long time.",
        "No successful sync for over six times the schedule.",
        "Look at the last sync error for {vendor} and fix it today.",
    ),
    "freshness.never": (
        "{vendor} has never synced, so there are no numbers yet.",
        "The connector is new or has never succeeded.",
        "Check the {vendor} key is saved, then wait for the first sync.",
    ),
    # ---- daily summaries and the morning briefing (F17 slice 6)
    "briefing.no_topic": (
        "The morning briefing was kept on the dashboard and not sent to the phone.",
        "No ntfy topic was given when the dashboard started.",
        "Start the dashboard with --ntfy-topic-env AGENTZAAHEEN_NTFY_TOPIC to have it sent.",
    ),
    "summary.not_valid": (
        "A daily summary could not be made: one of its facts broke the summary's own limits.",
        "A bug in Agent Zaaheen's code (nothing was guessed or saved).",
        _TELL_CLAUDE,
    ),
    "scout.unreadable": (
        "The scout's saved advice could not be read, so it is left out.",
        "It was saved by an older version of Agent Zaaheen, or it is damaged.",
        "Ask the scout again on the workspace's Agents tab.",
    ),
    # ---- the customer-name check (white label G24)
    "name_check.source_failed": (
        "Customer names could not be read from {vendor}.",
        "Something unexpected went wrong while reading them; nothing was guessed or kept.",
        "Press Refresh now to try again. " + _TELL_IF_REPEATS,
    ),
    "name_check.not_saved": (
        "Customer names were read from {vendor}, but their fingerprints could not be saved.",
        "The laptop database did not answer; the names were dropped, not kept.",
        "Check that the laptop database is running, then press Refresh now.",
    ),
    "name_check.key_unopened": (
        "The saved {vendor} key could not be opened, so customer names were not read from it.",
        "The vault's master key is missing, or changed since the key was saved.",
        "Connect {vendor} again on the Customize page.",
    ),
    # ---- the model gate and the models' own answers (core.llm_gateway): nothing was sent, or no answer came
    "model.customer_data": (
        "Not sent to the cloud model: the question, this conversation or the project facts hold what looks "
        "like a customer's name or details.",
        "Customer data never leaves for a cloud model; a name on the customer-name list, an email address, "
        "a phone or card number or a customer ID counts, and so does having no name list at all.",
        "Start a New chat without them, or ask the local model. If a name that is not a customer's is "
        "caught, the owner can take it off the list (Customize, Settings, Customer names).",
    ),
    "model.secret": (
        "Not sent to the model: something in it looks like a secret key.",
        "A key or password never leaves for any model.",
        "Start a New chat without it.",
    ),
    "model.no_model": (
        "Not sent: this job runs as plain code, with no model.",
        "Its role's model level is 0.",
        "Nothing to do unless the job should use a model; then give its role a model level.",
    ),
    "model.above_role_level": (
        "Not sent: this job asked for a stronger model than its role may use.",
        "Each role has a highest model level, and the gate never lets a call go above it.",
        "Nothing to do unless the job really needs the stronger model; then raise its role's level.",
    ),
    "model.no_use": (
        "Not sent to the cloud model: the call did not say what it was for.",
        "Every cloud call names its use, so its monthly cap can count it.",
        _TELL_CLAUDE,
    ),
    "model.use_cap_reached": (
        "Not sent: this month's spending cap for this use of cloud models is reached.",
        "The cap stops spending before it runs over.",
        "Wait for next month, or use the local model.",
    ),
    "model.total_stop_reached": (
        "Not sent: this month's total spending stop for cloud models is reached.",
        "The total stop holds every cloud call until next month.",
        "Wait for next month, or use the local model.",
    ),
    "model.no_host": (
        "Not sent: no model host is set up to do this job.",
        "No connected model host does this model level.",
        "Add a model host that does this job (Customize, Model hosts).",
    ),
    "model.no_price": (
        "Not sent to the cloud model host: it has no price saved.",
        "Without a price the spending caps could not count the call, so it is never sent.",
        "Save the host's prices (Customize, Model hosts).",
    ),
    "model.unreachable": (
        "The model could not be reached.",
        "The model server is not running, or the connection to it failed.",
        "Check the model server is running, then ask again.",
    ),
    "model.declined": (
        "The model declined to answer.",
        "The model's own safety check stopped the answer.",
        "Ask again in other words.",
    ),
    # ---- email: an approved reply to an email that came to a shared mailbox (ADR-SEC-020)
    "email.shared_mailbox_reply": (
        "The reply was not sent: the email came to a shared mailbox.",
        "Sending from a shared mailbox needs another permission (Mail.Send.Shared) that is not part of "
        "Agent Zaaheen yet, so such a reply is refused before anything leaves.",
        "Reply from Outlook itself. Replies from shared mailboxes come later.",
    ),
    "policy.bad_switch_row": (
        "A kill-switch record is unreadable, so all agents were stopped.",
        "The switch data is damaged; Agent Zaaheen fails safe by stopping everything.",
        _TELL_CLAUDE,
    ),
}

KNOWN_CODES = frozenset(_CATALOGUE)


def explain(code: str, *, vendor: str | None = None) -> Explanation:
    """``code`` in plain English. ``vendor`` is the source name (``paddle`` reads as "Paddle")."""
    name = vendor[:1].upper() + vendor[1:] if vendor else "the service"
    entry = _CATALOGUE.get(code)
    if entry is None:
        return Explanation(
            code,
            "Something failed with a code Agent Zaaheen has no description for.",
            "The code is new or misspelled.",
            _TELL_CLAUDE,
        )
    what, why, fix = (_sentence(part.replace("{vendor}", name)) for part in entry)
    return Explanation(code, what, why, fix)


def _sentence(text: str) -> str:
    """Capitalise the first letter, so "the service is slow" reads as a sentence."""
    return text[:1].upper() + text[1:]
