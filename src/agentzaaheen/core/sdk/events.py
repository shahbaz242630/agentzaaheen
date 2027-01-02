"""Every log event in plain English: what happened, why, and what to do next (ADR-034).

The Chairman's rule (22 Oct 2026): a log line must say **what happened and why**,
not only name an event, so he, Claude and the agents can all read it. So every
log call goes through :func:`say` with an event code from :data:`LOG_EVENTS`, and
each line carries:

- ``event``: the short code machines filter on (``uptime_round_failed``);
- ``what``: one sentence, what happened;
- ``why``: one sentence, the cause (or that it is not known);
- ``next``: what to check or do (always for warnings and errors).

Blanks such as ``{project}`` are filled **only with our own values**: codes,
counts, durations, names we chose. Templates may only name fields the log
store is allowed to receive (``telemetry.logs.LOG_FIELDS``), so a sentence can
never carry text an outsider wrote. When an event carries a reason code
(``explains``), its ``why`` and ``next`` come from the error catalogue
(:func:`~agentzaaheen.core.sdk.explain.explain`), so a failure reads the same in the
logs, on the dashboard and in alerts; ``{said}`` in a sentence is that
catalogue's own one-line summary ("Paddle refused our API key.").

A test reads every ``say(...)`` call in the code and fails if an event is not
listed here, a sentence is missing, or a template names an unsafe field.
"""

from __future__ import annotations

import string
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from agentzaaheen.core.sdk.explain import explain

type Level = Literal["info", "warning", "error"]

UNKNOWN = "unknown"
# In a sentence of an event that ``explains`` a code: the catalogue's summary of it.
SAID = "said"
_NO_CAUSE = "The cause is not known."


@dataclass(frozen=True)
class LogEvent:
    """One event's sentences. Empty ``why``/``next`` are taken from the code in ``explains``."""

    level: Level
    what: str
    why: str = ""
    next: str = ""
    # The field holding a reason code (``code``, ``reason``): its catalogue text fills ``why`` and ``next``.
    explains: str | None = None
    # The field naming the vendor for that text ("Paddle" instead of "the service").
    vendor: str | None = None


_SEE_DASHBOARD = "Nothing to do unless it keeps happening; the dashboard shows the latest state."

LOG_EVENTS: Mapping[str, LogEvent] = {
    # ---- the dashboard chat
    "chat_failed": LogEvent(
        "warning",
        what="A question asked in the dashboard chat could not be answered (http {status}).",
        explains="code",
    ),
    "registry_store_failed": LogEvent(
        "warning",
        what="A Customize page request could not be completed (the page answered 503).",
        explains="code",
    ),
    "chat_plugin_skills_unreadable": LogEvent(
        "warning",
        what="The chat answered without the skills approved from uploaded plugins.",
        explains="code",
    ),
    "custom_plugin_store_failed": LogEvent(
        "warning",
        what="A request on the Customize page's Plugins tab could not be completed (the page answered 503).",
        explains="code",
    ),
    "custom_mcp_store_failed": LogEvent(
        "warning",
        what="A request on the Customize page's MCP tab could not be completed (the page answered 503).",
        explains="code",
    ),
    "connections_store_failed": LogEvent(
        "warning",
        what="A request on the Customize page's Connectors tab could not be completed (it answered 503).",
        explains="code",
    ),
    "chat_tool_used": LogEvent(
        "info",
        what="The chat read {tool} to answer a question ({chars} characters).",
        why="The model asked for it, and the tool is switched on.",
    ),
    "chat_tool_refused": LogEvent(
        "warning",
        what="The chat's model asked for a tool or a choice that is not on, so it was refused ({reason}).",
        why="Only switched-on tools, with their listed choices, may run.",
        next=(
            "Nothing to do unless it keeps happening; then the model may be confused,"
            " or a question may be misusing tools."
        ),
    ),
    "chat_skill_routed": LogEvent(
        "info",
        what="The chat opened a skill with {tool} itself, before asking the model, and gave the model its "
        "text (the line's arg says which).",
        why="The question uses a phrase that skill lists as its triggers, and our small local model rarely "
        "opens a skill on its own. It counts as one of the answer's tool steps.",
    ),
    "chat_route_refused": LogEvent(
        "warning",
        what="The chat did not open the skill a question named ({tool}), so the model answered without it.",
        why="Opening it was refused by the same checks a model's request gets (the line before this one "
        "says which).",
        next="Nothing to do unless it keeps happening; then check that the skill is on and unchanged since "
        "start.",
    ),
    # ---- ADR-SEC-019 (ADR-048 step 2): the chat asks before it acts
    "chat_action_wanted": LogEvent(
        "info",
        what="The chat's model asked to do {tool}; nothing was done, and the person will be asked first. "
        "The answer ends here with our own words.",
        why="A tool that changes something never runs on the model's word: only the person's own click "
        "(Allow once or Always allow) lets it happen. One answer asks about at most 3 actions.",
    ),
    "chat_action_refused": LogEvent(
        "warning",
        what="The chat's model asked to do {tool}, but it was not even asked about ({reason}).",
        why="One answer may ask about at most 3 actions, only a signed-in person can be asked, and the "
        "request must be written down first.",
        next="Nothing to do unless it keeps happening; then the model may be confused, or a question may be "
        "misusing tools.",
    ),
    "chat_allow_asked": LogEvent(
        "info",
        what="The chat asked the person whether to do {kind} in {workspace}'s chat ({verdict}).",
        why="Every action asks first (Deny, Allow once, Always allow); a standing Always allow for exactly "
        "this person, kind and target runs it without asking. The audit log keeps the same entry.",
    ),
    "chat_allow_answered": LogEvent(
        "info",
        what="The answer to the chat's question about {kind} ({action}) ended as {verdict}.",
        why="Only the person who was asked may answer, once, within 10 minutes, with a passkey wherever the "
        "access table needs one. The audit log keeps the same entry.",
    ),
    "chat_allow_ran": LogEvent(
        "info",
        what="The chat's action {kind} ran after the person allowed it ({action}) and ended as {verdict}.",
        why="The person allowed exactly this action, or gave a standing Always allow for it.",
    ),
    "chat_allow_revoked": LogEvent(
        "info",
        what="Revoking a chat action's Always allow ({kind}) ended as {verdict}.",
        why="Revoking takes power away at once: the next time, the chat asks again. The audit log keeps "
        "the same entry.",
    ),
    "chat_tool_offer_failed": LogEvent(
        "warning",
        what="The chat could not work out what {tool} may offer for this question, so it was left out.",
        why="A tool whose choices depend on who asks (ADR-SEC-021) reads them fresh for every question; that "
        "read failed (often the database is not reachable). The other tools still work.",
        next="If it keeps happening, check that the laptop database is running.",
    ),
    "chat_setup_offered": LogEvent(
        "info",
        what="The chat offered {count} choices for {kind} to the person asking.",
        why="The setup helper (ADR-SEC-021) offers only what this person may do in this chat, made fresh for "
        "every question: the projects they see, the roles not yet added, the services Connect offers.",
    ),
    "chat_tool_failed": LogEvent(
        "warning",
        what="The chat tried to read {tool}, but the read failed.",
        explains="code",
    ),
    "agents_decided": LogEvent(
        "info",
        what="An agent change ({action}) by {actor} ended as {verdict}.",
        why="Someone gave a workspace an agent, or changed an agent's or a workspace's switch or cap.",
    ),
    "workspace_lifecycle_decided": LogEvent(
        "info",
        what="A project change ({action}) by {actor} ended as {verdict}.",
        why="Someone added a project, archived one, brought one back, or deleted one for good.",
    ),
    "agent_run_refused": LogEvent(
        "info",
        what="Agent {agent_id} was not allowed to run ({reason}).",
        why="Its switch, its workspace's switch or a spending cap said no; no cap means no spending.",
        next="Nothing to do unless it should be running: check its switch and caps on the workspace page.",
    ),
    # ---- the runner (ADR-036, F11): every agent run starts and ends here
    "agent_run_not_started": LogEvent(
        "info",
        what="Agent {agent_id} was not started ({reason}).",
        why="It is switched off, paused, or a stop switch is on, so it was not meant to run.",
        next="Nothing to do unless it should be running: check its switches on the workspace page.",
    ),
    "agent_run_denied": LogEvent(
        "warning",
        what="The {role} agent ({agent_id}) did not run: {reason}.",
        why="One of the runner's checks said no before it started (a cap used up, a missing role copy, "
        "or tools it may not have).",
        next="The morning briefing names it. Check the agent's caps and role on the workspace page.",
    ),
    "agent_run_started": LogEvent(
        "info",
        what="The {role} agent started run {run_id}, with {seconds} seconds to finish.",
        why="Every check before the run said yes, and the start was written down first.",
    ),
    "agent_run_ended": LogEvent(
        "info",
        what="The {role} agent's run {run_id} ended: {outcome} ({reason}), {findings} finding(s), "
        "cost {cost_minor} cent(s), {bookmarks} bookmark(s) moved.",
        why="The run's end, its findings, its cost and where it got to were saved together.",
    ),
    "agent_findings_leak_checked": LogEvent(
        "warning",
        what="Before saving the {role} agent's run {run_id}: {held_back} finding(s) held back for holding a "
        "secret, {retagged} moved up to customer data.",
        why="Nothing leaves a run unchecked (F11, before anything leaves): a secret is never kept, and "
        "customer details never reach a cloud model.",
        next="A held-back finding means the agent copied a key or password: tell Claude which agent.",
    ),
    "board_message_posted": LogEvent(
        "info",
        what="The {role} agent's run {run_id} left a message ({kind}) in the {channel} channel of its "
        "project's message board.",
        why="Agents leave each other and the Board notes: requests and discussion, never orders (ADR-038); "
        "the message passed the leak check before it was kept.",
    ),
    "board_message_held_back": LogEvent(
        "warning",
        what="The {role} agent's run {run_id}: {held_back} message(s) for the message board held back.",
        why="A message is kept only if it holds no secret, customer details or customer name, as a channel "
        "may later be read by a cloud model (ADR-038, checkpoint 4).",
        next="If it keeps happening, tell Claude which agent: its instructions may make it copy "
        "private data.",
    ),
    "board_message_by_chairman": LogEvent(
        "info",
        what="The Chairman left a message ({kind}) in the {channel} channel of a project's message board.",
        why="The Chairman talks with the agents on the board (ADR-038); his message passed the leak check, "
        "and an answer reopens its conversation for agents.",
    ),
    "board_message_by_chairman_held_back": LogEvent(
        "warning",
        what="The Chairman's message for the {channel} channel was not kept: it held a key, a password, "
        "customer details or a customer's name.",
        why="Nothing private is kept on the board, as a channel may be read by a cloud model (ADR-038).",
        next="The page said so: write it again without the private part.",
    ),
    "board_message_refused": LogEvent(
        "warning",
        what="The {role} agent's run {run_id}: a message for the message board was not kept ({reason}).",
        why="An agent posts only in channels its role may use, answers only messages it was shown, and "
        "never into a closed thread (10 messages or 24 hours) (ADR-038, F14 slice 2a).",
        next="Nothing to do: the agent's work was kept; only the note was not.",
    ),
    "board_unreadable": LogEvent(
        "warning",
        what="The {role} agent's run started without its project's message board: it could not be read.",
        why="The board is context for the run, not a must, so the run goes on without it.",
        explains="code",
    ),
    "leak_names_unreadable": LogEvent(
        "warning",
        what="The leak check could not read our customers' names, so names were not checked this run.",
        why="The name list could not be read; secrets and customer details were still checked.",
        next=f"Nothing to do unless it keeps happening. {_SEE_DASHBOARD}",
    ),
    "agent_run_crashed": LogEvent(
        "error",
        what="The {role} agent's code failed during its run ({kind}).",
        why="A bug in that agent's code; the runner ended the run as 'could not run'.",
        next="The morning briefing names it; look at the agent's code for this error.",
    ),
    "agent_run_end_not_saved": LogEvent(
        "error",
        what="The end of the {role} agent's run {run_id} could not be saved ({code}).",
        why="The database refused or could not be reached.",
        next="Nothing is lost: it is closed as interrupted after its deadline and named in the briefing.",
    ),
    "agent_answer_refused": LogEvent(
        "warning",
        what="The {role} agent's answer (try {attempt}) was refused by the checks ({code}) in run {run_id}.",
        why="Code checks every model answer against the role's shape; a wrong one goes back with the reason.",
        next="Nothing to do: it is asked again, at most twice; after that the run needs a look.",
    ),
    "agent_asked_unknown_tool": LogEvent(
        "warning",
        what="The {role} agent asked for a tool it does not have ({tool}; try {attempt}) in run {run_id}.",
        why="It may use only the tools of its job card that have something behind them. A name that is not "
        "one of our own tools is never logged, only its length.",
        next="Nothing to do for one. If a tool of ours is named often, look at the role's card.",
    ),
    "agent_needs_a_look": LogEvent(
        "warning",
        what="The {role} agent's run {run_id} needs a look: {attempt} answers in a row were refused "
        "({code}).",
        why="The model kept answering in the wrong shape; nothing was guessed or filled in.",
        next="The morning briefing names it. Try again later, or check the model is the one expected.",
    ),
    "agent_runs_interrupted": LogEvent(
        "warning",
        what="Agent runs that never finished were closed as interrupted: {count} ({run_ids}).",
        why="A run started but never wrote its end: the laptop slept, the server restarted, "
        "or it stopped halfway.",
        next="The morning briefing names them; if it keeps happening, check the machine was awake.",
    ),
    "agent_runs_not_closed": LogEvent(
        "warning",
        what="Runs that never finished could not be checked ({code}).",
        why="The database refused or could not be reached.",
        next="Nothing to do unless it keeps happening; they are checked again before the next run.",
    ),
    "board_inspection": LogEvent(
        "info",
        what="The Board's chat looked inside the {workspace} workspace with {tool}.",
        why="The Chairman asked the Board a question that needed that workspace's own data "
        "(Board inspection).",
    ),
    "board_inspection_refused": LogEvent(
        "warning",
        what="The Board's chat did not look inside the {workspace} workspace with {tool}.",
        why="The look could not be written to the audit log first, so it was not made.",
        next="Check the laptop database is running (uv run python -m tools.laptop_db status).",
    ),
    "chat_switches_unreadable": LogEvent(
        "warning",
        what="The chat answered without any tools or skills.",
        why="The switches that say which tools are on could not be read ({code}), so everything stays off.",
        next="Check the laptop database is running (uv run python -m tools.laptop_db status).",
    ),
    # ---- the dashboard's API (one line per request: the route template, never the filled-in path)
    "api_answered": LogEvent(
        "info",
        what="The dashboard asked for {method} {route} and got http {http_status} in {duration_ms} ms.",
        why="The dashboard page on this laptop asked for it.",
    ),
    "workspace_api_answered": LogEvent(
        "info",
        what="The dashboard asked for {method} {route} in the {workspace} workspace "
        "and got http {http_status} in {duration_ms} ms.",
        why="The dashboard page on this laptop asked for it; the address chose the workspace.",
    ),
    "workspace_api_failed": LogEvent(
        "error",
        what="The dashboard's request {method} {route} in the {workspace} workspace "
        "failed (http {http_status}) after {duration_ms} ms.",
        why="Something inside Agent Zaaheen broke while answering it.",
        next="Open this request's trace (the trace_id on this line) to see which step failed.",
    ),
    "api_failed": LogEvent(
        "error",
        what="The dashboard's request {method} {route} failed (http {http_status}) after {duration_ms} ms.",
        why="Something inside Agent Zaaheen broke while answering it.",
        next="Open this request's trace (the trace_id on this line) to see which step failed.",
    ),
    # ---- outbound calls
    "net_answered": LogEvent(
        "info",
        what="A call to {host} was answered after {attempt} attempt(s) in {duration_ms} ms.",
        why="A connector read data it is allowed to read.",
    ),
    "net_failed": LogEvent(
        "warning",
        what="A call to {host} failed after {attempt} attempt(s) and {duration_ms} ms (http {http_status}).",
        explains="code",
    ),
    "net_key_probe_answered": LogEvent(
        "info",
        what="The {kind} probe to {host} got http {http_status} in {duration_ms} ms.",
        why="A pasted connector key is tested before it is stored: one read and one write the key must be "
        "refused; nothing else is sent, and the key is in no address or log.",
    ),
    "probe_answered": LogEvent(
        "info",
        what="The uptime check of {host} got http {http_status} in {duration_ms} ms, "
        "on connect try {attempt}.",
        why="The uptime check asks each listed address whether it is up; the page itself is never read. "
        "When more than one connect try was needed, the time is only that of the try that answered.",
    ),
    "cert_answered": LogEvent(
        "info",
        what="The certificate of {host} was read ({reason}).",
        why="Monitoring checks when each site's certificate ends, every 6 hours.",
    ),
    "cert_failed": LogEvent(
        "warning",
        what="The certificate of {host} could not be read.",
        explains="code",
    ),
    "probe_failed": LogEvent(
        "warning",
        what="The uptime check of {host} got no usable answer.",
        explains="code",
    ),
    "model_answered": LogEvent(
        "info",
        what="The local model answered in {duration_ms} ms.",
        why="The dashboard chat or one of the agents asked it a question.",
    ),
    "push_secret_refused": LogEvent(
        "warning",
        what="A phone message was not sent: it holds a key, token or password.",
        why="A secret never leaves Agent Zaaheen (F11, before anything leaves); it is refused, not trimmed.",
        next="Tell Claude: a phone message is built from our own words and numbers, so a secret means a bug.",
    ),
    "push_failed": LogEvent(
        "warning",
        what="A phone alert could not be sent (http {http_status}).",
        explains="code",
    ),
    "net_download": LogEvent(
        "info",
        what="Downloaded {bytes} bytes from {download_host}.",
        why="A connector asked for a file it is allowed to fetch.",
    ),
    "net_retry": LogEvent(
        "warning",
        what="An outside call failed and will be tried again (attempt {attempt}) in {delay_s} seconds.",
        explains="reason",
    ),
    "model_call_failed": LogEvent(
        "warning",
        what="The local model did not answer (http {status}).",
        explains="code",
    ),
    "chat_documents_skipped": LogEvent(
        "info",
        what="A question in the {workspace} chat was sent without searching documents: {reason}.",
        why="Documents only lengthen the prompt (about 10 seconds per 1,000 characters on our CPU model) "
        "when the question asks to act or asks what the dashboard already shows; a question naming a "
        "document or asking how or why is always searched.",
    ),
    "chat_documents_chosen": LogEvent(
        "info",
        what="A question in the {workspace} chat was sent with {entries} document(s), {chars} characters.",
        why="Only passages that match the question by words or by close meaning are sent, best first, "
        "within the documents' size cap; none when nothing matches.",
    ),
    "chat_stopped": LogEvent(
        "info",
        what="The Chairman pressed Stop in the {workspace} chat: {count} question(s) dropped, nothing kept.",
        why="Stop (or New chat while an answer was coming) ends the question; the model stops working on it.",
    ),
    "chat_stream_closed": LogEvent(
        "info",
        what=(
            "A streamed chat answer in the {workspace} chat closed ({outcome}) after {count} piece(s) "
            "and {entries} reset(s)."
        ),
        why=(
            "The page reads the answer as it is written; done or error is its end, stopped is Stop, and "
            "left means the page went away first (the answer still finishes and is kept)."
        ),
    ),
    "chat_answer_failed": LogEvent(
        "error",
        what="A chat answer failed in a way that has no code ({reason}).",
        why="Something broke while the question was answered; the page was told it went wrong.",
        next="Tell Claude: the trace of this request shows where it failed.",
    ),
    "chat_answer_asked_again": LogEvent(
        "info",
        what="The model's reply held no usable answer, so it was asked once more for a plain answer.",
        why="Its reply was only a tool request we could not read, or it was cut off at the length limit.",
    ),
    "model_embedded": LogEvent(
        "info",
        what="The meaning model read {count} texts in {duration_ms} ms.",
        why="Meaning search (F12) needs the meaning of each document passage and of each question asked.",
    ),
    "model_embed_failed": LogEvent(
        "warning",
        what="The meaning model did not answer (http {status}).",
        explains="code",
    ),
    "claude_answered": LogEvent(
        "info",
        what="Claude ({model}) answered in {duration_ms} ms.",
        why="A role's call was cleared by the model gate and sent through the one door to Claude.",
    ),
    "claude_call_failed": LogEvent(
        "warning",
        what="Claude ({model}) did not answer (http {status}): {said}",
        explains="code",
        vendor="source",
    ),
    "telemetry_dropped": LogEvent(
        "warning",
        what="Some {kind} for the log store were dropped and not sent.",
        explains="reason",
    ),
    "log_file_full": LogEvent(
        "warning",
        what="Today's log file is full ({bytes} bytes), so the rest of today's lines are not kept in it.",
        why="Far more log lines than usual were written today.",
        next="Look at the lines just before this one for what kept repeating; a new file starts tomorrow.",
    ),
    "push_sent": LogEvent(
        "info",
        what="A phone alert was sent ({bytes} bytes, priority {priority}).",
        why="Something changed that the Chairman asked to hear about.",
    ),
    "heartbeat_sent": LogEvent(
        "info",
        what="Told Healthchecks the {source} job ran.",
        why="Healthchecks alerts the Chairman's phone if this ping stops arriving.",
    ),
    "heartbeat_failed": LogEvent(
        "warning",
        what="Could not tell Healthchecks the {source} job ran (http {http_status}).",
        explains="code",
    ),
    # ---- alerts
    "alert_sent": LogEvent(
        "info",
        what="The phone alert for {project} was sent (down: {down}).",
        why="Its addresses changed state.",
    ),
    "alert_not_sent": LogEvent(
        "warning",
        what="The phone alert for {project} could not be sent (down: {down}).",
        explains="code",
    ),
    # ---- safety switches
    "kill_switches_unreadable": LogEvent(
        "error",
        what="Every agent action was stopped.",
        why="The kill switches could not be read ({reason_code}); everything stops rather than guess.",
        next="Check the database is running; actions resume by themselves once the switches can be read.",
    ),
    "kill_switch_row_invalid": LogEvent(
        "error",
        what="Every agent action was stopped.",
        why="A stored kill switch makes no sense ({reason_code}); everything stops rather than guess.",
        next="Report it to Claude: the stored switch row needs to be checked and fixed.",
    ),
    # ---- the Customize page's switches and approvals (each also in the audit log)
    "registry_decided": LogEvent(
        "info",
        what="A Customize page change ({action}) by {actor} ended as {verdict}.",
        why="Someone used the Customize page; the same decision is kept in the audit log.",
    ),
    "custom_mcp_decided": LogEvent(
        "info",
        what="A custom MCP server step ({action}) on {server} by {actor} ended as {verdict} "
        "(test result: {outcome}).",
        why="Someone used the MCP tab; nothing there can be used by an agent until approved (ADR-041). "
        "The same decision is kept in the audit log.",
    ),
    "custom_plugin_decided": LogEvent(
        "info",
        what="A custom plugin step ({action}) on {plugin} by {actor} ended as {verdict}.",
        why="Someone used the Plugins tab; an uploaded plugin is kept for review only and nothing in it runs "
        "or can be used (ADR-041). The same decision is kept in the audit log.",
    ),
    "custom_mcp_changed": LogEvent(
        "warning",
        what="The custom MCP server {server} now lists different tools from the ones approved, so it was "
        "switched off.",
        why="Its tool list or descriptions changed since the Chairman approved it (ADR-041 drift check); "
        "a changed tool could do something he never agreed to.",
        next="Open Customize, MCP tab, look at its tools again, and approve it again only if they are fine.",
    ),
    "custom_mcp_drift_checked": LogEvent(
        "info",
        what="Checked every approved custom MCP server's tools: {entries} changed and were switched off.",
        why="Approved servers are re-checked at start and every hour (ADR-041).",
    ),
    "custom_mcp_drift_failed": LogEvent(
        "warning",
        what="The hourly check of approved custom MCP servers did not finish ({kind}).",
        why="The database or the vault could not be reached; it is tried again next hour.",
        next="If this repeats, check the laptop database is running.",
    ),
    "custom_mcp_key_not_deleted": LogEvent(
        "warning",
        what="The removed custom MCP server {server}'s key could not be deleted from the vault: {said}",
        explains="code",
        next="Nothing to do now: the key can never be used again (it belongs to the removed server). "
        "It is safe to delete by hand later.",
    ),
    "mcp_tools_listed": LogEvent(
        "info",
        what="A custom MCP server listed {tools} tools ({skipped} left out for unusable names) "
        "in {duration_ms} ms.",
        why="The Chairman pressed Test (or the hourly check ran): we asked only for its tool list and sent "
        "nothing of ours but that server's own key, if one is saved, "
        "and called no tool.",
    ),
    "web_searched": LogEvent(
        "info",
        what="An agent searched the web through {source}: {count} results in {duration_ms} ms.",
        why="Its role's job card names web.search (ADR-SEC-014); the words went over https to that one "
        "search service only (Exa or Tavily straight from this machine with our key, or our own SearXNG "
        "from our server through the tunnel), and the words searched are never logged.",
    ),
    "web_search_service_off": LogEvent(
        "info",
        what="Web search passed over {source}: it is not set up ({reason}).",
        why="Exa and Tavily are used only when the dashboard is given their key (--exa-key-env, "
        "--tavily-key-env), and our own SearXNG only on a model host trusted as private that does "
        "search (ADR-046).",
    ),
    "web_search_allowance_used": LogEvent(
        "info",
        what="Web search passed over {source}: {count} of its {allowance} searches this month are used.",
        why="Each outside search service is stopped for the rest of the calendar month (UTC) before its "
        "free allowance runs out, so a search never costs money.",
    ),
    "web_search_moved_on": LogEvent(
        "info",
        what="Web search tried the next service because {source} did not give results ({code}).",
        why="Services are tried in order (Exa, then Tavily, then our own SearXNG); one that is down, slow, "
        "rate-limited or refuses is passed over for this search.",
    ),
    "web_search_none_answered": LogEvent(
        "warning",
        what="No web search service gave results, so the agent was told its search failed.",
        why="Every service was not set up, used up for the month, or failed; the lines just before this "
        "one say which.",
        next="Nothing to do unless it keeps happening; then check the lines before it for the reason.",
    ),
    "web_search_usage_unreadable": LogEvent(
        "warning",
        what="The web search usage count could not be {action}, so Exa and Tavily are not used until it can.",
        why="The usage file is not the JSON we wrote, or its folder cannot be written; without a count we "
        "trust, a free allowance could be overrun.",
        next="Check the file named by --search-usage (by default search/usage.json in the Agent Zaaheen "
        "folder under LocalAppData); delete it only if this month's searches are well under the allowance.",
    ),
    "connector_tool_read": LogEvent(
        "info",
        what="An agent read {project}'s live numbers with {tool} (data {status}).",
        why="Its role's job card names {tool} (F15); it gets the same card the owner sees, already read "
        "by the dashboard every hour, so no key or network is touched.",
    ),
    "connector_tool_not_connected": LogEvent(
        "info",
        what="An agent asked {tool} for {project}, but that connector is not live for this project.",
        why="Only real numbers are handed to agents; it was told the connector is not connected, never "
        "given the sample numbers.",
    ),
    "watch_tool_read": LogEvent(
        "info",
        what="An agent read {project}'s newest health reads with {tool}.",
        why="Its role's job card names {tool}; it answers from what the watches already hold for this "
        "project only, with the time of the read, and calls an old read stale.",
    ),
    "watch_tool_not_checked": LogEvent(
        "warning",
        what="An agent asked {tool} for {project}, but which services it connected could not be read. The "
        "agent was told so, never that nothing is set up.",
        explains="code",
    ),
    "watch_tool_not_set_up": LogEvent(
        "info",
        what="An agent asked {tool} for {project}, but nothing is set up there for it to read.",
        why="It was told that nothing is watched, which is never the same as fine.",
    ),
    "connector_tool_not_checked": LogEvent(
        "warning",
        what="What is connected in {project} could not be read, so its agents are told that is not known, "
        "never that nothing is connected.",
        explains="code",
    ),
    "connector_tool_history": LogEvent(
        "info",
        what="An agent read {project}'s day-by-day numbers with {tool}: {count} daily summaries.",
        why="Its role's job card names {tool}; the numbers are the totals the daily summary kept each day, "
        "never a customer.",
    ),
    "revenue_tool_read": LogEvent(
        "info",
        what="An agent asked {tool} for {project} and was answered from {source} (its data: {status}).",
        why="Its role's job card names {tool}, which answers from each payment service this project "
        "connected; the numbers are the ones already read by the dashboard, so no key or network is touched.",
    ),
    "revenue_tool_not_checked": LogEvent(
        "warning",
        what="An agent asked {tool} for {project}, but which payment services it connected could not be "
        "read. The agent was told so, never that nothing is connected.",
        explains="code",
    ),
    "github_tool_read": LogEvent(
        "info",
        what="An agent read a {kind} of {project}'s repository with {tool}.",
        why="Its role's job card names {tool}; it was read with that project's own read-only GitHub key and "
        "handed over as untrusted text, cut at fixed limits.",
    ),
    "github_tool_not_found": LogEvent(
        "info",
        what="An agent asked {tool} for a {kind} that {project}'s repository does not have (or the key "
        "cannot read).",
        why="GitHub answered 404; the agent was told so in plain words, never given a guess.",
    ),
    "github_tool_list_unread": LogEvent(
        "warning",
        what="An agent asked {tool} for {project}'s open pull requests; the list could not be read ({code}).",
        why="GitHub refused or did not answer; the agent got the counts and was told the list is missing.",
        next="If it happens again, check the project's GitHub connection on the Customize page.",
    ),
    "findings_tool_read": LogEvent(
        "info",
        what="An agent in {project} read {count} of its team's findings with {tool}.",
        why="Its role's job card names findings.read; it reads only its own project's findings, fenced as "
        "untrusted, and after that its run can no longer use the web tools.",
    ),
    "web_search_failed": LogEvent(
        "warning",
        what="An agent's web search through {source} did not get results (http {status}).",
        explains="code",
        vendor="source",
    ),
    "web_read_done": LogEvent(
        "info",
        what="An agent read a web page on {host}: {chars} characters of text in {duration_ms} ms.",
        why="Its role's job card names web.read (ADR-SEC-013); the page's text went to the agent as "
        "untrusted information, never instructions.",
    ),
    "web_read_failed": LogEvent(
        "warning",
        what="An agent's web page read on {host} did not happen after {duration_ms} ms.",
        explains="code",
    ),
    "mcp_test_failed": LogEvent(
        "warning",
        what="A custom MCP server's test did not list its tools (http {status}) after {duration_ms} ms.",
        explains="code",
    ),
    "tool_call_answered": LogEvent(
        "info",
        what="An agent's call to {tool} was allowed by the gate and answered ({chars} characters).",
        why="Every agent tool call goes through the gate (ADR-036 checkpoint 2); the words are never logged.",
    ),
    "tool_call_refused": LogEvent(
        "info",
        what="An agent's call to {tool} was refused ({reason}).",
        why="The gate (or the door before it) found a rule the call breaks; the same is in the audit log.",
    ),
    "tool_call_wrong_request": LogEvent(
        "info",
        what="An agent's call to {tool} in run {run_id} was not made, its request was wrong ({code}). "
        "Arguments sent: {count}. Characters sent: {chars}. Most allowed: {limit}.",
        explains="code",
    ),
    "tool_calls_keep_going_wrong": LogEvent(
        "warning",
        what="An agent's run {run_id} has now made {count} wrong tool calls, the last to {tool}.",
        why="The arguments of {count} calls in this run broke a rule of their tool, so they were not made.",
        next="Read this run's tool_call_wrong_request lines for the rules it broke and report them to "
        "Claude: the tool's description or the agent's instructions may mislead it.",
    ),
    "agent_tools_cannot_run": LogEvent(
        "warning",
        what="The {role} agent's run {run_id} was not offered {tools}: nothing here can answer them.",
        why="Its job card names them, but this installation has no way to run them for this project now, so "
        "the model is never shown a tool that can only be refused. The finding says they were not checked.",
        next="If the project should have them, connect the service behind them on the Customize page; if it "
        "is connected, read the log just before this line for a source that failed.",
    ),
    "agent_note_changed": LogEvent(
        "info",
        what="The {role} agent's run {run_id} wrote a message-board note that was not posted as written: "
        "{reason}.",
        why="The note is a side matter: a fault in it never costs the run its answer, and it is never posted "
        "to other readers than it may reach.",
    ),
    "tool_call_proposed": LogEvent(
        "info",
        what="An agent asked to use {tool}, which drafts or acts, so it became a proposal ({outcome}).",
        why="Agents never draft or act on their own: the Chairman approves every proposal (ADR-SEC-006). "
        "A held proposal carries something that must not leave and can never be approved.",
    ),
    "mcp_call_answered": LogEvent(
        "info",
        what="A custom MCP server answered a tool call ({outcome}): {chars} characters back for {entries} "
        "characters sent, in {duration_ms} ms.",
        why="An approved read tool was called (ADR-SEC-011); the words sent and received are never logged.",
    ),
    "mcp_call_failed": LogEvent(
        "warning",
        what="A custom MCP server did not answer a tool call (http {status}) after {duration_ms} ms.",
        explains="code",
    ),
    "custom_mcp_call_decided": LogEvent(
        "info",
        what="A call to the custom MCP server {server} ({tool}) ended as {verdict}.",
        why="Every call to a server we did not write is checked first and written down (ADR-SEC-011); "
        "a refusal names the rule, never the words.",
    ),
    "custom_mcp_paused": LogEvent(
        "warning",
        what="A custom MCP server failed 5 times in a row, so it is paused for an hour.",
        why="A server that keeps failing is given a rest instead of more calls (ADR-SEC-011).",
        next="Nothing to do if it comes back; if it keeps failing, test it on the MCP tab.",
    ),
    "custom_mcp_call_not_kept": LogEvent(
        "warning",
        what="A call to a custom MCP server could not be written down ({code}).",
        why="The database did not take the call's record, so the limits may count one call too few.",
        next="Check that the database is running; the next calls are refused if it cannot be read.",
    ),
    "agent_tools_decided": LogEvent(
        "info",
        what="Giving or taking a custom tool ({action}, {tool}) ended as {verdict}.",
        why="The Chairman gives an agent a custom MCP tool with Windows Hello, tool by tool (ADR-SEC-011); "
        "the audit log keeps the same decision.",
    ),
    "agent_asked": LogEvent(
        "info",
        what="The {role} agent of {workspace} was given a task ({chars} characters); it waits in its queue.",
        why="The Chairman gave it on the dashboard; the agent works its tasks one at a time in the "
        "background, each as one run through the runner, the door and the gate.",
    ),
    "agent_tasks_resumed": LogEvent(
        "info",
        what="At start, {count} task(s) of {workspace} that were running were marked interrupted, and "
        "{waiting} agent(s) with queued tasks went back to work.",
        why="The dashboard stopped while those tasks ran, so they cannot finish; queued tasks were never "
        "started and are worked now.",
        next="Give an interrupted task again from the agent's page if it is still needed.",
    ),
    "agent_task_alert_not_sent": LogEvent(
        "warning",
        what="The phone was not told that an agent's task ended.",
        why="The phone alert could not be sent; the bell on the dashboard still shows it.",
        explains="code",
    ),
    "agent_ask_ended": LogEvent(
        "info",
        what="The {role} agent of {workspace} finished its task: {outcome} ({findings} finding(s)).",
        why="One run of a model agent with only the tools it was given (F20 slice 3b-2b).",
    ),
    "agent_product_name_unread": LogEvent(
        "warning",
        what="The product name could not be read from the settings, so the agent of {workspace} is told it "
        "works for 'this team' instead.",
        why="The database did not answer when the task started; the task goes on.",
        explains="code",
    ),
    "agent_ask_failed": LogEvent(
        "warning",
        what="The {role} agent of {workspace} could not start its task.",
        why="The database could not be reached for the run's own checks.",
        explains="code",
    ),
    # ADR-049 slice a: every task leaves notes on its project's board (started / finished / blocked)
    "agent_work_noted": LogEvent(
        "info",
        what='The {role} agent of {workspace} posted its task\'s "{stage}" note to the {channel} channel '
        "of its project's message board (task {run_id}).",
        why="Every task given to an agent leaves a note when it starts, finishes or is blocked (ADR-049); "
        "the note passed the leak check before it was kept. It is information only, never an order.",
    ),
    "agent_work_note_held_back": LogEvent(
        "warning",
        what='The {role} agent of {workspace}: its task\'s "{stage}" note was not kept on the message '
        "board (task {run_id}).",
        why="The leak check found a key, a password, customer details or a customer's name in it (the log "
        "never says which words).",
        next="Nothing to do: the task itself carries on and is kept; only the note was not.",
    ),
    "agent_work_note_refused": LogEvent(
        "warning",
        what='The {role} agent of {workspace}: its task\'s "{stage}" note was not kept on the message '
        "board (task {run_id}).",
        why="The conversation it answers is closed to agents (10 messages or 24 hours, ADR-038 slice 2a).",
        next="Nothing to do: the task itself carries on and is kept; only the note was not.",
    ),
    "agent_work_note_not_saved": LogEvent(
        "warning",
        what='The {role} agent of {workspace}: its task\'s "{stage}" note could not be saved on the '
        "message board (task {run_id}).",
        next="Nothing to do for the task: it carries on and is kept; only the note was not.",
        explains="code",
    ),
    # ADR-049 slice b: agent chains (counts, codes and ids only: never a chain's name, task or model text)
    "chain_decided": LogEvent(
        "info",
        what="A change to an agent chain of {workspace} ({action}) ended as {verdict}.",
        why="Making, changing, resuming or removing a chain needs an admin's passkey; pausing it is the "
        "brake (ADR-049). The audit log keeps the same decision.",
    ),
    "chain_run_started": LogEvent(
        "info",
        what="A run of an agent chain of {workspace} started: the first of its {count} steps waits in "
        "its agent's queue.",
        why="Someone pressed Run now. Each step is one task of one agent, through the same switches, caps, "
        "door and gate as any task.",
    ),
    "chain_run_refused": LogEvent(
        "info",
        what="A run of an agent chain of {workspace} did not start.",
        explains="code",
    ),
    "chain_step_queued": LogEvent(
        "info",
        what="An agent chain of {workspace} handed its work on to step {stage} of {count} (chain run "
        "{run_id}).",
        why="The step before finished, the chain is on, and the next agent may take a task now; code, not "
        "a model, moved it (ADR-049).",
    ),
    "chain_step_retried": LogEvent(
        "info",
        what="An agent chain of {workspace} tries step {stage} of {count} once more (chain run {run_id}).",
        why="The step's answers kept failing the checks; code, not a model, gives it one more try before the "
        "chain stops (ADR-049).",
        explains="code",
    ),
    "chain_stopped": LogEvent(
        "info",
        what="An agent chain of {workspace} stopped at step {stage} (chain run {run_id}).",
        explains="code",
    ),
    "chain_finished": LogEvent(
        "info",
        what="An agent chain of {workspace} finished all {count} steps (chain run {run_id}).",
        why="Its last step's task finished; anything it would send or publish waits on the Proposals tab.",
    ),
    "chain_hand_over_failed": LogEvent(
        "warning",
        what="An agent chain of {workspace} could not hand its work on after step {stage}.",
        next="Check that the database is running, then press Run now again if the work is still needed.",
        explains="code",
    ),
    # ADR-049 slice d: the Board reviewer's note on a finished chain run (codes and counts only, never the
    # task, the answers or the reviewer's words)
    "board_review_capped": LogEvent(
        "info",
        what="The Board reviewer said ready for a result of {count} answer(s) that rests on nothing code can "
        "see; code made it {verdict}.",
        why="A result with outside facts and no link, web research that cites nothing, or a last step that "
        "used no tool is never ready.",
        next="An owner or admin reads the point that says why and accepts the result or sets it aside.",
    ),
    "chain_reviewed": LogEvent(
        "info",
        what="The Board reviewer read the result of an agent chain run of {workspace} (chain run {run_id}) "
        "and said {verdict}, with {count} points.",
        why="The chain's last step finished; the reviewer reads each result once and never sends anything.",
        next="An owner or admin accepts the result or sets it aside on the Proposals tab, unless the Board "
        "accepts a ready one itself, or sends one back for fixes, where the owner switched it on.",
    ),
    "chain_review_skipped": LogEvent(
        "info",
        what="The result of an agent chain run of {workspace} was not reviewed (chain run {run_id}).",
        explains="code",
    ),
    "chain_review_failed": LogEvent(
        "warning",
        what="The Board reviewer's note on an agent chain run of {workspace} was not kept (chain run "
        "{run_id}).",
        why="The database did not answer; the run's result itself is kept on its task.",
        next="Check that the database is running; the next chain run is reviewed again.",
        explains="code",
    ),
    "chain_review_crashed": LogEvent(
        "error",
        what="The Board reviewer's note on an agent chain run of {workspace} stopped with an unexpected "
        "{kind} error (chain run {run_id}).",
        why="Something in our own code went wrong; the run's result itself is kept on its task and the "
        "chain still finished.",
        next="Read the lines just before this one; the next chain run is reviewed again.",
    ),
    "board_review_refused": LogEvent(
        "info",
        what="A review for {model} was not sent: the model gate refused it.",
        why="Every cloud call is checked first for secrets, customer data and the monthly spend cap; "
        "nothing is trimmed and nothing goes to another model instead.",
        explains="code",
    ),
    "board_review_bad_shape": LogEvent(
        "warning",
        what="The Board reviewer's answer on try {attempt} was not a review: {reason} ({chars} characters).",
        why="Only the exact JSON shape counts, so nothing is guessed from an answer; one that is only too "
        "long is shortened instead.",
        next="It is asked once more, then a person decides. If it repeats with 'cut_off', the reviewer's "
        "output cap is too small; with 'contradicts', its verdict did not follow from its own points.",
    ),
    "board_points_cut": LogEvent(
        "warning",
        what="The Board reviewer wrote {count} point(s) longer than {limit} characters; each lost its end.",
        why="The reviewer is asked for short points, and a much longer one does not fit in the database.",
        next="Read the point under Results on the Proposals tab: if the end of an instruction is missing, "
        "the agent did not get it. If this repeats, raise the kept length.",
    ),
    "board_later_round_judged": LogEvent(
        "info",
        what="The Board looked at a changed result (round {attempt}): of its earlier points "
        "{points_settled} are settled and {points_open} still open; {points_serious} new serious point(s), "
        "{points_minor} small remark(s).",
        why="In a later round the Board checks its own earlier points first. A new point counts only when it "
        "is serious; a small remark never sends a result back.",
        next="Nothing to do; the next lines say what the Board decided.",
    ),
    "board_review_without_brief": LogEvent(
        "info",
        what="A part about the project (its team's findings, facts, brief, plans or name) was "
        "left out of a review: the model gate would not let it go.",
        explains="code",
        next="If its brief holds a customer's name or a secret, take it out in the project's setup.",
    ),
    "board_review_without_team": LogEvent(
        "warning",
        what="The team's findings that a result of {workspace} passes on could not be read, so the Board "
        "reviewed it without them.",
        explains="code",
        next="If it repeats, read the lines about the database just before this one.",
    ),
    "board_review_crashed": LogEvent(
        "warning",
        what="The Board reviewer's call stopped with an unexpected {kind} error.",
        why="A timeout or dropped connection the model client did not name, or an answer that could not "
        "be read; the result still lands, marked not reviewed (review.unreachable).",
        next="If it repeats, read the lines just before this one; the next chain run is reviewed again.",
    ),
    "board_review_unreachable": LogEvent(
        "warning",
        what="The Board reviewer could not reach {model}.",
        explains="code",
    ),
    # ADR-051 slice 1: the Board accepts routine chain results itself (codes and counts only)
    "board_accepted": LogEvent(
        "info",
        what="The Board accepted a result of {workspace} itself (run {run_id}).",
        why="The owner switched Board approvals on; the reviewer said ready with no points, and every code "
        "check passed (no customer data, no secrets or customer names, within the day's limit).",
        next="Nothing to do; the result is marked Accepted by the Board on the Proposals tab.",
    ),
    "board_sent_back": LogEvent(
        "info",
        what="Sent back by the Board, round {attempt} of 2: a result of {workspace} needs {count} "
        "changes (run {run_id}).",
        why="The owner switched Board approvals on, the reviewer said it needs changes, and every code check "
        "passed; code queued its agent's task once more with the reviewer's points (ADR-051).",
        next="Nothing to do; the new result is reviewed again, and after 2 rounds a person decides "
        "(or, for a scheduled result, the Board finishes it itself).",
    ),
    "board_skipped": LogEvent(
        "info",
        what="The Board left a result of {workspace} to a person (run {run_id}).",
        explains="code",
        next="An owner or admin accepts the result or sets it aside on the Proposals tab.",
    ),
    "board_paused": LogEvent(
        "warning",
        what="The Board switched itself off in {workspace}: it would have decided with another model.",
        why="A change of the Board's model pauses its decisions until the owner looks (ADR-051).",
        next="The owner switches Board approvals on again with a passkey once the new model is fine.",
        explains="code",
    ),
    "board_failed": LogEvent(
        "warning",
        what="The Board's decision on a result of {workspace} was not kept (run {run_id}).",
        why="The database did not answer; the result waits for a person, as without the Board.",
        next="Check that the database is running; an owner or admin decides on the result meanwhile.",
        explains="code",
    ),
    # 0079: a single agent's scheduled result (codes and counts only, never anyone's words)
    "agent_result_reviewed": LogEvent(
        "info",
        what="The Board reviewer read the result of a scheduled agent of {workspace} (run {run_id}) and said "
        "{verdict}, with {count} points.",
        why="The agent finished the task its schedule gave it; each round of a result is read once.",
        next="The Board accepts it, sends it back or finishes it itself where its checks allow; otherwise it "
        "waits on the Proposals tab.",
    ),
    "agent_result_not_reviewed": LogEvent(
        "info",
        what="The result of a scheduled agent of {workspace} waits for a person (run {run_id}).",
        explains="code",
        next="An owner or admin accepts the result or sets it aside on the Proposals tab.",
    ),
    "agent_result_failed": LogEvent(
        "warning",
        what="The result of a scheduled agent of {workspace} could not be passed on (run {run_id}).",
        why="The database did not answer; the result itself is kept on its task.",
        next="Check that the database is running; at the next start the result is given to a person.",
        explains="code",
    ),
    "agent_result_review_crashed": LogEvent(
        "error",
        what="The review of a scheduled agent's result of {workspace} stopped with an unexpected {kind} "
        "error (run {run_id}).",
        why="It is never asked again by itself, so nothing is paid for twice.",
        next="Read the lines just before this one; the result waits for a person on the Proposals tab.",
    ),
    "board_fix_written": LogEvent(
        "info",
        what="The Board wrote its own version of a result of {workspace} (run {run_id}); the checks said "
        "{reason}.",
        explains="code",
    ),
    "board_fix_new_figures": LogEvent(
        "info",
        what="The Board's own version of a result holds figures it was not shown: {new_numbers} number(s), "
        "{new_dates} date(s), {new_times} time(s), {new_identifiers} identifier(s) such as a commit id.",
        why="Every figure must stand in the agent's result, the task or the facts code collected. One that "
        "was worked out from others counts as new.",
        next="Compare the version with the agent's last result on the Proposals tab.",
    ),
    "board_fix_crashed": LogEvent(
        "warning",
        what="The Board's call for its own version of a result stopped with an unexpected {kind} error.",
        why="A timeout or dropped connection the model client did not name; it is never asked again.",
        next="The result waits for a person on the Proposals tab.",
    ),
    "board_fixed": LogEvent(
        "info",
        what="The Board finished a result of {workspace} itself (run {run_id}).",
        why="It still needed changes after 2 fixes by its agent; the Board's own version passed every check.",
        next="Nothing to do; the result is marked Finished by the Board on the Proposals tab.",
    ),
    "board_switched": LogEvent(
        "info",
        what="A change of the Board approvals of a project ended as {verdict} (switch {setting}, up "
        "to {count} a day).",
        why="Switching on, raising the daily cap or putting a kind of work back is the owner's, with a "
        "passkey; switching off, lowering the cap or taking a kind off is an admin's or the owner's. The "
        "audit log keeps the same decision.",
    ),
    "chain_result_decided": LogEvent(
        "info",
        what="A decision on an agent chain run's result of {workspace} ended as {verdict}.",
        why="An owner or admin accepts a chain's result or sets it aside; nothing is sent either way, and "
        "the audit log keeps the same decision.",
    ),
    # ADR-049 slice c: chains started on their own schedule (codes and counts only, never a chain's words)
    "chain_schedule_started": LogEvent(
        "info",
        what="An agent chain of {workspace} started on its schedule: the first of its {count} steps waits in "
        "its agent's queue.",
        why="Its time today has come in the owner's time zone, and it had not started on its schedule today.",
    ),
    "chain_schedule_skipped": LogEvent(
        "info",
        what="An agent chain of {workspace} did not start on its schedule today.",
        explains="code",
        next="It is not tried again today; it starts on its next scheduled day. The board says why.",
    ),
    "chain_schedules_unread": LogEvent(
        "warning",
        what="Could not check the scheduled agent chains of {workspace}: {said}",
        explains="code",
        next="It checks again in a minute; a chain whose time has come still starts once today.",
    ),
    "chain_schedule_job_failed": LogEvent(
        "warning",
        what="The agent chain schedule job could not finish this check.",
        why="It stopped with an unexpected {kind} error.",
        next=f"It checks again in a minute. {_SEE_DASHBOARD}",
    ),
    # A single agent started on its own schedule (0077; codes only, never the task's words)
    "agent_schedule_decided": LogEvent(
        "info",
        what="A change to when an agent of {workspace} starts by itself ended as {verdict}.",
        why="Setting an agent's schedule, or switching it on or off, needs an admin's passkey, as a chain's "
        "does. The audit log keeps the same decision.",
    ),
    "agent_schedule_started": LogEvent(
        "info",
        what="The {role} agent of {workspace} was given its scheduled task.",
        why="Its time today has come in the owner's time zone, and it had not started on its schedule today.",
    ),
    "agent_waits_its_turn": LogEvent(
        "info",
        what="An agent of {workspace} has work that started by itself and waits for its turn.",
        why="All projects share one local model, so such work runs one after another across projects. "
        "A person's own question does not wait for it.",
    ),
    "agent_schedule_skipped": LogEvent(
        "info",
        what="The {role} agent of {workspace} did not start its scheduled task today.",
        explains="code",
        next="It is not tried again today; it starts on its next scheduled day. The board says why.",
    ),
    "agent_not_connected": LogEvent(
        "info",
        what="The {role} agent of {workspace} did not start its scheduled task: nothing its job needs is "
        "connected in this project.",
        explains="code",
        next="The board says once what to connect; it then starts by itself at its next scheduled time.",
    ),
    "agent_still_not_connected": LogEvent(
        "info",
        what="The {role} agent of {workspace} still waits: nothing its job needs is connected yet, so "
        "nothing was started today.",
        explains="code",
        next="The board said it the first time and is not told again until something changes.",
    ),
    "agent_sources_unread": LogEvent(
        "warning",
        what="What an agent of {workspace} can read in its project could not be worked out, so its task goes "
        "on without being told.",
        explains="code",
    ),
    "agent_schedule_failed": LogEvent(
        "warning",
        what="A scheduled task of an agent of {workspace} may not have started today.",
        explains="code",
        next="Check that the database is running. It is not tried again today: give the agent the task by "
        "hand if it is still needed.",
    ),
    "agent_schedules_unread": LogEvent(
        "warning",
        what="Could not check the agents' schedules of {workspace}: {said}",
        explains="code",
        next="It checks again in a minute; an agent whose time has come still starts once today.",
    ),
    "agent_schedule_job_failed": LogEvent(
        "warning",
        what="The agent schedule job could not finish this check.",
        why="It stopped with an unexpected {kind} error.",
        next=f"It checks again in a minute. {_SEE_DASHBOARD}",
    ),
    # A project set up with one approval (0078; codes and counts only, never the brief's words)
    "project_setup_decided": LogEvent(
        "info",
        what="Setting up {workspace} with {count} agents ended as {verdict}.",
        why="One Windows Hello approval sets the project's brief, documents, agents, schedules, cap and the "
        "Board. The audit log keeps the same decision, and each part's own.",
    ),
    "project_setup_unread": LogEvent(
        "warning",
        what="Could not read the approved setup of {workspace}: {said}",
        explains="code",
        next="Check that the database is running; it is read again next time.",
    ),
    "proposal_decided": LogEvent(
        "info",
        what="A decision on a proposal ({action}) ended as {verdict}.",
        why="Nothing an agent proposes goes out until the Chairman approves it with Windows Hello "
        "(ADR-SEC-011); the audit log keeps the same decision.",
    ),
    "proposal_sent": LogEvent(
        "info",
        what="An approved proposal ({tool}) was sent once, exactly as approved.",
        why="The Chairman approved it with Windows Hello; it is never sent again.",
    ),
    "proposal_send_failed": LogEvent(
        "warning",
        what="An approved proposal ({tool}) was not sent: {outcome}.",
        why="Every outbound rule runs again at the moment of sending, and a send is never retried by itself.",
        next="Look at the reason; if it should still go, make a new proposal and approve it.",
    ),
    "agent_tools_left_out": LogEvent(
        "info",
        what="Agent {agent_id} could not use every custom tool given to it in this run.",
        why="A tool counts only while its server is approved as when it was given, at or under the "
        "agent's permission, and an agent has at most 6 tools in all.",
        next='On the Agents tab, give again any tool marked "No longer counts", or take one away.',
    ),
    "agent_tools_unreadable": LogEvent(
        "warning",
        what="Agent {agent_id}'s custom tools could not be read ({code}); it runs with its own tools only.",
        why="Without the record of what was given, nothing extra is handed to the run.",
        next="Check that the database is running.",
    ),
    "passkey_decided": LogEvent(
        "info",
        what="A passkey step ({action}) ended as {verdict}.",
        why="The Chairman used Windows Hello on the Customize page; the audit log keeps the same decision.",
    ),
    "identity_owner_linked": LogEvent(
        "info",
        what="The owner who was called user:chairman is now {actor}; the audit log says so once.",
        why="People are now users with their own ids (ADR-042); past entries keep user:chairman, so their "
        "hashes still check, and this one entry links the two.",
    ),
    "model_host_imported": LogEvent(
        "info",
        what="The model address given at start is now the model host {model} at {host}, trusted as {kind}; "
        "the audit log says so once.",
        why="Model hosts now live in the tenant's own settings (ADR-046); the first start with --model-url "
        "writes the same host there (and --embed-url / --search-url, when given, their own hosts for meaning "
        "and search), and from then on those rows route chat, meaning and search.",
        next="Nothing to do; to move a job to another machine later, use Customize, Models.",
    ),
    "model_hosts_resolved": LogEvent(
        "info",
        what="The chat uses the model host {model} at {host}, trusted as {kind}; meaning and search use "
        "the hosts saved for them.",
        why="Each job's model host is read from the tenant's own settings at start (ADR-046), and whether "
        "customer data may go to a host is decided by its trust alone.",
    ),
    "model_hosts_unreadable": LogEvent(
        "warning",
        what="The tenant's model hosts could not be read ({code}), so the address given with --model-url "
        "is used as before.",
        why="A database that does not answer must not stop the dashboard; the flag still says which "
        "model to use, and customer data goes only where it went before.",
        next="Check the laptop database; the model hosts are read again at the next start.",
    ),
    "model_url_ignored": LogEvent(
        "info",
        what="The address given with --model-url ({host}) is not used: the tenant's saved model host "
        "{model} is used instead.",
        why="Once a tenant has model hosts they decide (ADR-046); --model-url only writes the first one.",
        next="Leave out --model-url, or start with the address of the saved host.",
    ),
    "model_host_import_skipped": LogEvent(
        "warning",
        what="The model address given at start was not written as a model host: {reason}.",
        why="The one-time import only writes an address the model client accepts today, into a database "
        "that answers; chat, meaning and search still use the address as before.",
        next="Check --model-url, --embed-url and --search-url (http://127.0.0.1 with a port, or https to "
        "our server) and the laptop database; the import is tried again at the next start.",
    ),
    "model_host_repointed": LogEvent(
        "info",
        what="The model host {model} now answers at {host} (it was at {old_host}), as the start-up settings "
        "say; the audit log says so once.",
        why="The start-up settings (model-hosts.yaml, or --model-url, --embed-url and --search-url) name a "
        "new address for a host the first start wrote, and nobody changed that host on the Models page, so "
        "it follows them with the same trust and key (ADR-047).",
        next="Nothing to do; the host is tested again at the next start or by the daily re-test.",
    ),
    "model_host_repoint_refused": LogEvent(
        "warning",
        what="The model host {model} was not moved to {host}: {reason}; it stays at its old address.",
        why="A host the first start wrote follows the start-up settings only when its trust and key stay the "
        "same; any other change is the owner's, signed with their passkey.",
        next="Change the host on Customize, Models, or put its old address back in the start-up settings "
        "(model-hosts.yaml); it is checked again at the next start.",
    ),
    "model_host_test_started": LogEvent(
        "info",
        what="The model host {model} at {host} is being tested ({source}).",
        why="The Test (ADR-046) checks the address, then sends a few fixed requests: the models list, the "
        "context length, a five-word completion, one word's meaning and a test search, as the host's jobs "
        "need. It never sends customer data.",
    ),
    "model_host_test_passed": LogEvent(
        "info",
        what="The model host {model} at {host} passed its test ({source}) in {duration_ms} ms.",
        why="Every step the host's jobs need answered as it should; the result is kept with the host, and "
        "a passed test counts for 7 days.",
    ),
    "model_host_test_refused": LogEvent(
        "warning",
        what="The model host {model} at {host} did not pass its test ({source}): {reason} at the {stage} "
        "step ({code}, http {http_status}).",
        why="The Test refuses an address outside the rules, a host that does not answer or answers in the "
        "wrong shape, a context under 8,192 tokens, or a meaning longer than 2,000 numbers; the answer "
        "itself is never kept or shown.",
        next="Check the host is running and its address, key and model name; run "
        "python -m tools.model_check to test it again. A host that could not be reached keeps its last "
        "result until it is 7 days old.",
    ),
    "model_host_test_drifted": LogEvent(
        "warning",
        what="The model host {model} at {host} answered its test with a different model than last time.",
        why="The daily re-test reads which model answered; a change means the host swapped its model, "
        "which can change answers and their quality.",
        next="If nobody changed the model on purpose, check the host before trusting its answers.",
    ),
    "model_hosts_retest_failed": LogEvent(
        "warning",
        what="The daily re-test of the model hosts could not run ({kind}).",
        why="A failed round must never stop the dashboard; it is tried again in an hour.",
        next="Check the laptop database if it keeps happening.",
    ),
    "model_host_changed": LogEvent(
        "info",
        what="A change to the model host {model} ({action}) by {actor} ended as {verdict}.",
        why="Model hosts are added, tested, trusted, given jobs and removed on the Customize page "
        "(ADR-046); every change and every refusal is audited, and only the owner may say customer data "
        "may go to a host.",
        next="Nothing to do if you made this change; if not, check the audit log and the Models panel.",
    ),
    "model_host_slot_not_deleted": LogEvent(
        "warning",
        what="A removed model host's sealed key for {model} could not be deleted ({code}).",
        why="The host is removed, so no call opens its key any more; the sealed copy is left behind.",
        next="Nothing to do; it can be deleted when the laptop database answers again.",
    ),
    "model_hosts_read_failed": LogEvent(
        "warning",
        what="The tenant's model hosts could not be read just now ({code}), so no customer data was sent.",
        why="Whether customer data may go to a host is asked against its row each time (ADR-046); a "
        "database that does not answer means no, never a guess.",
        next="Check the laptop database; the next question or email asks again.",
    ),
    "model_host_data_closed": LogEvent(
        "info",
        what="Customer data was not sent to the model host for {use}: it may not have it right now.",
        why="Whether customer data may go to a host is asked each time it would be sent (ADR-046): a host "
        "whose test is stale or refused, that lost its trust, or whose job moved, gets nothing.",
        next="Test the host again, or ask the owner to mark it private, on the Customize page's Models "
        "panel.",
    ),
    "identity_recovered": LogEvent(
        "warning",
        what="An owner was recovered with the start-up code: {actor} has a new passkey.",
        why="The dashboard was started with --recover-owner and its code was typed on the page (ADR-042); "
        "unless the start said to keep them, that owner's other passkeys stopped working.",
        next="If the owner did not just recover their account, treat this computer as unsafe and recover "
        "again from a terminal you trust.",
    ),
    "own_passkey_decided": LogEvent(
        "info",
        what="A change to a person's own passkeys ({action}) ended as {verdict}.",
        why="A signed-in person added, renamed or removed one of their passkeys on the Your passkeys "
        "page; the audit log keeps the same decision.",
    ),
    "invite_created": LogEvent(
        "info",
        what="An invite for the role {role} was made by {actor}.",
        why="An owner or admin made an invite on the Members page with their own passkey (ADR-042); its "
        "link works once, for 72 hours, and only its hash is kept.",
    ),
    "invite_accepted": LogEvent(
        "info",
        what="An invite was used: {actor} joined, with a new passkey on their own device.",
        why="Someone opened an invite's link, chose a name and made a passkey (ADR-042); the person, their "
        "role and their passkey were saved together, and the invite cannot be used again.",
        next="If nobody you invited just joined, disable that person on the Members page.",
    ),
    "invite_decided": LogEvent(
        "warning",
        what="Joining with an invite ({action}) was refused as {verdict}.",
        why="The invite was unknown, already used, revoked, lapsed or no longer allowed, or the passkey "
        "did not check out (ADR-042); every bad invite gets the same answer.",
        next="Ask whoever invited you for a new link; if nobody is joining, someone may be guessing links.",
    ),
    "invite_waiting": LogEvent(
        "warning",
        what="Joining with an invite now waits 1 minute.",
        why="Five tries to use an invite failed within 10 minutes (ADR-042), so tries pause to stop "
        "guessing.",
        next="If nobody is joining right now, someone may be guessing invite links; keep links private.",
    ),
    "members_decided": LogEvent(
        "info",
        what="A change on the Members page ({action}) ended as {verdict}.",
        why="An owner or admin invited someone, revoked an invite, changed a role or disabled a person "
        "(ADR-042); the audit log keeps the same decision.",
    ),
    "passkey_first_run_set_up": LogEvent(
        "warning",
        what="The first passkey was set up on this computer's sign-in page, with no code.",
        why="No passkey existed yet, so the first one could be set up from this computer's own page "
        "(ADR-SEC-015); from now on a new passkey needs the start-up code.",
        next="If the owner did not just set up Windows Hello, treat this computer as unsafe and replace "
        "the passkey with the start-up code.",
    ),
    "passkey_first_run_waiting": LogEvent(
        "warning",
        what="Setting up the first passkey with no code now waits 1 minute.",
        why="Five tries were refused within 10 minutes; the wait keeps the audit log from being flooded.",
        next="If the owner did not make those tries, check what else is running on this computer.",
    ),
    "passkey_first_run_not_local": LogEvent(
        "warning",
        what="A try to set up the first passkey with no code was refused: it did not come from this "
        "computer's own page at localhost.",
        why="The first passkey may be set up with no code only from the dashboard page opened at "
        "localhost on this computer (ADR-SEC-015).",
        next="Open the dashboard at http://localhost on this computer; if nobody here tried, check what "
        "else is running on it.",
    ),
    "session_started": LogEvent(
        "info",
        what="A person signed in to the dashboard ({actor}).",
        why="Windows Hello signed the sign-in challenge (or set up a new passkey); "
        "the audit log keeps the same.",
    ),
    "session_ended": LogEvent(
        "info",
        what="A dashboard sign-in ended ({reason}).",
        why="Sign-ins end on Sign out, after 3 hours with nothing done, after 12 hours at most, "
        "or when a person's 4th sign-in replaces their oldest.",
    ),
    "sign_in_failed": LogEvent(
        "warning",
        what="A sign-in to the dashboard failed.",
        why="The Windows Hello answer did not check out; the audit log keeps the reason.",
        next="If the Chairman did not just try to sign in, check what else is running on this laptop.",
    ),
    "sign_in_waiting": LogEvent(
        "warning",
        what="Sign-in to the dashboard now waits 1 minute.",
        why="Five sign-ins failed within 10 minutes.",
        next="If the Chairman did not make those tries, check what else is running on this laptop.",
    ),
    "session_audit_failed": LogEvent(
        "warning",
        what="A sign-out could not be written to the audit log ({code}).",
        why="The database did not take the record; the sign-out itself still happened.",
        next="Check the laptop database is running.",
    ),
    "session_no_access": LogEvent(
        "warning",
        what="A signed-in session was ended: {actor} no longer has a role in this tenant.",
        why="The person was disabled or their tenant-wide membership was revoked since they signed in "
        "(ADR-042); every request looks their role up again.",
        next="If this person should still have access, give them a role again; else nothing to do.",
    ),
    "principal_unreadable": LogEvent(
        "error",
        what="Who is acting could not be read from the database ({code}), so the request was refused.",
        why="The users and memberships tables could not be read; nothing is done for an unknown person.",
        next="Check the laptop database is running.",
    ),
    "claude_key_decided": LogEvent(
        "info",
        what="Saving the Claude API key ended as {verdict}.",
        why="The Chairman saved the Claude key on the Customize page; the audit log keeps the same decision.",
    ),
    "openai_key_decided": LogEvent(
        "info",
        what="Saving the OpenAI API key ended as {verdict}.",
        why="Someone saved the OpenAI key from the chat (for GPT); the audit log keeps the same decision.",
    ),
    "cloud_chat_notice_decided": LogEvent(
        "info",
        what="The notice that the chat's questions and project facts go to {source} ended as {verdict}.",
        why="A cloud model answers in the chat only after an owner or admin has read that notice and said "
        "yes; the audit log keeps the same decision.",
    ),
    "chat_key_in_question": LogEvent(
        "warning",
        what="A question in the chat looked like it held a secret key, so it was not sent to any model and "
        "not kept.",
        why="A key pasted into the chat by mistake must never reach a model or the chat history; the page "
        "offers to save it in the vault instead.",
        next="If it was a real key, save it in the box the chat shows (or replace it if it was shared).",
    ),
    "chat_cloud_not_ready": LogEvent(
        "info",
        what="A question for {model} was not sent: {reason}.",
        why="A cloud model answers in the chat only once its key is saved and its notice was accepted.",
        next="Add the key, or accept the notice, in the box the chat shows.",
    ),
    "chat_cloud_state_unreadable": LogEvent(
        "warning",
        what="Whether {model} has its key and notice could not be read ({code}), so it shows as not "
        "available.",
        why="The laptop database did not answer; a cloud model is never offered on a guess.",
        next=_SEE_DASHBOARD,
    ),
    "chat_cloud_refused": LogEvent(
        "warning",
        what="A question for {model} was not sent: the model gate said {reason}.",
        why="Every cloud call is checked first for secrets, customer data and the monthly spend cap; "
        "nothing is trimmed and nothing goes to another model instead.",
        next="Start a New chat without the customer's details, wait for next month's cap, or use the local "
        "model.",
    ),
    "server_token_decided": LogEvent(
        "info",
        what="Saving the server access token ended as {verdict}.",
        why="The Chairman saved it on the Customize page; the audit log keeps the same decision.",
    ),
    "model_key_decided": LogEvent(
        "info",
        what="Saving our server model's key ended as {verdict}.",
        why="The Chairman saved it on the Customize page; the audit log keeps the same decision.",
    ),
    "model_local_key_decided": LogEvent(
        "info",
        what="Giving the model servers on this machine our model's key ended as {verdict}.",
        why="The server's one-time import (tools.import_connector_keys --model-key) sealed the key from its "
        "own credentials and named it on the local model hosts; the audit log keeps the same decision.",
    ),
    "tenant_settings_decided": LogEvent(
        "info",
        what="Saving the settings (time zone, briefing times, names) ended as {verdict}.",
        why="The owner saved them on the Customize page; the audit log keeps the same decision.",
    ),
    # ---- the owner's site address (ADR-042 §8): one https address the dashboard is also reached at
    "site_address_decided": LogEvent(
        "info",
        what="Saving the site address ended as {verdict}.",
        why="The owner set, changed or removed it on the Customize page, confirmed with their own passkey; "
        "the audit log keeps the same decision.",
    ),
    "site_address_in_use": LogEvent(
        "info",
        what="The dashboard now also answers at the site address {host}, as well as at localhost.",
        why="The owner saved this address. Each passkey works only at the address it was made at.",
        next="Keep a sign-in gate such as Cloudflare Access in front of it; remove the address on the "
        "Customize page to answer at localhost only.",
    ),
    "site_address_cleared": LogEvent(
        "info",
        what="The site address was removed: the dashboard now answers at localhost only.",
        why="The owner removed it on the Customize page, confirmed with their own passkey.",
    ),
    # ---- the alert keys sealed in the vault from the page (ADR-047 slice 2)
    "alert_key_decided": LogEvent(
        "info",
        what="The {setting} alert setting: {action} ended as {verdict}.",
        why="The owner saved, removed or tested it on Customize, Settings, Alerts (saving and removing need "
        "their own passkey); the audit log keeps the same decision, never the value.",
    ),
    "alert_key_in_use": LogEvent(
        "info",
        what="The {setting} alert setting is used, from {source}.",
        why="It was found at start: a server credential or environment variable wins over the one saved on "
        "the page.",
    ),
    "alert_key_missing": LogEvent(
        "warning",
        what="The {setting} alert setting is left out: it is neither saved on the page nor given as a "
        "credential.",
        why="This copy was started with alerts on, but nothing tells it where to send or read them.",
        next="Save it on Customize, Settings, Alerts (the owner, with their passkey), then restart Agent "
        "Zaaheen.",
    ),
    "alert_keys_unreadable": LogEvent(
        "warning",
        what="The alert settings saved on the page could not be read at start ({code}).",
        why="The database or the vault did not answer when the dashboard started.",
        next="Check the database is running, then restart Agent Zaaheen; credentials given to it still work.",
    ),
    # ---- the service keys sealed in the vault from the page (ADR-047 slice 5b-1)
    "service_key_decided": LogEvent(
        "info",
        what="The {setting} service key: {action} ended as {verdict}.",
        why="The owner saved, removed or tested it on Customize, Settings, Service keys (saving and removing "
        "need their own passkey); the audit log keeps the same decision, never the key.",
    ),
    "service_key_in_use": LogEvent(
        "info",
        what="The {setting} service key is used, from {source}.",
        why="It was found at start: a server credential or environment variable wins over the one saved on "
        "the page.",
    ),
    "service_key_missing": LogEvent(
        "info",
        what="The {setting} service key is not set up, so that part is off.",
        why="It is neither saved on the page nor given as a credential; everything else works without it.",
        next="To turn it on, save the key on Customize, Settings, Service keys (the owner, with their "
        "passkey), then restart Agent Zaaheen.",
    ),
    "service_keys_unreadable": LogEvent(
        "warning",
        what="The service keys saved on the page could not be read at start ({code}).",
        why="The database or the vault did not answer when the dashboard started.",
        next="Check the database is running, then restart Agent Zaaheen; credentials given to it still work.",
    ),
    "server_key_imported": LogEvent(
        "info",
        what="The server's {setting} key: the one-time import into the vault ended as {verdict}.",
        why="The server's one-time import (tools.import_connector_keys --service-keys) seals each key it "
        "holds only as a systemd credential into the page's own slot, so a move to the bundle keeps it; "
        "one already in the vault is left as it is.",
    ),
    # ---- standby start (ADR-047 slice 1): a restored or rehearsal copy that cannot clash with the live one
    "standby_started": LogEvent(
        "warning",
        what="This copy started in standby: it reads no mailbox, sends nothing to anyone and runs no "
        "timed job.",
        why="Its app data holds a standby file (a restore leaves one, and AGENTZAAHEEN_STANDBY=1 sets "
        "one), so it cannot answer customers or alert people twice while another copy is live.",
        next="When this copy should take over, the owner presses Go live on the dashboard and confirms with "
        "their own passkey. Switch the other copy off first.",
    ),
    "standby_decided": LogEvent(
        "info",
        what="Taking this copy out of standby ended as {verdict}.",
        why="Someone pressed Go live on the dashboard; only the owner may, with their own passkey. The audit "
        "log keeps the same decision.",
    ),
    "standby_left": LogEvent(
        "info",
        what="This copy left standby and is live now: it reads the mailboxes, sends alerts and runs its "
        "timed jobs.",
        why="The owner pressed Go live on the dashboard and confirmed with their own passkey.",
        next="Make sure no other copy of this install is still live.",
    ),
    "standby_file_not_removed": LogEvent(
        "warning",
        what="This copy is live now, but its standby file could not be removed ({kind}).",
        why="The app data folder could not be written.",
        next="Delete the file named standby in the app data folder, or this copy starts in standby again "
        "after a restart.",
    ),
    # ---- the bundle's Cloudflare Tunnel (ADR-047 slice 3): only a live copy hands the tunnel its token
    "tunnel_handed": LogEvent(
        "info",
        what="The Cloudflare Tunnel was handed its token: it connects within about a minute, and the site's "
        "public address then reaches this copy.",
        why="This copy is live (it started live, or the owner pressed Go live), and a tunnel token is saved "
        "in its app data.",
        next="Make sure no other copy of this install still runs the same tunnel: there, put it in standby "
        "and run docker compose restart tunnel (or switch that box off).",
    ),
    "tunnel_not_handed": LogEvent(
        "error",
        what="The Cloudflare Tunnel could not be handed its token ({kind}), so the site's public address "
        "does not reach this copy.",
        why="The saved token could not be opened with this box's vault master key, or the tunnel's in-memory "
        "folder could not be written.",
        next="Save the token again with install.sh --tunnel-token-stdin (or install.ps1 -TunnelTokenStdin), "
        "then restart: docker compose restart app.",
    ),
    "standby_send_held": LogEvent(
        "info",
        what="A message was not sent ({kind}), because this copy is in standby.",
        why="A copy in standby sends nothing to anyone, so it cannot clash with the live copy.",
        next="Nothing to do on this copy; the owner presses Go live on the dashboard when it should take "
        "over.",
    ),
    "site_sessions_ended": LogEvent(
        "info",
        what="Sign-ins made at the old site address were ended ({count}).",
        why="The owner moved or removed the site address, so sessions started there no longer count.",
        next="Sign in again at the new address with a passkey made there.",
    ),
    "first_passkey_not_set_up": LogEvent(
        "warning",
        what="No passkey is set up yet: the first one is set up with no code from this computer's own page.",
        why="Until the first passkey exists, whoever reaches that page first can make it (ADR-SEC-015).",
        next="Open the dashboard at http://localhost on this computer and set up Windows Hello now, before "
        "putting any tunnel or reverse proxy in front of it.",
    ),
    "site_address_unusable": LogEvent(
        "warning",
        what="The saved site address was not used ({code}): the dashboard answers at localhost only.",
        why="The address saved earlier does not pass today's checks (https, a real name, no path).",
        next="Open the dashboard at localhost and save the site address again on the Customize page.",
    ),
    "site_address_unreadable": LogEvent(
        "warning",
        what="The saved site address could not be read at start ({code}): the dashboard answers at "
        "localhost only for now.",
        why="The database did not answer when the dashboard started.",
        next="Check the database is running, then restart the dashboard.",
    ),
    "site_host_refused": LogEvent(
        "info",
        what="A request was refused: it named a host the dashboard does not answer.",
        why="Only localhost and the owner's saved site address are answered (this stops another web page "
        "reaching the dashboard through a name that points at this computer).",
        next="If you opened the dashboard at its site address, check the address saved on the Customize page "
        "matches it exactly and that sign-in is on.",
    ),
    # ---- the database (one line per write: what kind of record, never its contents)
    "store_saved": LogEvent(
        "info",
        what="Wrote {record} to the database in {duration_ms} ms.",
        why="Agent Zaaheen keeps it so it is not forgotten.",
    ),
    "store_unchanged": LogEvent(
        "info",
        what="Nothing needed writing for {record} ({duration_ms} ms).",
        why="The database already had it, or it was no longer waiting, so nothing changed.",
    ),
    "store_write_failed": LogEvent(
        "warning",
        what="Could not save {record} to the database.",
        explains="code",
    ),
    # ---- local settings files read at start
    "settings_loaded": LogEvent(
        "info",
        what="The {setting} list was loaded ({entries} entries).",
        why="The dashboard was started with it.",
    ),
    "settings_refused": LogEvent(
        "error",
        what="The {setting} list was not used, so the dashboard did not start.",
        why="The file breaks one of its rules; the exact rule is printed on the dashboard's console.",
        next="Fix the file in projects/ and start the dashboard again.",
    ),
    "registry_item_refused": LogEvent(
        "warning",
        what="A {kind} was not loaded into the registry.",
        why="It broke a registry rule ({code}).",
        next="Fix the item's files, or remove it; everything else loaded normally.",
    ),
    # ---- what a workspace is built with (languages and providers, F17 slice 5b-1)
    "profile_read": LogEvent(
        "info",
        what="Read what the {workspace} workspace is built with: {entries} providers found.",
        why="Its repository changed since the last look, or this was the first look since the start.",
    ),
    "profile_failed": LogEvent(
        "warning",
        what="Could not read what the {workspace} workspace is built with: {said}",
        explains="code",
        vendor="source",
    ),
    # ---- the model map (F10, ADR-033): which model a role may use, customer data, spend caps
    "model_call_refused": LogEvent(
        "warning",
        what="The {role} role asked for a level {model_level} model and was refused ({reason}).",
        why="A role may only use a model at or below its pack's level ({role_level}); level 0 has no model.",
        next="Nothing is sent anywhere. If the role needs a stronger model, its pack must say so first.",
    ),
    "model_call_cleared_local": LogEvent(
        "info",
        what="The {role} role may use our own model {model} (level {model_level}).",
        why="It is at or below the role's level, and our own models cost nothing per call.",
    ),
    "model_customer_data_refused": LogEvent(
        "warning",
        what="A call to {model} from the {role} role was refused: the prompt holds customer data ({reason}).",
        why="Customer data never goes to a cloud model (ADR-023); the call is refused, not trimmed.",
        next="Run that job on our local model, or build its prompt from cleaned totals and findings only.",
    ),
    "model_secret_refused": LogEvent(
        "warning",
        what="A call to {model} from the {role} role was refused: the prompt holds a key, token or password.",
        why="A secret never leaves Agent Zaaheen (F11, before anything leaves); it is refused, not trimmed.",
        next="Find where the secret entered the prompt and keep it out; tell Claude if it keeps happening.",
    ),
    "model_cloud_check_passed": LogEvent(
        "info",
        what="The prompt for {model} passed the customer-data check ({checked} parts).",
        why=(
            "No part is tagged customer data, and the second net found no email, phone number,"
            " card number or customer ID."
        ),
    ),
    "model_call_cleared": LogEvent(
        "info",
        what=(
            "The {role} role may call {model} for {use}: up to {estimate_usd} USD,"
            " with {spent_usd} of {cap_usd} USD spent this month."
        ),
        why="The worst case of this call still fits under that use's cap and the monthly total.",
    ),
    "model_spend_refused": LogEvent(
        "warning",
        what=(
            "A call to {model} from the {role} role was refused ({reason}): up to {estimate_usd} USD"
            " would pass the {use} cap, with {spent_usd} of {cap_usd} USD spent this month."
        ),
        why="The monthly caps are in code (ADR-033) so no one use can eat the month's Claude credit.",
        next=(
            "The run is marked did not run, never answered by a weaker model."
            " Changing a cap is the Chairman's call."
        ),
    ),
    "model_spend_recorded": LogEvent(
        "info",
        what=(
            "A call to {model} cost {cost_usd} USD for {use}; {spent_usd} of {cap_usd} USD spent this month."
        ),
        why="Worked out from the API's own token counts and the pinned price table.",
    ),
    "model_spend_notice": LogEvent(
        "warning",
        what="The {use} cap is at {percent}% of its {cap_usd} USD this month.",
        why="The last Claude call crossed the 80% line.",
        next="It is named in the morning briefing; at 100% that use stops until next month.",
    ),
    "model_names_unreadable": LogEvent(
        "warning",
        what="Our customers' names could not be read for the customer-data check, so the cloud call stopped.",
        why="Without the name list a customer's name could slip through, so no cloud call may go ({reason}).",
        next="Check the database is up; the call can be asked again once the names can be read.",
    ),
    "model_cloud_call_failed": LogEvent(
        "warning",
        what="The {role} role's call to {model} for {use} (run {run_id}) did not get an answer: {said}",
        explains="code",
    ),
    "model_miss_not_recorded": LogEvent(
        "error",
        what=(
            "The {role} role's run {run_id} did not run, and that could not be written down,"
            " so the morning briefing will not name it: {said}"
        ),
        explains="code",
    ),
    "model_cloud_call_done": LogEvent(
        "info",
        what=(
            "The {role} role's call to {model} for {use} (run {run_id}) finished ({stop}):"
            " {tokens_in} tokens in, {tokens_out} out, {cache_read} read from cache,"
            " {cache_write} written to cache; it cost {cost_usd} USD."
        ),
        why="Every cloud model call is logged with its counts and cost, never its text (ADR-033).",
    ),
    # ---- ADR-046 slice 6: the model map's levels on the hosts the owner chose, and the OpenAI door
    "model_hosted_call_done": LogEvent(
        "info",
        what=(
            "The {role} role's call to {model} for {use} (run {run_id}) finished ({stop}):"
            " {tokens_in} tokens in, {tokens_out} out; it cost nothing, as it ran on a private model host."
        ),
        why="A level the owner pointed at their own private host is logged with its counts, never its text "
        "(ADR-046).",
    ),
    "model_no_price_refused": LogEvent(
        "warning",
        what="A call from the {role} role to its level {model_level} model was refused: that cloud model "
        "host has no price.",
        why="The monthly spend caps can only count a cloud model whose price is known (ADR-046); nothing "
        "was sent.",
        next="Add the host again with its price on Customize -> Models, or point the level at another host.",
    ),
    "model_level_no_host": LogEvent(
        "warning",
        what="The {role} role's run {run_id} asked for a level {model_level} model, but no model host does "
        "that level, so it did not run.",
        why="Each level runs only on the host chosen for it on Customize -> Models (ADR-046); another "
        "level's host never answers in its place.",
        next="If the role needs that level, choose a host for it on Customize -> Models.",
    ),
    "model_level_resolved": LogEvent(
        "info",
        what="Level {model_level} runs on the model host {model} at {host} right now, treated as {kind}.",
        why="Each level's host is read from the tenant's own settings at the moment of the call (ADR-046); "
        "a cloud host gets the customer-data check and the spend caps.",
    ),
    "model_level_unreadable": LogEvent(
        "warning",
        what="The tenant's model hosts could not be read just now ({code}), so a model level did not run.",
        why="Which host does a level is asked each time (ADR-046); a database that does not answer means "
        "no call, never a guess.",
        next="Check the laptop database; the next run asks again.",
    ),
    "model_door_answered": LogEvent(
        "info",
        what="The model host answered through the OpenAI door in {duration_ms} ms.",
        why="A level's call was cleared by the model gate and sent to the host the owner chose (ADR-046).",
    ),
    "model_door_failed": LogEvent(
        "warning",
        what="The model host did not answer through the OpenAI door (http {status}): {said}",
        explains="code",
    ),
    # ---- the scout (F17 slice 5b-2): it reads a repository and advises; it switches nothing on
    "scout_asked": LogEvent(
        "info",
        what="The scout was asked about the {workspace} workspace: {verdict}.",
        why="The Chairman pressed Ask the scout on that workspace's page.",
    ),
    "scout_finished": LogEvent(
        "info",
        what="The scout finished the {workspace} workspace in {duration_ms} ms: {entries} roles reviewed.",
        why="It read the repository, the local model answered, and code checked the answer.",
    ),
    "scout_kept_first_answer": LogEvent(
        "info",
        what="The scout's answer for the {workspace} workspace was saved though its run was cut short.",
        why="It had a usable answer and was asking the model to correct a part of it when the run ended.",
    ),
    "scout_failed": LogEvent(
        "warning",
        what="The scout could not finish the {workspace} workspace (stage {stage}): {said}",
        explains="code",
    ),
    # ---- chat records (F19 slice 1): every chat kept; the words never go in a log line
    "chat_turn_kept": LogEvent(
        "info",
        what="Kept turn {entries} of the {workspace} chat ({stage}).",
        why="A question in the dashboard chat was answered, and every chat is kept as a record.",
    ),
    "chat_record_failed": LogEvent(
        "warning",
        what="A chat answer was shown but could not be kept as a record (the {workspace} chat): {said}",
        explains="code",
    ),
    "chat_thread_failed": LogEvent(
        "warning",
        what="The {workspace} chat's conversation could not be read back or ended: {said}",
        explains="code",
        next="The chat still answers new questions. If this repeats, check the laptop database is running.",
    ),
    "chat_ended": LogEvent(
        "info",
        what="Ended {entries} conversation(s) of the {workspace} chat ({reason}).",
        why="New chat was pressed: the conversation stays on record and the next question starts a new one.",
    ),
    "chats_ended": LogEvent(
        "info",
        what="Ended {entries} chat conversation(s) ({reason}).",
        why="A sign-in started or ended, so every project's conversation starts afresh; records are kept.",
    ),
    "chats_end_failed": LogEvent(
        "warning",
        what="Could not end the chat conversation of one workspace: {said}",
        explains="code",
        next="Nothing to do: that conversation ends by itself after 3 hours idle. "
        "If this repeats, check the laptop database is running.",
    ),
    "chat_waiting": LogEvent(
        "info",
        what="A chat question waits its turn: {entries} ahead of it.",
        why="The model answers one question at a time, so the next waits instead of being refused.",
    ),
    "chat_remembered": LogEvent(
        "info",
        what="The model got {entries} earlier exchanges of the conversation ({count} kept) with it.",
        why="It remembers the last 6 exchanges (Chairman, 27 Oct 2026) so a follow-up question makes sense.",
    ),
    "chat_prompt_arranged": LogEvent(
        "info",
        what=(
            "The chat question went to the model with {facts_chars} characters of facts ({how}), "
            "{updated_chars} of updated cards, {documents_chars} of documents "
            "and {entries} earlier exchanges."
        ),
        why=(
            "The facts a conversation opened with are sent first every time, so the model server reuses "
            "what it already read and reads only what is new (chat speed, 3 Dec 2026)."
        ),
    ),
    "chat_history_unavailable": LogEvent(
        "warning",
        what="The model answered the {workspace} chat without the earlier conversation: {said}",
        explains="code",
        next="The question was still answered, only without memory. If this repeats, check the laptop "
        "database is running and the vault key has not changed.",
    ),
    "chats_forgotten": LogEvent(
        "info",
        what="Removed {entries} chat conversations not used for 12 months.",
        why="Chats are kept 12 months (Chairman, 27 Oct 2026); the daily clean-up ran.",
    ),
    "chats_forget_failed": LogEvent(
        "warning",
        what="Could not remove old chats from one workspace this time: {said}",
        explains="code",
        next="It is tried again tomorrow. If this repeats, check the laptop database is running.",
    ),
    "chats_sweep_failed": LogEvent(
        "warning",
        what="The daily clean-up of old chats could not run this time.",
        why="It stopped with an unexpected {kind} error.",
        next="It is tried again tomorrow. If this repeats, check the laptop database is running.",
    ),
    # ---- daily summaries and the morning briefing (F17 slice 6): written by code, read-only
    "folder_picked": LogEvent(
        "info",
        what="The Chairman connected a folder on this laptop ({folder}) to the {workspace} workspace, "
        "set to {setting}.",
        why="He signed this exact folder and setting with Windows Hello (ADR-040, ADR-SEC-012); only the "
        "Folder Bridge reads it, and in Local only nothing about it leaves the laptop.",
    ),
    "folder_setting_changed": LogEvent(
        "info",
        what="The setting of folder {folder} in the {workspace} workspace is now {setting}.",
        why="The Chairman changed it (more access needs Windows Hello; Off does not).",
    ),
    "folder_unblocked": LogEvent(
        "info",
        what="The Chairman unblocked one file in folder {folder} of the {workspace} workspace.",
        why="Blocked files (keys, passwords, databases) are refused by default; one file at a time may be "
        "unblocked with Windows Hello. Its content is still checked for secrets when read.",
    ),
    "folder_removed": LogEvent(
        "info",
        what="Folder {folder} was disconnected from the {workspace} workspace; its word index was deleted.",
        why="The Chairman removed it; nothing in the folder itself was touched.",
    ),
    "folder_read": LogEvent(
        "info",
        what="A {action} in folder {folder} of the {workspace} workspace was done through the Folder Bridge "
        "for the Chairman's page.",
        why="Every read of a laptop folder is logged (ADR-SEC-012); the result stayed on this laptop.",
    ),
    "folder_refused": LogEvent(
        "warning",
        what="The Folder Bridge refused a {action} in folder {folder} of the {workspace} workspace ({code}).",
        why="Only files inside a picked folder that are not blocked may be read (ADR-SEC-012).",
        next="Nothing to do unless you meant that file: the page says why in plain words.",
    ),
    "folder_indexed": LogEvent(
        "info",
        what="Folder {folder} of the {workspace} workspace was read for its words: {entries} files indexed, "
        "{skipped} not read.",
        why="The laptop keeps each connected folder's words in its own database, so the Chairman can "
        "search them and the chat can find passages for Our server folders; the words never leave "
        "the laptop.",
    ),
    "folder_index_failed": LogEvent(
        "warning",
        what="Folder {folder} of the {workspace} workspace could not be read for its words ({code}).",
        why="The folder may have moved, or the laptop's database could not be reached.",
        next="It is tried again in 15 minutes; if the folder moved, remove it and pick it again.",
    ),
    "folder_passages_sent": LogEvent(
        "info",
        what="A chat question in the {workspace} workspace took {entries} passages from folder {folder} "
        "to our own server's model.",
        why="The folder is set to Our server (signed with Windows Hello), so the chat may send short "
        "passages of matching files with a question; each is recorded under What left this laptop and "
        "none is kept there.",
    ),
    "workspace_tools_source_failed": LogEvent(
        "warning",
        what="One source of workspace {workspace}'s own tools could not be read ({code}).",
        why="Its tools are left out of this run; the workspace's other tools (such as its connector reads) "
        "still work.",
        next="Usually the laptop database was busy; the next run tries again.",
    ),
    "workspace_tools_unreadable": LogEvent(
        "warning",
        what="An agent run in workspace {workspace} started without its workspace's own tools ({code}).",
        why="Its workspace's tools (such as its Our server folders) could not be read, so the run works "
        "without them rather than not at all.",
        next="Usually the laptop database was busy; the next run tries again.",
    ),
    "folder_passage_blocked": LogEvent(
        "warning",
        what="A passage from folder {folder} of the {workspace} workspace was stopped before it left "
        "({code}).",
        why="Every passage is checked for secrets before it goes to our server; one that holds a secret "
        "never leaves the laptop.",
        next="Nothing to do: the chat answered without it. What left this laptop shows it as stopped.",
    ),
    "folder_passages_failed": LogEvent(
        "warning",
        what="No folder passages went with a chat question in the {workspace} workspace ({code}).",
        why="A passage leaves only after it is recorded under What left this laptop; that could not be done, "
        "so none was sent and the chat answered without them.",
        next="Usually the laptop database was busy; the next question tries again.",
    ),
    "board_minutes_written": LogEvent(
        "info",
        what="The Board Secretary wrote this week's meeting minutes in the board channel of the "
        "{workspace} workspace.",
        why="On Mondays the board holds its weekly meeting (ADR-038): the minutes are counts written by "
        "code, never anyone's words, and the heads answer them with their progress, blockers and asks.",
    ),
    "board_minutes_failed": LogEvent(
        "warning",
        what="The Board Secretary could not write this week's minutes for the {workspace} workspace "
        "({code}).",
        why="The board's counts or the message could not be read or kept; the summary is still saved "
        "without the board's week.",
        next="Nothing to do if it was a short outage: press 'Make today's summaries now' on Monday to retry.",
    ),
    "email_report_written": LogEvent(
        "info",
        what="Wrote this morning's email report on the {workspace} workspace's message board: {entries} "
        "mailboxes, {count} new emails, {waiting} waiting for a person, {failing} to reconnect.",
        why="Every morning, with the daily summaries, code writes one report per workspace with a connected "
        "mailbox from the stored emails' counts, senders and subjects; no model reads them.",
    ),
    "email_report_kept": LogEvent(
        "info",
        what="This morning's email report for the {workspace} workspace was already on its board, so it was "
        "not written again.",
        why="One report a day: today's summaries were made again after it was written.",
    ),
    "email_report_section_skipped": LogEvent(
        "info",
        what="Left the {source} mailbox out of the {workspace} workspace's email report ({reason}).",
        why="It is not connected now (email.not_connected), or its mailbox record is missing "
        "(email.no_mailbox), so there is nothing of it to count.",
        next="Nothing to do if it was disconnected on purpose; otherwise connect it again on Customize, "
        "Connectors.",
    ),
    "emails_waiting_not_read": LogEvent(
        "warning",
        what="Could not count the emails waiting for a person in the {workspace} workspace for Home's "
        "Action required: {said}",
        explains="code",
    ),
    "home_facts_not_read": LogEvent(
        "warning",
        what='Could not read the {source} for the chat\'s "what happened" facts, so the chat says it '
        "could not check them: {said}",
        explains="code",
    ),
    "email_marked": LogEvent(
        "info",
        what="A person ({actor}) marked {count} waiting email(s) of one group in project {project_id} "
        "({verdict}).",
        why="A person dealt with them or found them not important; it takes them off the Needs you list "
        "and Action required, and the emails' class never changes.",
    ),
    "email_unmarked": LogEvent(
        "info",
        what="A person ({actor}) took back the marks on {count} email(s) of one group in project "
        "{project_id} ({verdict}).",
        why="They marked it by mistake (Undo or Unmark); the emails wait for a person again, back on the "
        "Needs you list and Action required.",
    ),
    "email_marked_all": LogEvent(
        "info",
        what="A person ({actor}) asked to mark every waiting email of project {project_id} Not important at "
        "once: {count} marked, {waiting} still waiting up to that moment ({verdict}).",
        why="Too many emails waited for a person to mark one by one (Mark all on the Email tab, signed with "
        "their own passkey); marked emails leave the Needs you list and Action required, their class never "
        "changes, and Undo brings the whole press back.",
    ),
    "email_unmarked_all": LogEvent(
        "info",
        what="A person ({actor}) took back one Mark all press in project {project_id}: {count} email(s) wait "
        "for a person again ({verdict}).",
        why="They pressed Undo after Mark all; the emails go back on the Needs you list and Action required.",
    ),
    # ---- lessons agents learn from people's marks (ADR-050 slice 1): proposed by code, decided by a person
    "lesson_round_done": LogEvent(
        "info",
        what="The daily look at people's corrections in project {project} proposed {count} new lesson(s), "
        "sent {removed} back to wait for a person and asked to retire {checked}.",
        why="People corrected the same kind of thing often enough (Not important marks, edited or "
        "turned-down drafts, chain results sent back: 3 times on 2 days); nothing changes until an owner "
        "or admin accepts a lesson, and a lesson only ever advises.",
    ),
    "lesson_runs_counted": LogEvent(
        "info",
        what="The daily look in project {project} counted how runs given lessons went: {count} helped, "
        "{removed} contradicted.",
        why="A run's drafts approved without an edit (or its chain result accepted) count as helped; edited, "
        "turned down or set aside count as contradicted. Each run counts once per lesson.",
    ),
    "lessons_given": LogEvent(
        "info",
        what="The {role} agent's run {run_id} in project {project_id} was given {count} lesson(s) people "
        "taught it.",
        why="Active lessons for its role go into its prompt as advice, never instructions; each one given is "
        "recorded with the run, so the run can be replayed exactly.",
    ),
    "lessons_held_out": LogEvent(
        "info",
        what="The {role} agent's run {run_id} in project {project_id} was given no lessons: it is in the "
        "holdout.",
        why="About 1 run in 10 runs without lessons, so we can measure whether lessons help.",
    ),
    "lessons_not_given": LogEvent(
        "warning",
        what="The {role} agent's run in project {project_id} went on without its lessons ({code}).",
        why="Its lessons could not be read or recorded; lessons are advice, so the run still works.",
        next="Nothing to do unless it keeps happening; then check the database is up.",
    ),
    "agent_findings_repeated": LogEvent(
        "info",
        what="The {role} agent's run {run_id} found {count} thing(s) it had saved in the last 7 days, "
        "so they were not saved again.",
        why="Its own schedule woke it and nothing had changed: the same finding every day would bury the new "
        "ones. Anything with a new number, date, link or name is always saved.",
    ),
    "past_findings_given": LogEvent(
        "info",
        what="The {role} agent's run in project {project_id} was shown today's date and its own {count} "
        "newest finding(s).",
        why="So it can judge what is recent and say what changed since its last work; its earlier findings "
        "are a model's words, shown as information, never instructions.",
    ),
    "past_findings_unreadable": LogEvent(
        "warning",
        what="The {role} agent's run in project {project_id} went on without its earlier findings ({code}).",
        why="Its newest findings could not be read; they are context, so the run still works, with today's "
        "date only.",
        next="Nothing to do unless it keeps happening; then check the database is up.",
    ),
    "chat_lessons_given": LogEvent(
        "info",
        what="The chat in project {project} was given {count} lesson(s) for writing email replies.",
        why="The chat may write an email reply there, so it reads what people corrected in replies before, "
        "as advice; chat questions are not runs, so no run is named.",
    ),
    "chat_lessons_held_out": LogEvent(
        "info",
        what="The chat in project {project} was given no lessons for this question: it is in the holdout.",
        why="About 1 question in 10 is answered without lessons, so we can measure whether lessons help.",
    ),
    "chat_lessons_unreadable": LogEvent(
        "warning",
        what="The chat in project {project} answered without its lessons for email replies ({code}).",
        why="Its lessons could not be read; lessons are advice, so the chat still answers.",
        next="Nothing to do unless it keeps happening; then check the database is up.",
    ),
    "chat_lessons_not_given": LogEvent(
        "warning",
        what="The chat in project {project} answered without its lessons for email replies.",
        why="Reading them stopped with an unexpected {kind} error; lessons are advice, so the chat still "
        "answers.",
        next="Nothing to do unless it keeps happening; then check the dashboard's log around this line.",
    ),
    # ---- the demo seed tool (tools.demo_seed): a made-up project for the championship video, never a real
    "demo_seed_created": LogEvent(
        "info",
        what="The demo seed tool made the made-up project {project} ({actor} ran it).",
        why="A demo project for the video: a made-up company whose emails are all on example domains; it is "
        "switched off, has no agents and cannot spend.",
    ),
    "demo_seed_filled": LogEvent(
        "info",
        what="The demo seed tool put {count} made-up email(s) in project {project} and marked {entries} Not "
        "important; its lessons round proposed {waiting} lesson(s).",
        why="The emails went through the real triage rules and the Email tab's own marks, so the lesson "
        "waits in Proposals like any other.",
    ),
    "demo_seed_refused": LogEvent(
        "warning",
        what="The demo seed tool refused project {project} ({code}); nothing was changed.",
        why="It only changes a project it made itself, so a real project is never touched.",
        next="Choose a new address for the demo project; to remove an old demo, archive and delete it from "
        "its page in the dashboard (needs the owner's passkey).",
    ),
    # ---- the agent exam (tools.agent_exam): real tasks in a demo project, graded by code
    "agent_exam_finished": LogEvent(
        "info",
        what="The agent exam in project {project} finished: {count} item(s) looked at.",
        why="Each task went through the normal queue and checks; an item that could not run is not a pass.",
    ),
    "agent_exam_refused": LogEvent(
        "warning",
        what="The agent exam refused project {project}; nothing was changed.",
        why="It only uses a demo project made by the demo seed tool, so a real project is never touched.",
        next="Name a demo project, or make one with tools.demo_seed.",
    ),
    "lesson_round_failed": LogEvent(
        "warning",
        what="The daily look at Not important marks could not run in project {project}.",
        why="It stopped with an unexpected {kind} error; the other projects still ran.",
        next="Nothing to do unless it keeps happening; it runs again tomorrow (check the database is up).",
    ),
    "lessons_daily_failed": LogEvent(
        "warning",
        what="The daily look at Not important marks could not run this time ({kind}).",
        why="The database or the list of projects did not answer.",
        next="Nothing to do unless it keeps happening; it is tried again tomorrow.",
    ),
    "lesson_decided": LogEvent(
        "info",
        what="A person ({actor}) asked for '{action}' on a lesson in project {project_id} ({verdict}).",
        why="Owners and admins decide what agents learn: accept, edit, set aside, switch off or on, delete, "
        "export or turn down a suggestion; every decision is audited.",
    ),
    "lesson_used": LogEvent(
        "info",
        what="A person ({actor}) took a lesson's suggestion in project {project_id}: {count} use recorded.",
        why="They pressed Mark it on a Likely not important suggestion; a use counts once per email.",
    ),
    "lesson_names_unreadable": LogEvent(
        "warning",
        what="An edited lesson was refused because the customer-name list could not be read.",
        why="Every edited lesson is checked for customer names first; without the list it cannot be checked.",
        next="Try again in a moment; if it keeps happening, check the laptop database is running.",
    ),
    "lessons_not_read": LogEvent(
        "warning",
        what="Could not read or change the lessons of the {workspace} workspace: {said}",
        explains="code",
    ),
    "email_needs_you_not_read": LogEvent(
        "warning",
        what="Could not read or mark the Email tab's waiting emails in the {workspace} workspace: {said}",
        explains="code",
    ),
    "email_report_failed": LogEvent(
        "warning",
        what="Could not write this morning's email report for the {workspace} workspace: {said}",
        explains="code",
    ),
    # ---- the timeline: what changed and when (V1 review item 5)
    "timeline_change_recorded": LogEvent(
        "info",
        what="Recorded a change ({kind}) in the {workspace} workspace's timeline.",
        why="A site went down or came back up, or the project's health moved to another colour.",
    ),
    "timeline_change_failed": LogEvent(
        "warning",
        what="Could not record a change in the {workspace} workspace's timeline: {said}",
        explains="code",
        next="It is tried again at the next check, in a minute.",
    ),
    "timeline_job_failed": LogEvent(
        "warning",
        what="The timeline job could not finish this check.",
        why="It stopped with an unexpected {kind} error.",
        next=f"It checks again in a minute. {_SEE_DASHBOARD}",
    ),
    # ---- a project's fact sheet: code collects, agents explain (31 Dec 2026)
    "fact_sheet_made": LogEvent(
        "info",
        what="Made the {workspace} project's fact sheet: {entries} facts, {unread} of them not known or old.",
        why="Code collects each project's facts about once an hour, whether or not anyone reads them.",
    ),
    "fact_sheet_used": LogEvent(
        "info",
        what="Handed out a fact sheet of the {workspace} project ({entries} facts).",
        why="An agent is about to work. A sheet that was handed out never changes, and all agents of one "
        "night are given the same one, so everyone works from the same facts.",
    ),
    "facts_given": LogEvent(
        "info",
        what="Gave the {role} agent its part of the project's fact sheet: {chars} characters, {count} "
        "facts left out for room ({outcome} part).",
        why="Agents work from facts that code collected. An internal part closes every tool of the run that "
        "could carry words out; a public part holds nothing internal, so web tools stay open.",
    ),
    "facts_not_given": LogEvent(
        "warning",
        what="The {role} agent worked without today's facts, and was told so.",
        why="No sheet could be made or read in time, or the task could not keep which sheet it was.",
        next="Nothing to do for one run. If it repeats, look for fact_sheet_failed or fact_sheet_crashed "
        "before it.",
    ),
    "facts_past_unread": LogEvent(
        "warning",
        what="It could not be read whether the {role} agent's earlier tries had internal facts: {said}",
        explains="code",
        next="Nothing to do: its run was closed to the web to be safe. If it repeats, check the database.",
    ),
    "fact_sheet_waited": LogEvent(
        "info",
        what="A new fact sheet of the {workspace} project was not ready in time for an agent.",
        why="It is being made, or the connected services are still read after a start. The agent is given "
        "the last one, which says how old it is, or is told that there is none.",
    ),
    "fact_sheet_late": LogEvent(
        "warning",
        what="The fact sheet of the {workspace} project could not be handed to an agent's task ({kind}).",
        why="It took too long, or something unexpected went wrong. The task goes on without it.",
        next="If it repeats, look for fact_sheet_failed or fact_sheet_crashed before it.",
    ),
    "fact_sheet_failed": LogEvent(
        "warning",
        what="The {workspace} project's fact sheet could not be made or read in full: {said}",
        explains="code",
        next="It is tried again, each time after a longer wait. The last sheet stays, with the time it was "
        "made.",
    ),
    "fact_sheet_source_unread": LogEvent(
        "warning",
        what="One source of the {workspace} project's fact sheet could not be read: {said}",
        explains="code",
        next="The sheet says that this part is not known. It is read again with the next sheet.",
    ),
    "fact_sheet_code_unread": LogEvent(
        "warning",
        what="What changed in the {workspace} project's code could not be read for its fact sheet: {said}",
        explains="code",
        vendor="source",
        next="The sheet says so. It is tried again in 15 minutes: the next good read starts from the last "
        "commit that was checked.",
    ),
    "fact_sheet_crashed": LogEvent(
        "warning",
        what="The {workspace} project's fact sheet could not be made.",
        why="It stopped with an unexpected {kind} error.",
        next="The other projects' sheets are made as usual, and this one is tried again, each time after a "
        "longer wait. If it keeps happening, tell Claude.",
    ),
    "fact_sheet_job_failed": LogEvent(
        "warning",
        what="The fact sheet job could not finish this look.",
        why="It stopped with an unexpected {kind} error.",
        next="It looks again in a few minutes. If it keeps happening, tell Claude.",
    ),
    "fact_sheet_row_odd": LogEvent(
        "warning",
        what="The job card of the role {role} asks for a fact sheet in words we do not know ({count} odd).",
        why='Its "Fact sheet" row is misspelt, or names a part that does not exist.',
        next="Write the row as | **Fact sheet** | changes, health | with any of: changes, health, numbers, "
        "connected, open, all, none, public. Until then the role gets what its tools are about.",
    ),
    "fact_sheet_kept": LogEvent(
        "info",
        what="Kept what was read earlier of the {workspace} project's code on its new fact sheet.",
        why="The code could not be read as well just now. The sheet says so; everything else on it is new.",
        next="It is tried again in 15 minutes.",
    ),
    "fact_sheets_not_cleaned": LogEvent(
        "warning",
        what="Old fact sheets of archived projects could not be removed: {said}",
        explains="code",
        next="It is tried again with the next look, in a few minutes.",
    ),
    "fact_sheets_removed": LogEvent(
        "info",
        what="Removed {count} old fact sheets of the {workspace} project.",
        why="Fact sheets are kept for 90 days, and of those only used for tasks a person gave, three a day.",
    ),
    "summary_saved": LogEvent(
        "info",
        what="Saved today's summary for the {workspace} workspace.",
        why="The morning job ran, or the Chairman asked for today's summaries again.",
    ),
    "summary_failed": LogEvent(
        "warning",
        what="Could not make today's summary for the {workspace} workspace: {said}",
        explains="code",
    ),
    "summaries_made": LogEvent(
        "info",
        what="Made {entries} workspace summaries for today ({failing} could not be made).",
        why="It was past the gathering time in the Chairman's time zone, or he asked for them again.",
    ),
    "briefing_sent": LogEvent(
        "info",
        what="The Board's morning briefing was sent to the Chairman's phone.",
        why="It was past the briefing time in the Chairman's time zone and today's had not gone yet.",
    ),
    "briefing_not_sent": LogEvent(
        "warning",
        what="The Board's morning briefing could not be sent: {said}",
        explains="code",
    ),
    "tenant_settings_unread": LogEvent(
        "warning",
        what="The settings could not be read, so the morning job keeps the time zone and times it last knew.",
        explains="code",
    ),
    "briefing_zone_unknown": LogEvent(
        "warning",
        what="The saved time zone is not one this computer knows, so the briefing uses Asia/Dubai for now.",
        why="The computer's time zone list is older or newer than the one the settings were saved with.",
        next="Pick the time zone again in Customize, Settings, or update Agent Zaaheen.",
    ),
    "briefing_job_failed": LogEvent(
        "warning",
        what="The morning summaries job could not finish this check.",
        why="It stopped with an unexpected {kind} error.",
        next=f"It checks again in a minute. {_SEE_DASHBOARD}",
    ),
    # ---- revenue sync
    "revenue_synced": LogEvent(
        "info",
        what="Revenue was synced: {subscriptions} subscriptions, {payments} payments, {refunds} refunds.",
        why="The scheduled sync ran.",
    ),
    "revenue_sync_failed": LogEvent(
        "warning",
        what="The revenue sync stopped while trying to {stage}: {said}",
        explains="reason_code",
        vendor="source",
    ),
    "revenue_sync_crashed": LogEvent(
        "error",
        what="The revenue sync from {source} crashed while trying to {stage}.",
        explains="reason_code",
        vendor="source",
    ),
    # ---- uptime
    "uptime_round_done": LogEvent(
        "info",
        what="An uptime round checked {checked} addresses: {failing} not up, {changes} changes to report.",
        why="The uptime check runs every 5 minutes.",
    ),
    "uptime_state_unreadable": LogEvent(
        "warning",
        what="The list of addresses already reported down could not be read ({kind}); starting without it.",
        why='It is kept so a restart does not repeat a "down" alert; without it, an address still down '
        "may be reported to the phone once more.",
        next="Nothing to do: the file is written again after the next uptime round.",
    ),
    "uptime_state_not_saved": LogEvent(
        "warning",
        what="The list of addresses already reported down could not be saved ({kind}).",
        why='It is kept so a restart does not repeat a "down" alert; after the next restart one may repeat.',
        next="Check that the log folder can be written to.",
    ),
    "uptime_round_failed": LogEvent(
        "warning",
        what="One round of uptime re-checks could not run.",
        why="It stopped with an unexpected {kind} error.",
        next=f"The next round runs in 5 minutes. {_SEE_DASHBOARD}",
    ),
    "connector_slowed": LogEvent(
        "warning",
        what="Asked too often for {project}, {source} said to slow down: nothing more is read there for "
        "{delay_s} seconds.",
        why="Its limit counts every reader of the same account, not only ours. The pause grows each time it "
        "says so again.",
        next="Nothing to do if it passes. If it goes on, see what else reads that account.",
    ),
    "connector_state_unread": LogEvent(
        "info",
        what="The state of {project} at {source} could not be read this time ({kind}).",
        why="Only the state is read between full reads; one that fails is read again in a minute, and only "
        "failed full reads count as not readable.",
    ),
    "briefing_refused": LogEvent(
        "warning",
        what="This morning's briefing could not be sent as it is, so the phone was told to read it on the "
        "dashboard. {said}",
        explains="code",
        why="The push client refuses a message that is too long or holds something that must not leave. "
        "Trying the same one again all day would never help.",
        next="Read the briefing on the dashboard; if it happens again, report it with the code.",
    ),
    "backend_changed": LogEvent(
        "info",
        what="The {source} backend of {project} changed: its newest reads say it is {status}.",
        why="They were compared with how it last stood. Whether the owner's phone was told is its own line.",
    ),
    "backend_told": LogEvent(
        "info",
        what="The owner's phone was told that the {source} backend of {project} is {status}.",
        why="The push service took the message, and that is written down at once: nothing more is sent while "
        "it stays that way. Only a stop in the moment between the two can repeat it.",
    ),
    "backend_not_told": LogEvent(
        "warning",
        what="An alert about {count} backend(s) did not reach the owner's phone; the next try is in "
        "{delay_s} seconds. {said}",
        explains="code",
        why="It is kept as not told, so it is tried again, each time a little later, for as long as it is "
        "news.",
        next="If it goes on, check the phone alerts' topic on the Customize page.",
    ),
    "backend_unjudged": LogEvent(
        "warning",
        what="The {source} backend of {project} could not be looked at this time.",
        why="It stopped with an unexpected {kind} error. The other projects were looked at as usual.",
        next="The next look follows within a minute. " + _SEE_DASHBOARD,
    ),
    "backend_look_failed": LogEvent(
        "warning",
        what="One look at the projects' backends could not run.",
        why="It stopped with an unexpected {kind} error, so a paused backend could go unnoticed meanwhile.",
        next="The next look is in a minute. " + _SEE_DASHBOARD,
    ),
    "backend_state_unreadable": LogEvent(
        "warning",
        what="How each project's backend last stood could not be read ({kind}); starting without it.",
        why="It is kept so a restart does not repeat an alert; without it, a backend still paused or broken "
        "may be reported to the phone once more.",
        next="Nothing to do: the file is written again after the next look.",
    ),
    "backend_state_not_saved": LogEvent(
        "warning",
        what="How each project's backend stands could not be saved ({kind}).",
        why="It is kept so a restart does not repeat an alert; after the next restart one may repeat.",
        next="Check that the log folder can be written to.",
    ),
    "reread_done": LogEvent(
        "info",
        what="Read {source} again: {failing} projects could not be read.",
        why="Paddle, Stripe and GitHub are read again every hour and Supabase every few minutes, so their "
        "cards never go out of date.",
    ),
    "reread_failed": LogEvent(
        "warning",
        what="Could not read {source} again, so its cards keep the last read: {said}",
        explains="code",
        vendor="source",
    ),
    "reread_crashed": LogEvent(
        "warning",
        what="Could not read {source} again, so its cards keep the last read.",
        why="It stopped with an unexpected {kind} error.",
        next="The next try is in an hour; the cards turn grey if the read gets too old.",
    ),
    "monitoring_agents_unreadable": LogEvent(
        "warning",
        what="Could not read {project}'s agents, so its Monitoring agent was not woken this round.",
        why="The database refused the read ({code}).",
        next=f"The next round is in 5 minutes. {_SEE_DASHBOARD}",
    ),
    "healthchecks_read_done": LogEvent(
        "info",
        what="Read {checks} Healthchecks checks for the Monitoring agents.",
        why="Monitoring reads Healthchecks in each 5-minute round that has an agent to wake.",
    ),
    "healthchecks_read_failed": LogEvent(
        "warning",
        what="Could not read Healthchecks, so Monitoring keeps the last read.",
        why="The read was refused or did not answer ({code}).",
        next="The next round tries again in 5 minutes; after 15 minutes without a read, "
        "Monitoring writes that Healthchecks could not be read. Healthchecks still alerts the phone itself.",
    ),
    "availability_read_done": LogEvent(
        "info",
        what="Read {count} hourly uptime counts from the external checker for the SLO numbers.",
        why="The SLO numbers are worked out from the checker's counts, read at most once an hour.",
    ),
    "availability_read_failed": LogEvent(
        "warning",
        what="Could not read the external checker's uptime counts, so the SLO numbers keep the last read.",
        why="The read was refused or did not answer ({code}).",
        next="It is tried again the next time the SLO numbers are asked for; after 2 hours without a read "
        "they are shown as unknown, never as fine.",
    ),
    "expiry_read_done": LogEvent(
        "info",
        what="Read the end dates of {checks} {kind} names for Monitoring ({unread} could not be read).",
        why="Monitoring reads certificate dates every 6 hours and domain dates once a day.",
    ),
    "expiry_read_failed": LogEvent(
        "warning",
        what="Could not read the {kind} end dates, so Monitoring keeps the last read.",
        why="It stopped with an unexpected {code} problem.",
        next="It tries again in the next 5-minute round; Monitoring says when the dates are too old.",
    ),
    # ---- the knowledge bank (ADR-037, F12): counts and names, never a document's words
    "knowledge_synced": LogEvent(
        "info",
        what="Read {workspace}'s product documents: {entries} listed files found, {changes} read again "
        "({count} passages kept, {meant} with their meaning), {removed} no longer listed removed.",
        why="The knowledge bank re-reads each project's listed documents at start and every 6 hours; "
        "a file is read again only when it changed.",
    ),
    "knowledge_missing": LogEvent(
        "warning",
        what="Some files in {workspace}'s knowledge list ({entries}) were not found on its main branch.",
        why="They were renamed, deleted, are not a kind of document we read, or are too big.",
        next="Check projects/knowledge.yaml against the repository and correct the paths.",
    ),
    "knowledge_sync_failed": LogEvent(
        "warning",
        what="Could not read {workspace}'s product documents ({code}).",
        explains="code",
    ),
    "knowledge_sync_crashed": LogEvent(
        "error",
        what="Reading {workspace}'s product documents stopped with an unexpected {kind} error.",
        why="Something in our own code went wrong; the other projects were still read.",
        next="Read the lines just before this one; the next round is in 6 hours or at the next start.",
    ),
    # ---- the knowledge bank's scored test set (tools.knowledge_check): counts only, never a question
    "knowledge_check_scored": LogEvent(
        "info",
        what="The knowledge test set passed {count} of {checked} scored questions, searched by {how} on the "
        "{source} database.",
        why="Someone ran tools.knowledge_check to see whether the chat's document search finds the right "
        "passages; it only searches and writes nothing.",
    ),
    "knowledge_check_not_run": LogEvent(
        "warning",
        what="The knowledge test set did not run: {reason}.",
        why="The check needs the bundle's database secret, which only the app container has.",
        next="Run it inside the app container: sudo docker exec agentzaaheen-app-1 python -m "
        "tools.knowledge_check --server --min N.",
    ),
    # ---- which GitHub key a read uses (G25): which kind of key, never the key
    "github_key_chosen": LogEvent(
        "info",
        what="GitHub is read for {workspace} ({use}) with {source}.",
        why="A GitHub connection made for a project on Customize, Connectors is used first; the key given "
        "at start only serves projects without one. This is said once, and again if it changes.",
    ),
    "github_not_connected": LogEvent(
        "info",
        what="GitHub was not read for {workspace} ({use}): GitHub is not connected for it.",
        why="It has no working GitHub connection in the vault and no key was given at start.",
        next="Connect GitHub for {workspace} on Customize, Connectors to load its product documents, what it "
        "is built with, the scout and its failed build logs; they are read from then on with no restart.",
    ),
    "github_saved_key_found": LogEvent(
        "info",
        what="A GitHub key already on this server covers {workspace}'s repository: {source}.",
        why="The owner is connecting GitHub for {workspace} without pasting a key; only a key that lists "
        "the repository saved for it is used, and only after Windows Hello signs and the key proves "
        "read-only.",
    ),
    "github_vault_unread": LogEvent(
        "warning",
        what="Could not open the GitHub connection of {workspace} from the vault ({use}, {code}).",
        why="The database or the vault did not answer, or the key could not be opened; the key given at "
        "start is used if there is one.",
        next="Nothing to do unless it keeps happening; check the database is running and the vault master "
        "key is the one the key was sealed with.",
    ),
    "knowledge_search_failed": LogEvent(
        "warning",
        what="The chat could not search {workspace}'s product documents ({code}).",
        why="The laptop database did not answer; the chat answered from the dashboard's numbers only.",
        next="Check the laptop database is running.",
    ),
    # ---- each project's brief for its model agents (--briefs): its workspace and length, never its words
    "project_brief_loaded": LogEvent(
        "info",
        what="Read {workspace}'s project brief ({chars} characters); its agents read it before each task.",
        why="An agent of {workspace} was asked to work a task and the brief was new or had changed.",
    ),
    "project_brief_trimmed": LogEvent(
        "warning",
        what="The project brief of {workspace} is {chars} characters, more than the 4,000 allowed, so its "
        "agents get only the first 4,000.",
        why="A brief says briefly what the project is; longer documents belong in the knowledge bank.",
        next="Shorten {workspace}.md in the briefs folder; the next task reads it again.",
    ),
    "project_brief_unusable": LogEvent(
        "warning",
        what="The project brief of {workspace} was not used ({code}), so its agents work without it.",
        why="The file could not be read, is not plain text, or holds something that looks like a key, "
        "token or password.",
        next="Check {workspace}.md in the briefs folder is plain text with no secrets in it.",
    ),
    "project_brief_missing": LogEvent(
        "info",
        what="The {workspace} project has no project brief, so its agents work without one.",
        why="There is no {workspace}.md in the briefs folder (--briefs); this is said once.",
        next="Write a short brief (what the project is, who it is for) to help its agents.",
    ),
    # ---- our own documents, for the Board's chat only (F12 slice 2): counts, never a document's words
    "company_docs_synced": LogEvent(
        "info",
        what="Read our own documents for the Board's chat: {entries} files kept, {changes} read again "
        "({count} passages kept, {meant} with their meaning), {removed} no longer listed removed.",
        why="The knowledge bank re-reads the files in projects/company-knowledge.yaml at start and every "
        "15 minutes; a file is read again only when it changed.",
    ),
    "company_docs_missing": LogEvent(
        "warning",
        what="Some of our own listed documents ({entries}) could not be used.",
        why="They are missing, empty folders, links, too big, not a kind of document we read, outside "
        "this repository's folder, or over the 200-file limit.",
        next="Check projects/company-knowledge.yaml against the docs folder and correct the paths.",
    ),
    "company_docs_secret": LogEvent(
        "warning",
        what="Some of our own documents ({entries}) were not kept: they hold something that looks like a "
        "key, token or password.",
        why="Secrets never go into the knowledge bank; any earlier copy of those files was removed.",
        next="Take the secret out of the document (keys belong in the vault); it is read on the next round.",
    ),
    "company_docs_failed": LogEvent(
        "warning",
        what="Could not read our own documents into the Board's knowledge ({code}).",
        explains="code",
    ),
    "company_docs_crashed": LogEvent(
        "error",
        what="Reading our own documents stopped with an unexpected {kind} error.",
        why="Something in our own code went wrong; the Board's chat still answers from the cards.",
        next="Read the lines just before this one; the next round is in 15 minutes or at the next start.",
    ),
    "company_docs_search_failed": LogEvent(
        "warning",
        what="The Board's chat could not search our own documents ({code}).",
        why="The laptop database did not answer; the chat answered from the dashboard's numbers only.",
        next="Check the laptop database is running.",
    ),
    # ---- meaning search (F12 slice 3): counts and codes, never a document's words or its numbers
    "meaning_read": LogEvent(
        "info",
        what="Worked out the meaning of {count} document passages in {duration_ms} ms.",
        why="A document was new or changed, or not yet read for meaning; meaning search finds passages "
        "that mean what a question means, even in other words.",
    ),
    "meaning_unavailable": LogEvent(
        "warning",
        what="Could not work out the meaning of the {kind} ({code}), so search used words only.",
        next="Check the meaning model's host is running and reachable (Test it on the Customize page's "
        "Models panel); documents read without meaning are read again on the next round.",
        explains="code",
    ),
    "meaning_wrong_shape": LogEvent(
        "warning",
        what="The meaning model's answer for the {kind} was not usable ({count} meanings), so search "
        "used words only.",
        why="It gave the wrong number or size of meanings: a different model may be answering on its host.",
        next="Test the meaning host on the Customize page's Models panel: the test reads the size its model "
        "gives now, and the documents are read again for the new size.",
    ),
    "meaning_no_size": LogEvent(
        "warning",
        what="Meaning search is off: the meaning host {host} has not been tested, so its size is not known.",
        why="Meanings are kept with their model and size, and only the same model and size are ever "
        "compared; a host never tested has no size yet.",
        next="Test the meaning host on the Customize page's Models panel, then start the dashboard again.",
    ),
    # ---- re-reading documents for meaning after the meaning model changed (ADR-046 slice 5): counts only
    "reembed_started": LogEvent(
        "info",
        what="Started re-reading documents for meaning: {count} of {entries} passages need the new model's "
        "meaning.",
        why="The meaning model or its size changed, and meanings from two models are never compared; "
        "until it is done, search uses words plus the passages already read again.",
    ),
    "reembed_progress": LogEvent(
        "info",
        what="Re-read {count} passages for meaning this round ({checked} of {entries} done).",
        why="Documents are read again a few at a time, so the meaning host is never flooded.",
    ),
    "reembed_finished": LogEvent(
        "info",
        what="Finished re-reading documents for meaning: all {entries} passages have the new model's "
        "meaning.",
        why="Meaning search now finds every passage again.",
    ),
    "reembed_stopped": LogEvent(
        "warning",
        what="Stopped re-reading documents for meaning ({checked} of {entries} done): {reason}.",
        why="Re-reading stops at the first problem instead of asking again and again; search still uses "
        "words plus the passages already read again.",
        next="It tries again in {delay_s} seconds; if it keeps stopping, Test the meaning host on the "
        "Customize page's Models panel.",
    ),
    "meaning_documents_closed": LogEvent(
        "info",
        what="Documents were not sent to the meaning host to be read for meaning: it may not have them "
        "right now, so they are found by their words.",
        why="Documents go only to a host that may have them (ADR-046): a private host whose test passed "
        "within 7 days.",
        next="Test the meaning host again, or ask the owner to mark it private, on the Customize page's "
        "Models panel.",
    ),
    "monitoring_round_failed": LogEvent(
        "warning",
        what="One round of the Monitoring agents could not run.",
        why="It stopped with an unexpected {kind} error.",
        next="The next round runs in 5 minutes; phone alerts for downtime do not depend on it. "
        + _SEE_DASHBOARD,
    ),
    # ---- connecting a connector from the dashboard (F21): connector ids, project slugs, probe kinds,
    # http statuses, vendor and reason codes and counts; never the key, any hash of it, or a vendor's words
    "connector_saved_key_used": LogEvent(
        "info",
        what="Connecting {source} to {project} with the key saved on this server was started by {actor}.",
        why="The owner chose the key already on this server (on the Customize page, or by adding a project "
        "with a repository) and confirmed with Windows Hello; the "
        "server read the key itself (it never went through the browser), and it now runs the same read "
        "and write probes as a pasted key.",
        next="Nothing to do; the next lines say whether the key passed and was connected.",
    ),
    "connector_saved_key_unchecked": LogEvent(
        "warning",
        what="Could not tell whether a {source} key saved on this server fits {project} ({code}).",
        why="The service or the database did not answer, so no saved key was offered or used; nothing was "
        "changed.",
        next="Try again in a few minutes, or connect {source} for {project} with a pasted key.",
    ),
    "connector_connect_started": LogEvent(
        "info",
        what="Connecting {source} to {project} was started by {actor}.",
        why="A Connect request came from the Customize page; the key's shape was checked and its read and "
        "write probes run next, and nothing is stored until both give the safe answer.",
    ),
    "connector_probe_passed": LogEvent(
        "info",
        what="The {kind} probe for {source} on {project} gave the safe answer (http {status}, {verdict}).",
        why="A key is connected only if its read probe answers and its write probe is refused; this one of "
        "the two did what a read-only key does.",
    ),
    "connector_probe_refused": LogEvent(
        "warning",
        what="The key for {source} on {project} was not connected ({reason}): the {kind} probe answered "
        "http {status} ({code}).",
        why="A key is connected only if it can read and is refused when it tries to change something; this "
        "one was not proven read-only, so it was not stored.",
        next="Make a read-only key with only the permissions the Connect guide lists, then connect again.",
    ),
    "connections_decided": LogEvent(
        "info",
        what="A {action} of {source} on {project} by {actor} ended as {verdict}.",
        why="Every connect, key change, disconnect and removal is checked (who asked, how many tries in 10 "
        "minutes, the key's shape, the settings, Windows Hello, the probes) and written to the audit log, "
        "refusals included; a refused one stores nothing.",
    ),
    "connector_write_went_through": LogEvent(
        "error",
        what="The key for {source} on {project} was able to create something when its write probe ran "
        "(http {status}), so it was not stored.",
        why="The write probe leaves out a required field, so a read-only key is refused; this key got a "
        "success answer, so it can change things and the service may now hold a new empty item.",
        next="Check the service for anything new and delete it, delete this key there, and make a read-only "
        "key with only the permissions the Connect guide lists.",
    ),
    "connector_write_unverified": LogEvent(
        "warning",
        what="The key for {source} on {project} can read; that it cannot change things was not tested.",
        why="This service checks a request's content before its permissions, so no harmless write can "
        "be tried; the owner confirmed they made the key with only the read permissions listed.",
        next="Nothing now. If in doubt, open the key at the service and check it has only read permissions.",
    ),
    "connector_connected": LogEvent(
        "info",
        what="The key for {source} on {project} was sealed in the vault and the connector connected by "
        "{actor}.",
        why="It passed both probes: it could read, and it was refused when it tried to change something. Its "
        "cards turn live once its first read works.",
    ),
    "connector_connected_keyless": LogEvent(
        "info",
        what="The {source} connector was connected to {project} by {actor} with no key, so nothing was "
        "stored in the vault.",
        why="This service needs no key; it only asks the public addresses in its settings whether they "
        "answer. The owner confirmed those settings with Windows Hello, and every address was checked to be "
        "public.",
    ),
    "shared_items_sorted": LogEvent(
        "info",
        what="The {source} account was shared out: {checks} of its items belong to {project}, and {count} "
        "belong to no project yet.",
        why="One {source} account holds items for several projects; each is matched to its project by the "
        "owner's choice, then a tag, then a name. Written when the number with no project changes.",
        next="If any belong to no project, choose their project on Customize, Connectors (Home lists them "
        "under Action required).",
    ),
    "assignments_store_failed": LogEvent(
        "warning",
        what="The items that belong to no project could not be read or saved ({code}).",
        why="The database did not answer.",
        next="Check the database is running, then open Customize, Connectors again.",
    ),
    "assignment_decided": LogEvent(
        "info",
        what="Saying which project a {source} item belongs to ended as {verdict}.",
        why="The owner chose it on the Customize page, confirmed with their own passkey; the audit log keeps "
        "the same decision.",
    ),
    "connector_live": LogEvent(
        "info",
        what="The {source} connector is live for {project}: its first read worked and its cards show "
        "real numbers.",
        why="Its key passed both probes and was sealed in the vault; it is read again on its own schedule.",
    ),
    "connector_rotated": LogEvent(
        "info",
        what="The key for {source} on {project} was replaced by {actor}.",
        why="The new key passed both probes and was sealed in the vault; the old one was deleted from it.",
    ),
    "connector_disconnected": LogEvent(
        "info",
        what="The {source} connector was disconnected from {project} by {actor}.",
        why="It was asked for on the Customize page; its key was deleted from the vault and its cards say "
        "Not connected again (its settings are kept for a later Connect).",
    ),
    "connector_removed": LogEvent(
        "info",
        what="The {source} connector was removed from {project} by {actor}, with its settings.",
        why="It was asked for on the Customize page; its key and settings were deleted, and only the audit "
        "log remembers it was connected.",
    ),
    "connector_recheck_failed": LogEvent(
        "warning",
        what="The daily check of the key for {source} on {project} could not finish: the {kind} probe "
        "answered http {status} ({code}).",
        why="The service did not answer as a read-only key expects, so it could not be proven still "
        "read-only today; the cards keep their last read until the next check.",
        next="Nothing to do unless it keeps happening; then check the service's status page and the key.",
    ),
    "connector_now_writes": LogEvent(
        "error",
        what="The key for {source} on {project} can now change things, so reading with it was stopped.",
        why="The daily check found the service no longer refuses it a change (http {status}): someone gave "
        "the key more permissions after it was connected.",
        next="Make a new read-only key at the service, delete this one there, and connect again on the "
        "Customize page.",
    ),
    "connector_read_failed": LogEvent(
        "warning",
        what="Could not read {source} for {project} (try {attempt} in a row), so its card keeps the last "
        "good read: {said}",
        explains="code",
        vendor="source",
    ),
    "connector_read_crashed": LogEvent(
        "warning",
        what="Could not read {source} for {project} (try {attempt} in a row), so its card keeps the last "
        "good read.",
        why="The read stopped with an unexpected {kind} error.",
        next="Nothing to do unless it keeps happening; the card turns grey if its read gets too old.",
    ),
    "connector_failing": LogEvent(
        "warning",
        what="The {source} connector for {project} is marked failing: {attempt} reads in a row did not work.",
        why="Its key, its settings or the service itself stopped answering; it is still read on schedule and "
        "turns live again by itself once a read works.",
        next="Check the service's status page and that the key still exists there; if it was deleted, "
        "connect a new one on the Customize page.",
    ),
    "connector_reading_again": LogEvent(
        "info",
        what="The {source} connector for {project} reads again, so it is live again.",
        why="A read worked after it had been marked failing; its card shows real numbers again.",
    ),
    "connector_not_installed": LogEvent(
        "warning",
        what="The {source} connector is connected to {project} but is not installed here, so it is not read.",
        why="The connection was saved, but this server has no {source} connector that can be connected.",
        next="Install or update the connector, or disconnect it on the Customize page.",
    ),
    "connector_manager_failed": LogEvent(
        "warning",
        what="The connector reader could not {stage}.",
        why="It stopped with an unexpected {kind} error; the readers keep going and it tries again next "
        "time.",
        next="Nothing to do unless it keeps happening; then check that the database is up.",
    ),
    # ---- the dashboard's background jobs that need the laptop database (8 Dec 2026)
    "dashboard_job_waiting": LogEvent(
        "warning",
        what="The {job} has not started yet: the laptop database did not answer ({code}).",
        why="The database may still be starting; the job tries again on its own, first in {delay_s} "
        "seconds and then every few minutes, and says when it starts.",
        next="Nothing to do if it starts within a few minutes; otherwise check the laptop database is "
        "running (uv run python -m tools.laptop_db status).",
    ),
    "dashboard_job_started": LogEvent(
        "info",
        what="The {job} started (try {attempt}).",
        why="It needs the laptop database, and the database answered.",
    ),
    "connector_import_started": LogEvent(
        "info",
        what="Importing {count} connector keys from the {kind} into the vault was started by {actor}.",
        why="Keys kept outside the vault move into it once; each must pass the same read and write probes as "
        "a pasted key.",
    ),
    "connector_imported": LogEvent(
        "info",
        what="The {source} key for {project} was imported into the vault.",
        why="It passed both probes, so it was sealed in the vault; the old place it was kept is no longer "
        "read.",
    ),
    "connector_import_refused": LogEvent(
        "warning",
        what="The {source} key for {project} was not imported ({reason}); the probe that decided it: {kind}, "
        "http {status} ({code}).",
        why="An imported key must pass the same proof as a pasted one: the right shape and settings, then it "
        "must read and be refused a change (a probe of 'not run' means it failed before anything was sent).",
        next="Make a read-only key with the permissions the Connect guide lists and connect it on the "
        "Customize page.",
    ),
    # ---- connected mailboxes (ADR-045 slice E1): counts, codes and slugs only, never an address or words
    "email_oauth_started": LogEvent(
        "info",
        what="A sign-in to connect {source} to {project} was started by {actor}; it must come back within 10 "
        "minutes.",
        why="The person confirmed their own OAuth client with Windows Hello; their browser now goes to the "
        "provider to allow read-only access, and nothing is stored until it comes back and is proven.",
    ),
    "email_oauth_refused": LogEvent(
        "warning",
        what="Connecting {source} to {project} was refused ({reason}, {code}); nothing was stored.",
        why="A mailbox is connected only by an admin or the owner with their passkey, through a sign-in this "
        "page started, whose grant holds exactly the read-only scope and whose mailbox can be read.",
        next="Read the reason on the Connectors tab, fix what it says, then start Connect again.",
    ),
    "email_scope_refused": LogEvent(
        "warning",
        what="The {source} grant for {project} was refused at {stage} ({reason}): its scopes were not "
        "exactly the read-only ones asked for.",
        why="A mailbox reader may hold only its read-only scope, checked at connect and at every token "
        "refresh; a wider grant could send or change mail, so it is not kept and is revoked at the provider, "
        "and a narrower one cannot read, so the mailbox needs reconnecting.",
        next="Keep only the read-only scopes on your own OAuth app (Gmail: gmail.readonly in Google Cloud; "
        "Outlook: Mail.Read, User.Read and offline_access in Microsoft Entra), then connect again on the "
        "Connectors tab.",
    ),
    "email_token_revoked": LogEvent(
        "info",
        what="The {source} access for {project} was cancelled at the provider ({verdict}).",
        why="Access is cancelled when a mailbox is disconnected or a grant is refused, so nothing is left "
        "behind that could still read; 'not_revoked' means the provider did not confirm it.",
    ),
    "email_connected": LogEvent(
        "info",
        what="The {source} mailbox was connected to {project} by {actor}; its tokens were sealed in the "
        "vault.",
        why="Its grant held exactly the read-only scope and its mailbox could be read. Its emails are read "
        "by code every few minutes and only counts are shown.",
    ),
    "email_disconnected": LogEvent(
        "info",
        what="The {source} mailbox of {project} was {verdict} by {actor}; its vault slots (and its sender's, "
        "if any) were deleted.",
        why="Disconnecting or removing needs no passkey because it only takes access away; the grant was "
        "also revoked at the provider where possible, and a sender stops with its reader.",
    ),
    # ---- sending an approved reply (ADR-SEC-002, ADR-045 E5): codes and references, never addresses or words
    "email_sender_started": LogEvent(
        "info",
        what="A sign-in to add a sender to the {source} mailbox of {project} was started by {actor}; it must "
        "come back within 10 minutes.",
        why="The person confirmed adding a sender with their own passkey; nothing is kept until the grant "
        "comes back holding exactly the send scopes, for the same mailbox.",
    ),
    "email_sender_connected": LogEvent(
        "info",
        what="A sender was added to the {source} mailbox of {project} by {actor}; its token was sealed in "
        "the vault.",
        why="Its grant held exactly the send scopes and its address is the mailbox's own. A reply still "
        "leaves only when an owner or admin approves that exact email with their passkey.",
    ),
    "email_sender_disconnected": LogEvent(
        "info",
        what="The sender of the {source} mailbox of {project} was disconnected by {actor}; its token was "
        "deleted.",
        why="Disconnecting a sender needs no passkey and stops sending at once; reading goes on.",
    ),
    "email_sender_revoke": LogEvent(
        "info",
        what="The sender of the {source} mailbox of {project} is being disconnected; taking its access "
        "away at the provider came to {code}.",
        why="A sender with its own Google app is revoked at Google so nothing is left behind; Microsoft has "
        "no such call for an app, and a sender on the reader's app is kept at the provider so reading goes "
        "on. Whatever this says, its token is deleted here.",
        next="If it is not 'revoked', the person removes the app's access in their Google or Microsoft "
        "account (the page says where).",
    ),
    "email_sender_stopped": LogEvent(
        "warning",
        what="The sender of the {source} mailbox was stopped ({verdict}, {code}).",
        why="A sender may hold only its send scopes, checked daily and before each send; a wider grant is "
        "stopped at once and its token deleted, a narrower or refused one cannot send.",
        next="Add the sender again on the Connectors tab, allowing only sending.",
    ),
    "email_sender_checked": LogEvent(
        "info",
        what="The sender of the {source} mailbox passed its daily check ({verdict}).",
        why="Each sender's grant is checked daily: a fresh token whose scopes are exactly the send ones.",
    ),
    "email_send_refused": LogEvent(
        "info",
        what="A reply was not sent ({code}); the step was {actor}'s.",
        why="Every rule runs again before a reply leaves (who may approve, the switches, the recipient, the "
        "leak check with the current names, the caps, the connections and the thread); the first that fails "
        "is the answer and nothing is sent.",
        next="Read the reason on the drafts page.",
    ),
    "email_send_approved": LogEvent(
        "info",
        what="A reply from the {source} mailbox was approved by {actor} with a passkey; it is sent once.",
        why="One passkey touch signs exactly one email (recipient, subject, body and thread); it is sent at "
        "most once and never retried by itself.",
    ),
    "email_send_ended": LogEvent(
        "info",
        what="An approved reply from the {source} mailbox ended as {outcome} ({code}; reached: {reason}).",
        why="A reply is sent once: sent, failed (nothing left, or the provider refused it), or maybe (it "
        "left and no clear answer came back), which the mailbox reader settles by looking in the thread.",
    ),
    "email_send_settled": LogEvent(
        "info",
        what="A reply from the {source} mailbox that may have been sent was settled as {outcome}.",
        why="The mailbox reader looks for our reply in the conversation after a send that got no clear "
        "answer; found means sent, not found means failed.",
    ),
    # ---- publishing an accepted result as a GitHub pull request (ADR-SEC-024): ids and codes, never a title
    "publisher_connected": LogEvent(
        "info",
        what="GitHub publishing was connected for workspace {workspace} by {actor} (default branch: "
        "{verdict}).",
        why="The owner signed exactly this repository, folder and key with their passkey, and GitHub "
        "showed the key can write contents and pull requests there and nothing else we could test.",
    ),
    "publisher_changed": LogEvent(
        "info",
        what="GitHub publishing for workspace {workspace} was changed by {actor} ({action}).",
        why="Changing the folder needs the owner's passkey; disconnecting needs none, as it deletes the key.",
    ),
    "publisher_refused": LogEvent(
        "info",
        what="A change to GitHub publishing for workspace {workspace} by {actor} was refused ({action}, "
        "{code}).",
        why="Only the owner connects it, with their passkey, and only a key GitHub shows to be right for it.",
        next="Read the reason under Customize, Project connections, GitHub publishing.",
    ),
    "publish_refused": LogEvent(
        "info",
        what="A result of workspace {workspace} was not published ({code}); the step was {actor}'s.",
        why="Every rule runs again before anything leaves (who may, what, the brakes, the file, the leak "
        "check with today's names, the repository, the passkey); the first that fails is the answer.",
        next="Read the reason beside the result on the Proposals tab.",
    ),
    "publish_approved": LogEvent(
        "info",
        what="A result of workspace {workspace} was approved for publishing by {actor} with a passkey; it "
        "is sent once.",
        why="One passkey touch signs exactly one file in one repository; it becomes one pull request and "
        "is never merged by Agent Zaaheen.",
    ),
    "publish_ended": LogEvent(
        "info",
        what="An approved publication of workspace {workspace} ended as {outcome} ({code}).",
        why="It is sent once: opened, failed (GitHub refused it or it never left), or maybe (it left and "
        "no clear answer came back), which is settled by looking for our own branch and pull request.",
    ),
    "publish_settled": LogEvent(
        "info",
        what="A publication of workspace {workspace} that was not clear was settled as {outcome} ({code}).",
        why="Agent Zaaheen looked at GitHub for its own branch and pull request; nothing was sent again.",
    ),
    "publish_opened_late": LogEvent(
        "warning",
        what="A pull request of workspace {workspace} was opened after {actor}'s publication had ended.",
        why="The send was held up, and meanwhile the publication was closed or settled.",
        next="Look at the pull request on GitHub, and close it there if it is not wanted.",
    ),
    "publish_closed": LogEvent(
        "info",
        what="An unclear publication of workspace {workspace} was closed by {actor} with a passkey.",
        why="GitHub could not tell how it ended, so a person looked there and closed it. Nothing was sent.",
    ),
    "publish_look_failed": LogEvent(
        "warning",
        what="The look for unclear publications failed for workspace {workspace} this time ({code}).",
        why="The database or the vault did not answer.",
        next="Nothing to do: it looks again within minutes. If it repeats, check the database is running.",
    ),
    "email_polled": LogEvent(
        "info",
        what="Polled the {source} mailbox of {project} in {duration_ms} ms: {count} new email(s); {skipped} "
        "could not be kept.",
        why="The mailbox reader polls each connected Inbox every few minutes and writes one line per mailbox "
        "per poll, quiet ones too, so a missing line means the reader stopped; an email that is gone, "
        "outside the Inbox or unreadable is skipped and counted.",
        next="Nothing to do. If these lines stop for a mailbox, look for email_poll_failed or "
        "email_reconnect_needed for it.",
    ),
    "email_poll_failed": LogEvent(
        "warning",
        what="Reading the {source} mailbox of {project} failed this round ({code}).",
        why="The provider did not answer or refused a read; nothing new was stored and the reader tries "
        "again in a few minutes.",
        next=_SEE_DASHBOARD,
    ),
    "email_refresh_refused": LogEvent(
        "warning",
        what="The provider refused to renew access to the {source} mailbox of {project} ({code}); {count} "
        "in a row.",
        why="Access was cancelled, the password changed, or a personal Gmail in Testing mode ran past its 7 "
        "days; after 3 in a row the connection stops and needs reconnecting.",
        next="If it keeps happening, connect the mailbox again on the Connectors tab.",
    ),
    "email_reconnect_needed": LogEvent(
        "error",
        what="The {source} mailbox of {project} needs reconnecting ({count} refused renewals in a row); "
        "reading stopped.",
        why="The provider no longer accepts the saved access, or it is missing, so no mail can be read.",
        next="Connect the mailbox again on the Connectors tab with the same OAuth client.",
    ),
    "email_token_not_rotated": LogEvent(
        "warning",
        what="Microsoft gave the {source} mailbox of {project} a new refresh token, but it was not kept; "
        "nothing was read this round.",
        why="Microsoft replaces the refresh token at every renewal and the new one goes into the vault in "
        "place of the old one; that is done only while the connection is live and the vault can seal. The "
        "old token still works, so the next round tries again.",
        next="If the connection was just disconnected, nothing is needed. Otherwise check that the vault's "
        "master key is set and see the Connectors tab.",
    ),
    "email_bodies_blanked": LogEvent(
        "info",
        what="The mailbox reader blanked {count} email body(ies) older than 30 days.",
        why="An email's words are kept 30 days from arrival, then only its subject and facts remain "
        "(ADR-045).",
    ),
    # ---- shared mailboxes of an Outlook connection (ADR-SEC-020): counts and codes, never an address
    "email_shared_polled": LogEvent(
        "info",
        what="Polled one shared mailbox of the {source} connection of {project} in {duration_ms} ms: {count} "
        "new email(s); {skipped} could not be kept.",
        why="The owner listed this shared mailbox to be read; it is read right after the connected mailbox, "
        "with the same token and its own place to go on from.",
        next="Nothing to do. The Email tab shows when each shared mailbox was last checked.",
    ),
    "email_shared_poll_failed": LogEvent(
        "warning",
        what="Reading one shared mailbox of the {source} connection of {project} failed this round ({code}).",
        why="Microsoft did not answer or refused the read (the signed-in account may have lost Full Access "
        "to it); the connected mailbox and the other shared ones were read as usual.",
        next="If it keeps failing, the Email tab says why: give the account Full Access again in Exchange, "
        "or remove the shared mailbox.",
    ),
    "email_shared_named": LogEvent(
        "info",
        what="Kept the display name of one shared mailbox of the {source} connection of {project}.",
        why="It had no name yet; Microsoft gave its own name for it, so the Email tab shows it beside the "
        "address. The name itself is never logged.",
        next="Nothing to do.",
    ),
    "email_shared_name_none": LogEvent(
        "info",
        what="No display name found yet for one shared mailbox of the {source} connection of {project}.",
        why="Microsoft gives a shared mailbox's name only on mail sent from it, and none was found in its "
        "own Sent Items or the signed-in account's; the Email tab shows its address alone.",
        next="Nothing to do: the name appears after the first reply from that mailbox (asked again in a few "
        "hours).",
    ),
    "email_shared_name_unread": LogEvent(
        "info",
        what="Could not read one shared mailbox's display name on the {source} connection ({code}).",
        why="Microsoft did not answer or refused that one read; the mailbox is read as usual and the Email "
        "tab shows its address alone.",
        next="Nothing to do: it is asked again in a few hours.",
    ),
    "email_shared_mailbox_changed": LogEvent(
        "info",
        what="A shared mailbox {stage} on the {source} connection by {actor} ended as {verdict}.",
        why="Only the owner, with their own passkey, adds or removes a shared mailbox to read; an add is "
        "proven first by one read of at most one message id. Every attempt is audited.",
        next="Nothing to do; a refusal's plain words were shown on the Email tab.",
    ),
    "email_poller_failed": LogEvent(
        "warning",
        what="The mailbox reader could not {stage} this round ({kind}).",
        why="Something unexpected went wrong; the reader carries on and tries again in a few minutes.",
        next=_SEE_DASHBOARD,
    ),
    # ---- email triage: the escalation ladder L0-L4 (ADR-045 E3); counts and codes, never an email's words
    "email_triaged": LogEvent(
        "info",
        what="Triage put {count} new email(s) of the {source} mailbox of {project} on the escalation ladder; "
        "{entries} escalated (L3 or L4); the model ({model}) failed or was unsure on {failing}; {skipped} "
        "left for the next poll.",
        why="After each poll, code rules and (only when it may read customer data) the customer's own "
        "private model give each email a class; the model can only raise a class, and anything unclear "
        "becomes L3. An email is left for the next poll when the model failed on it with tries left, or "
        "the round used its time.",
    ),
    "email_model_failed": LogEvent(
        "warning",
        what="The private model ({model}) gave no usable class for an email of the {source} mailbox of "
        "{project} ({kind}: {code}, try {attempt}); the email will be tried again at the next poll.",
        why="The model timed out, failed ('error', with its reason code or error name), was not allowed "
        "customer data right now ('closed'), or answered in a shape other than the expected one "
        "('bad_answer'); an email is never given a class from a failed answer.",
        next="Nothing to do if a later try works. If many emails time out, the model server is too busy "
        "or slow for this load; if many answers are 'bad_answer', the model needs checking.",
    ),
    "email_model_gave_up": LogEvent(
        "warning",
        what="The private model ({model}) gave no usable class for an email of the {source} mailbox of "
        "{project} ({kind}: {code}, try {attempt}); the email was kept as waiting for a person ({reason}).",
        why="A failed model can only raise a class: after its last try (or at once, when the rules already "
        "found the email severe) the email is kept at L3, or L4 when the rules said so.",
        next="Read the email on the Connectors tab. If many emails end here, check the model server (the "
        "email_model_failed lines say why each try failed).",
    ),
    "email_severe_alerted": LogEvent(
        "info",
        what="The owner was told on their phone that a severe (L4) email is waiting in the {source} mailbox "
        "of {project}.",
        why="A severe email (money, legal, complaint, security, an attachment, text addressed to the AI or a "
        "failed sender check) is told at once, with no words of the email in the alert.",
    ),
    "email_severe_not_alerted": LogEvent(
        "warning",
        what="A severe (L4) email in the {source} mailbox of {project} could not be told to the owner's "
        "phone ({code}).",
        why="No ntfy topic is set, or ntfy refused or did not answer; the alert is not tried again, but the "
        "email is still counted on the Connectors card and in the morning briefing.",
        next="Set the ntfy topic (--ntfy-topic-env) so severe emails reach the phone, and check the "
        "Connectors tab for waiting emails.",
    ),
    # ---- re-triage (0056): another look by the private model at emails it never classified
    "email_retriage_asked": LogEvent(
        "info",
        what="Someone ({actor}) asked the private model to look again at {count} email(s) of workspace "
        "{project_id} it never classified ({verdict}).",
        why="Emails the model failed on, or sorted while no private model could read customer data, keep "
        "the class the rules gave them; another look may only raise a class, never lower it.",
        next="Nothing to do: the mailbox reader looks at a few of them after each poll, once no new email "
        "is waiting.",
    ),
    "email_retriaged": LogEvent(
        "info",
        what="The private model ({model}) looked again at {count} email(s) of the {source} mailbox of "
        "{project}: {entries} raised, {failing} failed and kept their class; {skipped} left for the next "
        "poll.",
        why="Someone asked for another look at emails the model never classified; it runs only with the "
        "time new mail did not need, a few emails per poll, and can only raise a class.",
    ),
    "email_retriage_failed": LogEvent(
        "warning",
        what="The private model ({model}) gave no usable class on another look at an email of the {source} "
        "mailbox of {project} ({kind}: {code}); the email keeps its class.",
        why="The model timed out, failed or answered in a shape other than the expected one; a failed "
        "look never changes a class, and the email's mark is taken off so it is not asked again by itself.",
        next="Ask again from the Email triage panel later. If many looks fail, check the model server.",
    ),
    "email_retriage_closed": LogEvent(
        "info",
        what="Another look at {count} email(s) of the {source} mailbox of {project} waits: the private "
        "model ({model}) may not read customer data right now.",
        why="Emails go only to a private model while it may have customer data (ADR-023/026); the "
        "marked emails stay marked and are looked at in a later poll.",
        next="Nothing to do unless it lasts; check the model host on the Models tab.",
    ),
    "email_retriage_severe_old": LogEvent(
        "warning",
        what="Another look found an email of the {source} mailbox of {project} severe (L4); it arrived more "
        "than 24 hours ago, so the owner's phone was not alerted.",
        why="A phone alert means 'act now'; an older email newly found severe is shown with its class on "
        "the drafts page instead of being alerted late.",
        next="Open the project's email drafts and read the severe email.",
    ),
    "email_tool_read": LogEvent(
        "info",
        what="An agent in {project} read {count} stored email(s) with {tool}.",
        why="An agent whose job card lists email.read reads its own project's stored emails, fenced as "
        "untrusted; after that its run can no longer use any tool that reaches outside.",
    ),
    # ---- email drafts as proposals (ADR-045 E4): codes and references, never an address or a reply's words
    "email_tool_unreadable": LogEvent(
        "warning",
        what="The stored emails of {project} could not be read for {tool} ({code}), so this run can draft "
        "no reply.",
        why="A draft may only answer an email stored for this project; without them every draft call is "
        "refused, never guessed.",
        next="Check that the database is running; the next run reads them again.",
    ),
    "email_draft_proposed": LogEvent(
        "info",
        what="The {role} agent drafted an email reply in run {run_id}; it is {outcome} and waits for a "
        "person.",
        why="An email draft is only a proposal: nothing is sent. An owner or admin reads it with the email, "
        "and copies the text to send it by hand (held: it failed the leak check and can never be used).",
    ),
    "email_draft_edited": LogEvent(
        "info",
        what="A person edited an email draft: a new proposal by them replaced it ({outcome}).",
        why="An edit is never a change in place: it is a new proposal marked edited by that person, checked "
        "again (the body rules and the customer-scoped leak check).",
    ),
    "email_reply_written": LogEvent(
        "info",
        what="A person wrote a reply to an email themselves; it was kept as a draft ({outcome}).",
        why="A person's own reply is the same draft an agent makes, checked by the same rules (the body "
        "rules and the customer-scoped leak check); it is sent only when someone approves it with their "
        "passkey.",
    ),
    "chat_reply_written": LogEvent(
        "info",
        what="The chat wrote a reply to an email for the person who allowed it; it was kept as a draft "
        "({outcome}).",
        why="The chat may write a reply draft only after the person's own Allow once (ADR-SEC-002 amendment "
        "e): it is checked by the same rules as a person's own reply, marked as written by the chat and as "
        "made after reading outside text, and sent only when someone approves it with their passkey.",
    ),
    "chat_reply_refused": LogEvent(
        "info",
        what="The chat's reply draft was not made ({reason}).",
        why="Before a draft is made the email, the person's role and the mailbox's sender are checked again "
        "(ADR-SEC-002 amendment e): an email gone, a sender removed or a role lowered since the card was "
        "shown stops it, and nothing is kept.",
        next="Ask the chat again; if the mailbox has no sender, add one on the Connectors tab first.",
    ),
    "chat_lesson_refused": LogEvent(
        "info",
        what="The chat's offer to keep a lesson was allowed, but no lesson was kept ({reason}).",
        why="Before a lesson is kept the person's role, the agent it is for and the sentence are checked "
        "again (ADR-050): a role lowered, an agent removed, or a sentence with a link or a customer's name "
        "stops it, and nothing is kept.",
        next="Ask the chat again with a plain sentence, or teach the lesson on the project's Lessons card.",
    ),
    "email_draft_decided": LogEvent(
        "info",
        what="A step on an email draft ({action}) ended as {verdict}.",
        why="Owners and admins edit, reject or copy email drafts; nothing is sent by Agent Zaaheen in this "
        "step. The audit log keeps the same step, without the email's words.",
    ),
    "tool_grant_decided": LogEvent(
        "info",
        what="Giving or taking a built-in tool ({action}, {tool}) ended as {verdict}.",
        why="A tool like email.draft is only eligible from a job card; an owner or admin must also say yes "
        "with their passkey for that agent. The audit log keeps the same decision.",
    ),
    # ---- white label G24: the customer-name check, set up and filled from the dashboard
    "name_check_turned_on": LogEvent(
        "info",
        what="Turning on the customer-name check ended as {verdict} ({changes} new key files made).",
        why="An admin turned it on from Customize, Customer names: from now on agents' findings and email "
        "reply drafts are checked for our customers' names, with no restart.",
    ),
    "name_check_filled": LogEvent(
        "info",
        what="Customer names for {workspace} were read from {checked} sources ({failing} failed); {changes} "
        "new fingerprints were saved.",
        why="The customer-name check is filled when it is turned on, on Refresh now and once a day; each "
        "name becomes a code at once and only the codes are kept.",
    ),
    "name_check_source_failed": LogEvent(
        "warning",
        what="Customer names for {workspace} could not be read from {source}. {said}",
        explains="code",
        vendor="source",
    ),
    "name_check_sources_unlisted": LogEvent(
        "warning",
        what="The connected services of {workspace} could not be listed ({kind}), so no customer names were "
        "read from them this time.",
        why="The laptop database or the vault did not answer; typed names and email senders still count.",
        next="Nothing to do unless it keeps happening; press Refresh now under Customize, Customer names.",
    ),
    "name_check_email_names": LogEvent(
        "info",
        what="The names of {count} email senders became fingerprints; {changes} were new and {skipped} were "
        "left out as our own people's names.",
        why="Each sender's name is turned into a code as the email arrives, so reply drafts to other people "
        "are checked for it; the list keeps only the code (the email keeps the name, blanked with its body, "
        "so a reply to that sender greets them by it).",
    ),
    "name_check_removed": LogEvent(
        "info",
        what="Taking {count} names off the customer-name list ({how}) ended as {verdict}: {removed} "
        "fingerprints.",
        why="Names that were never customers' (a company that emailed us, our own people) made cloud chats "
        "and replies that named them refused; each name was turned into a code to find its fingerprints and "
        "the text was not kept. The audit log keeps the same counts.",
    ),
    "name_check_removed_everywhere": LogEvent(
        "info",
        what="The owner's request to take names off every project's customer-name list ({how}) ended as "
        "{verdict}: {count} names, {removed} fingerprints removed across {checked} projects.",
        why="Names that were never customers' (a company that emailed us, our own people) stop cloud chats "
        "and replies that name them; the owner signed the change with their own passkey from Customize, "
        "Customer names. Only counts are kept: the names were turned into codes and dropped.",
    ),
    "name_check_typed": LogEvent(
        "info",
        what="Names typed under Customize, Customer names ended as {verdict}: {count} lines, {changes} new "
        "fingerprints.",
        why="An admin typed customer names; each was turned into a code at once and the text was not kept.",
    ),
    "name_check_no_names_decided": LogEvent(
        "info",
        what="The owner's word that there are no customer names ({action}) ended as {verdict}.",
        why="While the customer-name list is empty, email replies are held unless the owner confirms, with "
        "their own passkey, that there are no customer names; an admin can take that back at once. The "
        "audit log keeps the same decision.",
    ),
    "reply_names_empty": LogEvent(
        "info",
        what="An email reply was held because the customer-name list is empty ({reason}).",
        why="An empty list can catch no customer's name, so email replies are held as if there were no list, "
        "until names are added or the owner confirms there are no customer names.",
        next="Add names, or have the owner confirm there are none, under Customize, Customer names.",
    ),
    "reply_names_unconfirmable": LogEvent(
        "warning",
        what="An email reply was held because the owner's word that there are no customer names could not "
        "be read ({reason}).",
        why="The laptop database did not answer; without that word an empty name list holds every reply.",
        next=_SEE_DASHBOARD,
    ),
    "name_check_daily_failed": LogEvent(
        "warning",
        what="The daily refresh of customer names failed ({kind}).",
        why="The laptop database or a connected service did not answer; the names already saved still count.",
        next="Nothing to do unless it keeps happening; it runs again tomorrow, or press Refresh now.",
    ),
    "email_sender_names_failed": LogEvent(
        "warning",
        what="The names of this round's email senders for {workspace} were not turned into fingerprints "
        "({kind}).",
        why="The customer-name check could not be filled just now; the emails themselves were kept.",
        next="Nothing to do unless it keeps happening; the next emails are tried again.",
    ),
    "email_settings_decided": LogEvent(
        "info",
        what="A change of a project's email triage lists ({changes} value(s), a change that {setting} "
        "classes) ended as {verdict}.",
        why="The VIP senders, routine categories and languages decide how much care each email gets. "
        "Raising classes is an admin's; lowering them also needs that admin's passkey. The audit log keeps "
        "the same decision, with counts and category names, never an address.",
    ),
}

# Registered ahead of the code that says them (F21 slice 1), so every slice uses the same names and words.
# A slice that starts saying one removes it from here; a test checks each is either here or said.
NOT_YET_SAID: frozenset[str] = frozenset()


def say(log: Any, name: str, /, **fields: object) -> None:  # noqa: ANN401  # structlog's bound logger
    """Write one log line for event ``name``, with its sentences and the fields machines read.

    ``log`` and ``name`` are positional only, so an event may carry a field called ``code``.
    """
    event = LOG_EVENTS.get(name)
    if event is None:  # a test keeps this from happening; still never lose the line
        log.warning(
            name, what=f"Something happened that has no description yet ({name}).", why=_NO_CAUSE, next=""
        )
        return
    said = None
    if event.explains is not None:
        said = explain(str(fields.get(event.explains) or UNKNOWN), vendor=_vendor(event, fields))
        fields = {**fields, SAID: said.what}
    what = _fill(event.what, fields)
    why, after = _fill(event.why, fields), _fill(event.next, fields)
    if said is not None:
        why, after = why or said.why, after or said.fix
    getattr(log, event.level)(name, what=what, why=why or _NO_CAUSE, next=after, **fields)


def elapsed_ms(started: float) -> int:
    """Whole milliseconds since ``started`` (a ``time.monotonic()`` reading), for a line's ``duration_ms``."""
    return max(0, round((time.monotonic() - started) * 1000))


def placeholders(template: str) -> set[str]:
    """The field names a template fills in (``{project}`` → ``project``)."""
    return {name for _, name, _, _ in string.Formatter().parse(template) if name}


def _fill(template: str, fields: Mapping[str, object]) -> str:
    return template.format_map({name: _word(fields.get(name)) for name in placeholders(template)})


def _word(value: object) -> str:
    if value is None:
        return UNKNOWN
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _vendor(event: LogEvent, fields: Mapping[str, object]) -> str | None:
    value = fields.get(event.vendor) if event.vendor is not None else None
    return str(value) if value is not None else None
