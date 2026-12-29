"""A tamper-evident audit log.

Append-only JSONL where each entry records the SHA-256 of the previous line. To
alter or remove an entry you must rewrite every entry after it, so an edit or a
deletion in the middle breaks the chain at a detectable point. Cutting entries
off the end, or deleting a machine's whole file, does not: what is left is still
a valid chain.

What this is worth, stated honestly: **evidence, not prevention.** Anyone who can
write the log file can rewrite the whole chain from the edit forward and produce
a self-consistent forgery. What the chain defeats is *casual* tampering — quietly
deleting one embarrassing line — and it makes the difference between a log you
can reason about and a log you cannot. Making it unforgeable would need the head
hash published somewhere the writer cannot reach.
"""

from __future__ import annotations

import hashlib
import json
import platform
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from drave.errors import IntegrityError

#: The chain's fixed starting point, so entry zero has something to reference.
GENESIS = "0" * 64


def _hash_line(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AuditEntry:
    timestamp: str
    event: str
    host: str
    previous: str
    fields: dict

    def to_line(self) -> str:
        """Serialise deterministically -- the hash is over these exact bytes."""
        payload = {
            "timestamp": self.timestamp,
            "event": self.event,
            "host": self.host,
            **self.fields,
            "previous": self.previous,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":"))


@dataclass
class AuditLog:
    """The vault's append-only event log."""

    path: Path

    # -- writing -----------------------------------------------------------
    def head(self) -> str:
        """Hash of the last line, or the genesis value for an empty log."""
        if not self.path.is_file():
            return GENESIS
        last = ""
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    stripped = line.rstrip("\n")
                    if stripped:
                        last = stripped
        except OSError:
            return GENESIS
        return _hash_line(last) if last else GENESIS

    def record(self, event: str, **fields: object) -> None:
        """Append an event.

        Never raises. An audit log that can abort the operation it is recording
        turns a full disk into a lockout, and the operation being audited is
        usually more important than the record of it.
        """
        entry = AuditEntry(
            timestamp=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            event=event,
            host=platform.node() or "unknown",
            previous=self.head(),
            fields={k: v for k, v in fields.items() if v is not None},
        )
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(entry.to_line() + "\n")
        except OSError:
            return

    # -- reading -----------------------------------------------------------
    def entries(self) -> Iterator[tuple[str, dict]]:
        if not self.path.is_file():
            return
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                stripped = line.rstrip("\n")
                if not stripped:
                    continue
                try:
                    yield stripped, json.loads(stripped)
                except ValueError:
                    yield stripped, {}

    def tail(self, count: int = 20) -> list[dict]:
        return [record for _line, record in self.entries()][-count:]

    def verify(self) -> int:
        """Walk the chain. Returns the entry count, or raises.

        Note the hash is recomputed over the *stored line*, not over a
        re-serialisation of the parsed object. Re-serialising would make the
        check depend on the serialiser producing byte-identical output forever,
        which is not a promise worth relying on.
        """
        expected = GENESIS
        count = 0
        for line, record in self.entries():
            if not record:
                raise IntegrityError(f"audit entry {count} is not valid JSON.")
            if record.get("previous") != expected:
                raise IntegrityError(
                    f"the audit chain breaks at entry {count} -- the log was "
                    "edited or truncated."
                )
            expected = _hash_line(line)
            count += 1
        return count


def _machine_file(host: str) -> str:
    """A file name for *host*: hostnames may hold characters a path cannot."""
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in host).strip("._")
    return f"{safe or 'unknown'}.jsonl"


@dataclass
class AuditTrail:
    """The vault's audit logs: one chain per machine.

    The vault syncs newer-wins, so a single log appended to by two machines loses
    one machine's entries every time both write between syncs: the newer copy
    replaces the other whole. Giving each machine its own file means each file
    has one writer, and nothing is overwritten. ``log.jsonl``, the shared file
    older versions wrote, is still read and verified.
    """

    directory: Path

    def own(self) -> AuditLog:
        return AuditLog(self.directory / _machine_file(platform.node() or "unknown"))

    def logs(self) -> list[AuditLog]:
        if not self.directory.is_dir():
            return []
        return [AuditLog(path) for path in sorted(self.directory.glob("*.jsonl"))]

    def record(self, event: str, **fields: object) -> None:
        self.own().record(event, **fields)

    def tail(self, count: int = 20) -> list[dict]:
        """The latest *count* entries across every machine, oldest first."""
        records = [record for log in self.logs() for _line, record in log.entries()]
        records.sort(key=lambda record: str(record.get("timestamp", "")))
        return records[-count:]

    def verify(self) -> int:
        """Verify every chain. Returns the total entry count, or raises."""
        total = 0
        for log in self.logs():
            try:
                total += log.verify()
            except IntegrityError as exc:
                raise IntegrityError(f"{log.path.name}: {exc.message}") from None
        return total
