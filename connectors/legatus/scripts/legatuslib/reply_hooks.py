"""Policy notices and private write-ahead drafts for final reply delivery."""
import base64
from dataclasses import dataclass
import hashlib
import re
import secrets

from . import config
from .attachments import redirected
from .connector import store
from .events import CANCEL_REPLIES
from .websteps import CREDENTIAL_SHAPE


@dataclass(frozen=True)
class HookNotice:
    rule_id: int
    rule_name: str
    action: str
    hint: str

    @classmethod
    def from_response(cls, fields, draft):
        # Only the server's notice fields belong in a repair prompt. Error
        # messages, debug fields and rejected bodies are never interpolated.
        fields = fields if isinstance(fields, dict) else {}
        rid = fields.get("rule_id")
        name = fields.get("rule_name")
        action = fields.get("action")
        hint = fields.get("hint")
        if type(rid) is not int or rid <= 0:
            rid = 0
        if (not isinstance(name, str) or not re.fullmatch(r"[^\W\d_][\w -]{0,63}", name)
                or CREDENTIAL_SHAPE.search(name) or name.casefold() in draft.casefold()):
            name = f"rule #{rid}" if rid else "delivery policy"
        if action not in ("hard_block", "repair_or_mark"):
            action = "hard_block"
        if (not isinstance(hint, str) or not 0 < len(hint) <= 256 or not hint.isprintable()
                or CREDENTIAL_SHAPE.search(hint) or (draft and draft in hint)):
            hint = "Revise the answer to comply with the rule."
        return cls(rid, name, action, hint)

    def prompt(self):
        return (f"Revise your previous final answer. Rule: {self.rule_name}. "
                f"Action: {self.action}. Hint: {self.hint} "
                "Return only the corrected answer. Do not call tools or quote the rejected text.")

    def placeholder(self):
        return f"Reply withheld by {self.rule_name}. The Owner can review the result in Work Inspector."


class PendingDrafts:
    """Keep replayable drafts out of plaintext ledger/status snapshots.

    A fresh one-time pad is private to each pending write. Commit its file
    before referencing it in the atomic ledger. After a crash only referenced
    pads are needed; a settled or replaced draft can discard its pad.
    """

    def __init__(self, directory):
        self.directory = directory.resolve() / "pending-reply-pads"
        self._ready = False

    def _ensure_private(self):
        if not self._ready:
            config.private_directory(self.directory)
            self._ready = True

    def stage(self, body):
        if not body:
            return ""
        data = body.encode("utf-8", errors="surrogatepass")
        checked = hashlib.sha256(data).digest() + data
        pad = secrets.token_bytes(len(checked))
        self._ensure_private()
        # Independent names also keep very short pads single-use.
        name = secrets.token_hex(16)
        masked = bytes(a ^ b for a, b in zip(checked, pad))
        # mkstemp mode 0600 on POSIX, inheritable owner-only directory ACL on Windows.
        store.atomic_write_bytes(self.directory / name, pad)
        return {"pad": name, "masked": base64.b64encode(masked).decode("ascii")}

    def read(self, record):
        value = record.get("pending_draft")
        if value is None:
            return record["reply"]  # legacy ledger or a connector-generated notice
        name = value["pad"]
        if not isinstance(name, str) or not re.fullmatch(r"[0-9a-f]{32}", name):
            raise ValueError("invalid pending reply reference")
        path = self.directory / name
        self._ensure_private()
        if redirected(path):
            raise ValueError("redirected pending reply reference")
        pad = path.read_bytes()
        masked = base64.b64decode(value["masked"], validate=True)
        checked = bytes(a ^ b for a, b in zip(masked, pad))
        data = checked[32:]
        if len(masked) != len(pad) or hashlib.sha256(data).digest() != checked[:32]:
            raise ValueError("invalid pending reply")
        return data.decode("utf-8", errors="surrogatepass")

    def save(self, handle, mid, body, *, notice=False, **fields):
        with store._LEDGER_LOCK:
            previous = store.ledger_get(handle, mid) or {}
            value = self.stage(body) if body and not notice else None
            # A rolled-back host expects a string. Give it the normal restart
            # notice if it cannot read this version's pending draft.
            legacy = CANCEL_REPLIES["shutdown"] if value else body
            record = store.ledger_set(handle, mid, state="reply_pending", reply=legacy, pending_draft=value, **fields)
            self.discard(previous.get("pending_draft"))
            return record

    def discard(self, value):
        if isinstance(value, dict) and re.fullmatch(r"[0-9a-f]{32}", value["pad"]):
            (self.directory / value["pad"]).unlink(missing_ok=True)

    def prune(self, handle):
        if not self.directory.exists():
            return
        self._ensure_private()
        with store._LEDGER_LOCK:
            live = {rec["pending_draft"]["pad"] for rec in store.ledger_read(handle).values()
                    if rec.get("pending_draft") and rec["state"] in ("reply_pending", "reply_unconfirmed")}
            for path in self.directory.iterdir():
                if re.fullmatch(r"[0-9a-f]{32}", path.name) and path.name not in live:
                    path.unlink(missing_ok=True)
