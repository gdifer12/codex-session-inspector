"""Seed a fork's context from the recorded prefix, never from the parent's live tail."""

import json
from uuid import UUID


def _parent_prefix(reader, metadata):
    base = metadata["history_base"]
    if not isinstance(base, dict):
        raise ValueError("Invalid history base")
    thread = base.get("thread_id")
    ancestors = getattr(reader, "_ancestors", frozenset()) | {reader.thread}
    if (not isinstance(thread, str) or str(UUID(thread)) != thread or thread in ancestors
            or len(ancestors) > 32 or metadata.get("forked_from_id", thread) != thread):
        raise ValueError("Invalid fork lineage")

    offset = base.get("end_byte_offset")
    ordinal = base.get("end_ordinal_exclusive", metadata.get("forked_from_ordinal_exclusive"))
    if (offset is None and ordinal is None
            or any(type(n) is not int or n <= 0 for n in (offset, ordinal) if n is not None)
            or metadata.get("forked_from_ordinal_exclusive", ordinal) != ordinal):
        raise ValueError("Invalid fork boundary")

    # Resolve only within the same sessions tree. Never accept a filename from the log.
    root = reader.path.parents[3].resolve()
    path, = root.glob(f"*/*/*/rollout-*-{thread}.jsonl")
    if not path.is_file() or path.resolve() != path:
        raise ValueError("Invalid parent path")
    parent = type(reader)(path, thread)
    parent._ancestors = ancestors
    with path.open("rb") as stream:
        if offset is not None and offset > path.stat().st_size:
            raise ValueError("Truncated parent")
        while (ordinal is None or parent.line < ordinal) and (offset is None or stream.tell() < offset):
            line = stream.readline(-1 if offset is None else offset - stream.tell())
            if not line.endswith(b"\n"):
                raise ValueError("Incomplete parent record")
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get("payload"), dict):
                raise ValueError("Invalid parent record")
            parent.line += 1
            if parent.line == 1:
                if row.get("type") != "session_meta" or row["payload"].get("id") != thread:
                    raise ValueError("Parent header mismatch")
            elif row.get("type") == "session_meta":
                raise ValueError("Unexpected parent header")
            parent.record(row)
        if (offset is not None and stream.tell() != offset) or (ordinal is not None and parent.line != ordinal):
            raise ValueError("Inconsistent fork boundary")
    if parent.history_evidence.get("incompleteHistory"):
        raise ValueError("Incomplete ancestry")
    return parent


def inherit_history(reader, metadata):
    if reader.line != 1:
        return
    try:
        parent = _parent_prefix(reader, metadata)
    except (OSError, ValueError, TypeError, LookupError, AttributeError, OverflowError, RecursionError):
        reader.history_evidence["incompleteHistory"] = True
        return
    # Keep accounting and de-duplication only. Events, usage and previews belong to the fork.
    reader.history_tokens = parent.history_tokens
    reader.history_tools = parent.history_tools
    reader.sources = parent.sources
    reader.history_ids = parent.history_ids
    reader.history_evidence = parent.history_evidence
    reader.history_evidence["inheritedHistory"] = True
    reader.residual_history = parent.residual_history
    # Preserve the retained estimates but don't infer growth across the fork boundary.
    reader.residual_history.previous = None
