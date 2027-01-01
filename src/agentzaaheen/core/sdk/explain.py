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
_AGENT_FIXES = (
    "Nothing yet: the agent was told the rule and may try again. If one agent keeps doing it, "
    "report it to Claude with the code."
)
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
    "net.page_closed": (
        "The web page did not let Agent Zaaheen read it.",
        "The site wants a login or turns automatic readers away; no key of ours is involved.",
        "Nothing to fix: the agent can use another page. Open it in a browser if you need what it says.",
    ),
    # ---- args: an agent's own tool call was wrong, so nothing was sent (the agent is told how to fix it)
    "args.missing": (
        "The tool call came without the argument the tool needs.",
        "The agent left it out.",
        _AGENT_FIXES,
    ),
    "args.wrong_name": (
        "The tool call's argument had a name the tool does not know.",
        "The agent used another name than the one in the tool's description.",
        _AGENT_FIXES,
    ),
    "args.extra": (
        "The tool call had more arguments than the tool takes.",
        "The agent added an argument the tool's description does not name.",
        _AGENT_FIXES,
    ),
    "args.wrong_type": (
        "The tool call's argument was the wrong kind of value.",
        "The agent sent, for example, a list where the tool takes one text.",
        _AGENT_FIXES,
    ),
    "args.empty": (
        "The tool call's argument was empty.",
        "The agent sent no words, or only spaces.",
        _AGENT_FIXES,
    ),
    "args.too_long": (
        "The tool call's argument was longer than the tool allows.",
        "The agent wrote too much; the text is never cut for it.",
        _AGENT_FIXES,
    ),
    "args.bad_characters": (
        "The tool call's argument held a line break or another control character.",
        "The agent wrote it on more than one line, or copied a hidden character.",
        _AGENT_FIXES,
    ),
    "args.bad_address": (
        "The web address in the tool call is not one Agent Zaaheen may open.",
        "It was not a plain public https address.",
        _AGENT_FIXES,
    ),
    "args.bad_value": (
        "The tool call's argument was not one of the values the tool takes.",
        "The agent wrote a value of another form than the tool's description gives.",
        _AGENT_FIXES,
    ),
    "args.out_of_range": (
        "The number in the tool call was outside what the tool allows.",
        "The agent asked for too many or too few.",
        _AGENT_FIXES,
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
    # ---- connections: how the last read of a connected service ended
    "read.failed": (
        "{vendor} could not be read.",
        "The read failed for a reason it did not name.",
        _TELL_IF_REPEATS,
    ),
    "read.crashed": (
        "The reading of {vendor} crashed.",
        "A bug in Agent Zaaheen's code, not an outage.",
        _TELL_CLAUDE,
    ),
    "email.refresh_refused": (
        "{vendor} refused to renew our access to the mailbox.",
        "The sign-in may have ended or been withdrawn; it is tried a few times before reading stops.",
        "Nothing yet. If it goes on, connect the mailbox again on the Connectors tab.",
    ),
    "email.reconnect_needed": (
        "{vendor} no longer accepts our sign-in to the mailbox, so it is not read.",
        "The sign-in ended, was withdrawn or allows too little.",
        "Connect the mailbox again on the Connectors tab.",
    ),
    "email.scopes_widened": (
        "{vendor} gave us more access to the mailbox than reading, so reading was stopped.",
        "Agent Zaaheen reads mail with read-only access and deletes any wider access at once.",
        "Take the extra permissions off the app at {vendor}, then connect the mailbox again.",
    ),
    "email.no_token": (
        "{vendor} can not be read: a part of its sign-in is missing here.",
        "The mailbox's saved sign-in is gone or can not be opened.",
        "Connect the mailbox again on the Connectors tab.",
    ),
    "email.no_mailbox": (
        "{vendor} can not be read: it is connected, but no mailbox is kept for it here.",
        "The connection and its mailbox no longer belong together.",
        "Connect the mailbox again on the Connectors tab.",
    ),
    # ---- email: an approved reply to an email that came to a shared mailbox (ADR-SEC-020)
    "email.shared_mailbox_reply": (
        "The reply was not sent: the email came to a shared mailbox that cannot reply from here yet.",
        "Replies go from a shared mailbox only through an Outlook sender added with 'Also reply from shared "
        "mailboxes', so this reply was refused before anything left.",
        "Reply from Outlook this time. To send such replies from here, the owner adds the Outlook sender on "
        "the Connectors tab with 'Also reply from shared mailboxes'.",
    ),
    # ---- an agent's run or task that did not end with an answer (ADR-049: its "blocked" note on the board)
    "run.stop_all": (
        "It did not run: the stop-all switch is on.",
        "The stop-all switch holds every agent until it is switched off.",
        "Switch stop-all off when it is safe, then give the task again.",
    ),
    "run.workspace_frozen": (
        "It did not run: this project's stop switch is on.",
        "A stopped project's agents do not run.",
        "Switch the project's stop off when it is safe, then give the task again.",
    ),
    "run.agent_paused": (
        "It did not run: this agent is paused.",
        "A paused agent does not run until it is resumed.",
        "Resume the agent on the Agents tab, then give the task again.",
    ),
    "run.no_agent": (
        "It did not run: the agent is no longer in this project.",
        "The agent was removed after the task was given.",
        "Add the agent again on the Agents tab if it is still needed.",
    ),
    "run.agent_off": (
        "It did not run: this agent is switched off.",
        "An agent works only while it is switched on.",
        "Switch the agent on on the Agents tab, then give the task again.",
    ),
    "run.workspace_off": (
        "It did not run: this project's agents are switched off.",
        "A project's agents work only while the project's switch is on.",
        "Switch the project's agents on, then give the task again.",
    ),
    "run.no_workspace_cap": (
        "It did not run: this project has no monthly cap.",
        "Without a cap nothing may be spent, so no agent runs.",
        "Set a monthly cap for the project, then give the task again.",
    ),
    "run.no_agent_cap": (
        "It did not run: this agent has no monthly cap.",
        "Without a cap nothing may be spent, so the agent does not run.",
        "Set a monthly cap for the agent on its page, then give the task again.",
    ),
    "run.workspace_cap_used": (
        "It did not run: this project's monthly cap is used up.",
        "The cap stops spending before it runs over.",
        "Wait for next month, or raise the project's cap.",
    ),
    "run.agent_cap_used": (
        "It did not run: this agent's monthly cap is used up.",
        "The cap stops spending before it runs over.",
        "Wait for next month, or raise the agent's cap.",
    ),
    "run.no_frozen_pack": (
        "It did not run: the agent's saved job description could not be found.",
        "Every run works from the role version saved when the agent was added.",
        _TELL_CLAUDE,
    ),
    "run.wrong_role": (
        "It did not run: the work given does not belong to this agent's role.",
        "A run only does its own role's work.",
        _TELL_CLAUDE,
    ),
    "run.too_many_tools": (
        "It did not run: it was given more tools than one run may use.",
        "A run holds only a small set of tools, to keep it focused and safe.",
        "Take some tools away from the agent, then give the task again.",
    ),
    "run.unknown_tool": (
        "It did not run: it was given a tool that does not exist.",
        "A tool was removed or renamed after it was given.",
        "Check the agent's tools on its page, then give the task again.",
    ),
    "run.tool_not_in_role": (
        "It did not run: it was given a tool its job description does not name.",
        "An agent only uses the tools its role lists.",
        "Take that tool away from the agent, then give the task again.",
    ),
    "run.tool_not_granted": (
        "It did not run: it needs a tool that a person has not given it yet.",
        "Some tools need a person's yes before an agent may use them.",
        "Give the tool on the agent's page if it should have it, then give the task again.",
    ),
    "run.tool_above_permission": (
        "It did not run: one of its tools needs more permission than its role has.",
        "An agent never uses a tool above its role's highest permission.",
        "Take that tool away from the agent, then give the task again.",
    ),
    "run.start_not_written": (
        "It did not run: its start could not be saved.",
        "The database did not take the run's start, so the run never began.",
        "Check the database is running, then give the task again.",
    ),
    "run.time_budget": (
        "It ran out of time.",
        "Every run has a time limit, and this one used it all.",
        "Give the task again, smaller if you can.",
    ),
    "run.crashed": (
        "It stopped on an error in its own code.",
        "Something in the agent broke while it worked.",
        _TELL_IF_REPEATS,
    ),
    "run.bad_result": (
        "Its result came back in the wrong form, so it was not kept.",
        "Every run must hand back its result in one fixed form.",
        _TELL_CLAUDE,
    ),
    "run.end_not_written": (
        "Its end could not be saved.",
        "The database did not take the run's result.",
        "Check the database is running, then give the task again.",
    ),
    "run.nothing_new": (
        "It found the same as in its last finding, so nothing was saved again.",
        "On its own schedule, an agent saves only what is new.",
        "Nothing to do: read its earlier finding.",
    ),
    "run.leak_held_back": (
        "Something it found was not kept: it held a key, a password or private details.",
        "The leak check never keeps a secret.",
        "Nothing to do: the rest of its work was kept.",
    ),
    "run.message_held_back": (
        "A note for the message board was not kept: it held a key, a password or private details.",
        "The leak check never keeps a secret on the board.",
        "Nothing to do: the agent's work was kept; only the note was not.",
    ),
    "run.message_refused": (
        "A note for the message board was not kept.",
        "The note was outside the agent's channels, or its conversation was closed.",
        "Nothing to do: the agent's work was kept; only the note was not.",
    ),
    "run.bookmarks_unreadable": (
        "It did not run: where it got to last time could not be read.",
        "The database did not answer when the run started.",
        "Check the database is running, then give the task again.",
    ),
    "run.needs_a_look": (
        "It kept answering in the wrong shape, so it stopped.",
        "The model's answers did not follow the form the agent must use.",
        "Give the task again in other words; " + _TELL_IF_REPEATS[:1].lower() + _TELL_IF_REPEATS[1:],
    ),
    "loop.no_model": (
        "It could not work: no model was reachable.",
        "The agent needs a model, and none answered.",
        "Check the model server is running, then give the task again.",
    ),
    "loop.model_timeout": (
        "It stopped: the model took too long to answer.",
        "One step has a time limit, and the model was too slow, often because it was busy with other work.",
        "Give the task again when less is running, or give this agent a faster model.",
    ),
    "loop.model_failed": (
        "It stopped: the model did not give a usable reply.",
        "The model server could not be reached, refused the question or sent back an error.",
        "Check the model server is running, then give the task again.",
    ),
    "loop.declined_again": (
        "It did not do the work: it refused a task it had done before.",
        "Its result was sent back to be improved, and it said twice that the task is not its job.",
        "Read the notes on its last result, then give the task again or to another agent.",
    ),
    "loop.no_door": (
        "It could not work: it was started without its tools.",
        "A model agent works only through its own tools.",
        _TELL_CLAUDE,
    ),
    "task.interrupted": (
        "The dashboard stopped while it worked.",
        "A task cut off half way cannot finish.",
        "Give the task again if you still need it.",
    ),
    "task.not_connected": (
        "It did not start its scheduled task: nothing its job needs is connected in this project.",
        "Its job card says which services the job rests on; with none of them there is nothing to read.",
        "Connect one of them in Customize; it then starts by itself at its next scheduled time.",
    ),
    "ask.no_model": (
        "It could not start: no model is ready for this agent.",
        "The local model is not reachable, or this agent's role may not use one.",
        "Check Customize → Models, then start it again.",
    ),
    "ask.busy": (
        "It could not start: this agent already has several tasks waiting.",
        "An agent keeps at most a few tasks waiting, so none is forgotten.",
        "Wait for one of its tasks to end, then start it again.",
    ),
    "ask.unknown_role": (
        "It could not start: this agent's role is not in the role library any more.",
        "The role was renamed or removed after the agent was added.",
        "Add an agent of a role that exists on the Agents tab.",
    ),
    "chain.step_failed": (
        "A step of the chain did not finish its task.",
        "The chain hands work on only when a step finished; a failed or blocked one stops the run.",
        "Read why on the agent's task, fix it, then press Run now again.",
    ),
    "chain.step_declined": (
        "A step's agent declined its task: it said the task is outside its job card.",
        "An agent may say a task is not its job and who should do it; the chain stops there and is not "
        "tried again, because the same agent would decline the same task again.",
        "Read its answer on the agent's task, then change the chain's steps or its task, and press Run now.",
    ),
    "chain.paused": (
        "The chain is paused.",
        "A paused chain starts nothing new, and a run under way stops at its next hand-over.",
        "Resume the chain on the Agents tab when it should run again.",
    ),
    "chain.removed": (
        "The chain was removed.",
        "A removed chain never runs again.",
        "Make a new chain on the Agents tab if it is still needed.",
    ),
    "chain.busy": (
        "The chain is already running.",
        "One run of a chain at a time: a step of it is still waiting or working.",
        "Wait for the run under way to finish or stop, then press Run now again.",
    ),
    "chain.bad_schedule": (
        "The schedule was not saved: it needs a time of day and at least one weekday.",
        "A chain starts on its own at a whole minute (HH:MM) on the weekdays ticked.",
        "Pick a time and tick one or more days, then save it again.",
    ),
    # ADR-049 slice d: why the Board reviewer did not review a chain run's result (it still lands).
    "review.no_model": (
        "Not reviewed: no Claude key is saved for the Board reviewer.",
        "The Board reviewer uses Claude on your own key; without one it cannot read the result.",
        "Save a Claude key in Customize, then the next chain run is reviewed.",
    ),
    "review.no_budget": (
        "Not reviewed: this month's Claude budget for reviews is used up.",
        "Every Claude use has a monthly cap, so one use can never eat the month's credit.",
        "Decide on the result yourself; reviews start again next month.",
    ),
    "review.customer_data": (
        "Not reviewed: it holds customer data, and the reviewer is a cloud model.",
        "Customer data never goes to a cloud model.",
        "Read the result yourself before you accept it.",
    ),
    "review.secret": (
        "Not reviewed: the result holds something that looks like a key or password.",
        "Nothing that looks like a secret is ever sent to a model.",
        "Read the result yourself, and remove the secret from where the agent found it.",
    ),
    "review.unreachable": (
        "Not reviewed: Claude could not be reached.",
        "The call to Claude failed: the network, the key or Claude itself.",
        "Check the Claude key in Customize; the next chain run is reviewed again.",
    ),
    "review.bad_answer": (
        "Review failed: the reviewer's answer could not be read, twice.",
        "The reviewer must answer in a fixed shape; it did not, even when asked again.",
        "Decide on the result yourself; if it keeps happening, report it to Claude with the code.",
    ),
    "review.board_off": (
        "Not reviewed: Board approvals are switched off in this project.",
        "A scheduled agent's result is sent to the Board only where the owner switched it on.",
        "Accept the result or set it aside yourself, or switch Board approvals on in Customize, Settings.",
    ),
    "review.kind_off": (
        "Not reviewed: agents' scheduled results are taken off the Board's list in this project.",
        "The owner chose that a person decides them here, or has not yet let the Board decide them.",
        "Accept the result or set it aside yourself, or put this kind of work back under Board approvals.",
    ),
    "review.stopped": (
        "Not reviewed: STOP ALL is on, or this project is frozen.",
        "A stop switch stops the Board too.",
        "Decide on the result yourself, or lift the stop switch first.",
    ),
    "review.daily_cap": (
        "Not reviewed: the Board reached today's limit of decisions in this project.",
        "The Board decides at most so many results a day, so a mistake cannot spread far.",
        "Decide on the result yourself; the Board decides again tomorrow.",
    ),
    "review.cut_off": (
        "Not reviewed: the review was cut off before it was finished.",
        "The app stopped or something broke half way; a review is never paid for twice.",
        "Read the result, then accept it or set it aside yourself.",
    ),
    "review.fix_stopped": (
        "Not reviewed again: the changes the Board asked for could not be finished.",
        "The Board sent the result back, but the agent's new try failed, was declined, gave nothing or "
        "was cut off, or the chain was paused.",
        "Read the newest result and the points to fix, then accept it or set it aside yourself.",
    ),
    # ADR-051 slice 1: why the Board left a chain result to a person (or paused itself).
    "board.off": (
        "The Board did not decide: Board approvals were switched off in this project.",
        "The switch is read again just before every decision.",
        "Decide on the result yourself, or switch Board approvals on in Customize, Settings.",
    ),
    "board.kind_off": (
        "The Board did not decide: this kind of result is taken off its list in this project.",
        "The owner chose that a person decides these results here.",
        "Accept the result or set it aside yourself.",
    ),
    "board.stopped": (
        "The Board did not decide: STOP ALL is on, or this project is frozen.",
        "A stop switch stops the Board too.",
        "Decide on the result yourself, or lift the stop switch first.",
    ),
    "board.daily_cap": (
        "The Board did not decide: it reached today's limit of decisions in this project.",
        "The Board decides at most so many results a day, so a mistake cannot spread far.",
        "Decide on the result yourself; the Board decides again tomorrow.",
    ),
    "board.customer_data": (
        "The Board did not decide: the result may hold customer data.",
        "Anything with customer data is always a person's decision.",
        "Read the result yourself before you accept it.",
    ),
    "board.not_reviewed": (
        "The Board did not decide: the result was not reviewed.",
        "The Board accepts only what its reviewer read and called ready.",
        "Read the result yourself; the note says why it was not reviewed.",
    ),
    "board.not_ready": (
        "The Board did not decide: it is not ready, and not something its agent can simply fix.",
        "Only a result ready to use as it is may be accepted without a person, and only one that needs named "
        "changes goes back to its agent.",
        "Read the reviewer's points, then accept the result or set it aside.",
    ),
    "board.rounds_used": (
        "The Board did not decide: it sent this result back twice and it still needs changes.",
        "The Board sends a result back at most twice, so work never goes round in circles.",
        "Read every round and the points on each, then accept the result or set it aside.",
    ),
    "board.fix_refused": (
        "The Board did not decide: it needs changes, but its agent cannot do the step again now.",
        "The chain is paused, changed or running again, or the agent is off, at its cap or too busy.",
        "Read the points to fix, then accept the result or set it aside yourself.",
    ),
    "board.fixed": (
        "The Board finished the result itself.",
        "It still needed changes after 2 fixes by its agent, and the Board's own version passed every check.",
        "Nothing to do.",
    ),
    "board.always_person": (
        "It is about spending, code, a message to a client, or something severe.",
        "Those are always a person's decision, however good the result is.",
        "Read the result, then accept it or set it aside yourself.",
    ),
    "board.fix_checks": (
        "The Board's own version did not pass the checks an agent's answer gets.",
        "It added a number or a link, moved a source, or left out where a number came from.",
        "Compare it with the agent's last result, then accept it or set it aside yourself.",
    ),
    "board.fix_failed": (
        "The Board could not write its own version.",
        "Claude was not reached, the monthly budget is used up, or the answer could not be read.",
        "Read the agent's last result and the points to fix, then decide yourself.",
    ),
    "board.fix_too_long": (
        "The result is too long for the Board to write again.",
        "It is never cut short and rewritten, so nothing is lost without anyone noticing.",
        "Read the agent's last result and the points to fix, then decide yourself.",
    ),
    "board.fix_used": (
        "The Board did not decide: it already tried its own version of this result once.",
        "It writes its own version at most once, so work never goes round in circles.",
        "Read the result, then accept it or set it aside yourself.",
    ),
    "board.no_name_list": (
        "The Board did not decide: the customer-name check is not set up.",
        "The Board accepts only results checked for our customers' names.",
        "Set up Customer names in Customize, Settings, Privacy.",
    ),
    "board.leak_check": (
        "The Board did not decide: the result holds a secret, customer details or a customer's name.",
        "The leak and name checks must pass before the Board may accept anything.",
        "Read the result yourself and remove what should not be there.",
    ),
    "board.model_changed": (
        "The Board switched itself off: it would have decided with a different model.",
        "A change of the Board's model pauses its decisions until the owner looks.",
        "Switch Board approvals on again with your passkey once the new model is fine.",
    ),
    "board.not_allowed": (
        "The Board did not decide: the access rules do not let it.",
        "The Board may only accept results, send them back or finish a scheduled one, from the system.",
        "Decide on the result yourself, and report it to Claude with the code.",
    ),
    "board.decided": (
        "The Board did not decide: someone decided on the result first.",
        "A result is decided once.",
        "Nothing to do.",
    ),
    "task.error": (
        "Its run broke in a way nothing else names.",
        "An unexpected error stopped the run.",
        _TELL_IF_REPEATS,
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
