"""S35 Phase 3 execution rules for hermesbot: code, not prompt text.

Each rule runs ``off``, ``shadow`` (count what it would do, change nothing) or
``enforce``. Decisions use only the tool name and its arguments; receipts keep the rule,
mode and verdict, never argument or result content.

- ``clarify_unanswered``: clarify stays available everywhere. When nobody answered
  (``undelivered`` in a finite or worker turn, ``timed_out`` in chat), the result tells
  the model to decide, delegate, defer via a ``needs_input`` card, or continue other
  work; asking again in the same turn is refused. A ``cancelled`` clarify means the
  person is present and typed something else, so it is left alone.
- ``completion_evidence``: ``kanban_complete`` needs verification evidence.
- ``external_action``: configured outward, irreversible actions go through the native
  approval gate with a stable ``rule_key`` ("always" persists as ``plugin_rule:<key>``).
"""
from __future__ import annotations

import json
import re
from collections import OrderedDict
from dataclasses import dataclass, field

MODES = ("off", "shadow", "enforce")
RULES = ("clarify_unanswered", "completion_evidence", "external_action")
UNANSWERED = ("undelivered", "timed_out")
EVIDENCE_KEYS = ("verification", "evidence", "tests_run", "published_pr")
URL = re.compile(r"https?://\S+")
RULE_KEY = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
TOOL = re.compile(r"[A-Za-z0-9_]{1,64}")
# Twenty's MCP exposes one meta tool; the action is its ``toolName`` argument. Deletes in
# Twenty are soft and restorable; sending mail is neither.
DEFAULT_EXTERNAL = ({"tool": "mcp__twenty__execute_tool", "inner_tool": "send_email",
                     "rule_key": "twenty-send-email"},)
MAX_TURNS = 512


def clarify_guidance(outcome: str, session_id: str, profile: str) -> str:
    return (
        f"Nobody answered this question ({outcome}). Do not wait for an answer or ask again in this turn. "
        "Choose one: decide it yourself when the choice is low-stakes and reversible, and say what you chose; "
        "delegate it when another agent or tool can settle it; defer it to the owner as a needs_input Kanban "
        "card when only they can decide; or continue with other work that does not depend on the answer. "
        "To defer with Kanban tools: a worker calls kanban_block on its own card with kind=needs_input. "
        f"Elsewhere, call kanban_create with assignee={profile}, initial_status=blocked and a body with the lines "
        "`type: needs_input`, `options: <a> | <b>`, "
        f"`asked_by_session: {session_id or '<session id>'}` and, if an outside event settles it, "
        "one `subject_ref:` line; then call kanban_block on that card with kind=needs_input."
    )


COMPLETION_BLOCK = (
    "kanban_complete needs verification evidence; nothing changed and the task is still yours. Retry "
    "kanban_complete with one of: metadata.verification saying what you ran and what it showed (for example "
    "the test command and its pass count), a PR or result URL in the summary, or the deliverable paths in "
    "artifacts. If you could not verify it, set metadata.verification to 'not verified: <why>' and complete. "
    "If a person has to check it first, use kanban_block with kind=needs_input instead."
)


def has_evidence(args: dict) -> bool:
    artifacts = args.get("artifacts")
    if isinstance(artifacts, list) and any(isinstance(item, str) and item.strip() for item in artifacts):
        return True
    metadata = args.get("metadata")
    if isinstance(metadata, dict):
        for key in EVIDENCE_KEYS:
            value = metadata.get(key)
            if key == "tests_run":  # a count: only a positive integer is evidence ("0" is not)
                if type(value) is int and value > 0:
                    return True
                continue
            if (isinstance(value, str) and value.strip()) or (isinstance(value, (list, dict)) and value) \
                    or (type(value) is int and value > 0):
                return True
    return any(isinstance(args.get(key), str) and URL.search(args[key]) for key in ("summary", "result"))


def clip(value, limit=160) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def agent_redactor():
    """The Agent's own approval-surface redactor, or None outside the Agent."""
    try:
        from agent.redact import redact_approval_display
    except ImportError:
        return None
    return lambda text: redact_approval_display(text, force=True, prose=True)


def action_detail(args: dict, redact=None) -> str:
    """What the owner needs to judge an outward send: recipients and subject (Twenty's
    ``execute_tool`` passes the inner tool's input as ``arguments``). Empty when absent.

    The Agent's gate logs this text when it blocks, so it goes through the Agent's redactor
    (forced on) first; without a redactor the free-text subject is left out."""
    inner = args.get("arguments")
    if not isinstance(inner, dict):
        return ""
    parts = []
    recipients = inner.get("recipients")
    if isinstance(recipients, dict):
        for field_name in ("to", "cc", "bcc"):
            if isinstance(recipients.get(field_name), str) and recipients[field_name].strip():
                parts.append(f"{field_name}: {clip(recipients[field_name])}")
    if redact is not None and isinstance(inner.get("subject"), str) and inner["subject"].strip():
        parts.append(f"subject: {clip(inner['subject'])}")
    detail = "; ".join(parts)
    return clip(redact(detail), 600) if redact is not None and detail else detail


def unanswered_outcome(payload) -> str | None:
    """The outcome when nobody answered any question, else None. A timed-out batch can still
    carry locked answers or explicit skips, which mean the person was there."""
    if not isinstance(payload, dict) or payload.get("outcome") not in UNANSWERED:
        return None
    responses = payload.get("responses")
    if isinstance(responses, list) and any(isinstance(item, dict) and item.get("status") in ("answered", "skipped")
                                           for item in responses):
        return None
    return payload["outcome"]


@dataclass(frozen=True)
class External:
    tool: str
    rule_key: str
    inner_tool: str = ""

    def matches(self, tool_name: str, args: dict) -> bool:
        return tool_name == self.tool and (not self.inner_tool or args.get("toolName") == self.inner_tool)


def parse_externals(value) -> tuple[External, ...]:
    if value is None:
        value = DEFAULT_EXTERNAL
    if not isinstance(value, (list, tuple)):
        return ()
    parsed = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        tool, key, inner = entry.get("tool"), entry.get("rule_key"), entry.get("inner_tool", "")
        if (isinstance(tool, str) and TOOL.fullmatch(tool) and isinstance(key, str) and RULE_KEY.fullmatch(key)
                and isinstance(inner, str) and (not inner or TOOL.fullmatch(inner))):
            parsed.append(External(tool, key, inner))
    return tuple(parsed)


def parse_modes(value) -> dict[str, str]:
    modes = {rule: "shadow" for rule in RULES}
    if isinstance(value, dict):
        for rule in RULES:
            if value.get(rule) in MODES:
                modes[rule] = value[rule]
    return modes


@dataclass
class Rules:
    modes: dict
    externals: tuple
    record: object  # record(rule, verdict, session_id, turn_id, tool_call_id)
    profile: str = "hermesbot"
    redact: object = None  # text -> text; the Agent's approval redactor when loaded in the Agent
    unanswered: OrderedDict = field(default_factory=OrderedDict)

    @classmethod
    def from_settings(cls, get_config, record, profile="hermesbot"):
        return cls(parse_modes(get_config("rules", {})), parse_externals(get_config("external_actions", None)),
                   record, profile, agent_redactor())

    def _hit(self, rule, verdict, session_id, turn_id, tool_call_id):
        self.record(rule, f"{rule}:{self.modes[rule]}:{verdict}", session_id, turn_id, tool_call_id)
        return self.modes[rule] == "enforce"

    def before_tool(self, tool_name, args, session_id, turn_id, tool_call_id):
        """A ``pre_tool_call`` directive, or None."""
        args = args if isinstance(args, dict) else {}
        if tool_name == "clarify" and self.modes["clarify_unanswered"] != "off" and turn_id \
                and (session_id, turn_id) in self.unanswered:
            if self._hit("clarify_unanswered", "reask", session_id, turn_id, tool_call_id):
                return {"action": "block", "message": clarify_guidance(self.unanswered[(session_id, turn_id)],
                                                                       session_id, self.profile)}
            return None
        if tool_name == "kanban_complete" and self.modes["completion_evidence"] != "off" and not has_evidence(args):
            if self._hit("completion_evidence", "no_evidence", session_id, turn_id, tool_call_id):
                return {"action": "block", "message": COMPLETION_BLOCK}
            return None
        if self.modes["external_action"] != "off":
            for external in self.externals:
                if external.matches(tool_name, args):
                    if self._hit("external_action", external.rule_key, session_id, turn_id, tool_call_id):
                        detail = action_detail(args, self.redact)
                        return {"action": "approve", "rule_key": "s35-external:" + external.rule_key,
                                "message": f"Outward action that cannot be undone ({external.rule_key})"
                                           + (f": {detail}." if detail else ".")}
                    return None
        return None

    def transform_result(self, tool_name, result, session_id, turn_id, tool_call_id):
        """A replacement clarify result, or None to keep the original."""
        if tool_name != "clarify" or self.modes["clarify_unanswered"] == "off" or not isinstance(result, str):
            return None
        try:
            payload = json.loads(result)
        except ValueError:
            return None
        outcome = unanswered_outcome(payload)
        if outcome is None:
            return None
        if turn_id:
            self.unanswered[(session_id, turn_id)] = outcome
            self.unanswered.move_to_end((session_id, turn_id))
            while len(self.unanswered) > MAX_TURNS:
                self.unanswered.popitem(last=False)
        if not self._hit("clarify_unanswered", outcome, session_id, turn_id, tool_call_id):
            return None
        payload["next_step"] = clarify_guidance(outcome, session_id, self.profile)
        return json.dumps(payload, ensure_ascii=False)
