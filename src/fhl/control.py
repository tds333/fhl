"""A session driven by a program instead of the terminal interface (ACP).

A Controller owns one session's Agent. It runs each turn in a thread, as the terminal interface does (a snapshot of
the files first, the environment and instructions in front of the first message, messages typed meanwhile delivered at
the model's next step), and reports what happens as plain dicts to whoever listens. What has happened before is read
back from the journal with history(), in the same shapes.
"""

import base64
import codecs
import json
import os
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fhl import attachments, export, hooks, session, ui
from fhl import config as fhl_config
from fhl.runtime.agent import Agent, Cancelled, SessionBusy, image_part
from fhl.snapshots import SnapshotError, Snapshots

try:
    import fcntl
except ImportError:  # Windows: no session lock to look at, and so no turn of another process to follow
    fcntl = None  # type: ignore[assignment]

OUTPUT_MAX = 20000  # characters of a command's output sent to an interface; the whole is in the session
TAIL_EVERY_S = 0.2  # how often a running command's output file is read for the interface
WATCH_EVERY_S = 0.5  # how often the journal is looked at for what another fhl process does
IMAGES_MAX = attachments.IMAGES_MAX


def doing(event: dict[str, Any], was: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a turn is at after *event*: thinking, writing, running a command (its first line) or another tool,
    retrying, compacting; None once it ended. Events that say nothing new keep *was*.

    *label* is the description of the turn's latest step, kept while the model thinks between steps, as the
    conversation's own live line keeps it: what Activity shows, so it says what the conversation says."""
    kind = event.get("type")
    label = {"label": was["label"]} if was and was.get("label") else {}
    if kind in ("model_call", "reasoning", "tool_end", "retry_end"):
        return was if kind == "reasoning" and was and was["kind"] == "thinking" else {"kind": "thinking", **label}
    if kind == "text":
        return was if was and was["kind"] == "writing" else {"kind": "writing", **label}
    if kind == "tool_start":
        raw_args = event.get("args")
        args = raw_args if isinstance(raw_args, dict) else {}
        description = args.get("description")
        description = " ".join(description.split())[:120] if isinstance(description, str) else ""
        line = description or next((ln.strip() for ln in str(args.get("command") or "").splitlines() if ln.strip()), "")
        if description:
            label = {"label": description}
        return (
            {"kind": "command", "text": line[:160], **label}
            if event.get("name") == "bash"
            else {"kind": "tool", "text": str(event.get("name") or ""), **label}
        )
    if kind == "retry":
        return {"kind": "retrying", **label}
    if kind == "compaction_start":
        return {"kind": "compacting", **label}
    if kind in ("turn_end", "idle", "interrupt"):
        return None
    return was


class ControlError(Exception):
    """Something the person has to know about before a turn can start."""

    def __init__(self, message: str = "") -> None:
        super().__init__(message)


def clip(text: str, limit: int = OUTPUT_MAX) -> str:
    if len(text) <= limit:
        return text
    return text[: limit // 2] + f"\n… {len(text) - limit:,} characters …\n" + text[-limit // 2 :]


def edit_event(data: dict[str, Any], you: bool) -> dict[str, Any]:
    if data.get("viewed"):
        return {"type": "context_edit", "viewed": True, "note": ui.viewed_note(data["viewed"])}
    before, after = data.get("tokens_before"), data.get("tokens_after_est")
    return {
        "type": "context_edit",
        "you": you,
        "note": ui.edit_note(data),
        "tokens_before": before,
        "tokens_after": after,
    }


def history(
    d: Path, records: list[dict[str, Any]] | None = None, first: int = 0, image_offset: int = 0
) -> list[dict[str, Any]]:
    """The session so far as the events an interface shows, from its journal. "at" is when each happened, where the
    journal says: how long a turn took is read from it."""
    out: list[dict[str, Any]] = []
    asked = first
    if records is None:
        records = list(export.journal(d))
    # the images sent with each message, stored in order: matched to the messages by when they were sent (a rewound
    # message keeps its images in the folder, so counting the messages shown would go wrong after a rewind)
    stored = iter(export.stored_images(d)[image_offset:])
    pictures: dict[Any, list[str]] = {}
    for ev in records:
        if ev.get("kind") == "user" and int(ev.get("images") or 0):
            pictures[ev.get("ts")] = [p.name for p in (next(stored, None) for _ in range(int(ev["images"]))) if p]
    for e in export.timeline(d, records, first):
        k = e["kind"]
        if k == "user":
            entry = {
                "type": "user",
                "text": e["text"],
                "queued": bool(e.get("queued")),
                "images": e.get("images", 0),
                "at": e.get("ts"),
                "pictures": pictures.get(e.get("ts"), []),
            }
            if not e.get("queued"):
                entry["n"] = asked  # which of the person's messages this is: what a rewind names
                asked += 1
            out.append(entry)
        elif k == "shared":
            out.append({"type": "shared", "text": clip(e["text"])})
        elif k == "assistant":
            out.append({"type": "assistant", "text": e["text"], "at": e.get("ts")})
        elif k == "reasoning":
            out.append({"type": "thought", "text": e["text"], "at": e.get("ts")})
        elif k == "finish":
            out.append({"type": "finish", "summary": e["summary"], "at": e.get("ts")})
        elif k == "edit":
            keys = ("tokens_before", "tokens_after_est", "before", "after", "viewed", "images_before", "images_after")
            out.append(edit_event({key: e.get(key) for key in keys}, bool(e.get("you"))))
        elif k in ("compaction", "compaction_failed"):
            out.append({"type": "compaction", "note": ui.compaction_note(e)})
        elif k == "interrupt":
            if out and out[-1]["type"] == "assistant":
                out[-1]["cut"] = True  # what the model was writing when it was stopped
            out.append({"type": "interrupt", "at": e.get("ts")})
        elif k == "refusal":
            out.append({"type": "turn_end", "status": "stopped_refusal", "summary": ""})
        elif k == "turn_end":
            out.append({"type": "turn_end", "status": e["status"], "summary": e["summary"], "at": e.get("ts")})
        elif k == "changes":
            out.append({"type": "changes", "files": e["files"], "commit": e.get("commit"), "to": e.get("to")})
        elif k in ("bash", "apply_patch", "view_image"):
            r = e.get("result") or {}
            args = e["args"] if "_truncated" not in e["args"] else {"command": e["args"]["_truncated"]}
            entry = {
                "type": "tool",
                "name": k,
                "args": args,
                "done": bool(r),
                "ok": True,
                "status": "",
                "at": r.get("ts"),
            }
            if k == "bash" and r:
                took = f"{float(r.get('duration_s') or 0):.1f}s"
                ok = r.get("exit_code") == 0 and not r.get("killed")
                entry.update(
                    output=clip(export.bash_output(e).rstrip("\n")),
                    ok=ok,
                    status=(
                        f"killed after {took}"
                        if r.get("killed")
                        else took
                        if ok
                        else f"exit {r.get('exit_code')} · {took}"
                    ),
                )
            elif not r:
                entry.update(ok=False, status="stopped" if e.get("stopped") else "no result")
            out.append(entry)
    return out


said_item = ui.said_item


class Controller:
    def __init__(self, session_dir: Path, cwd: Path) -> None:
        self.dir, self.cwd = session_dir, cwd
        self.agent = Agent(session_dir)
        self.agent.log_to_stderr = False
        self.agent.observer = self.observe
        self.agent.steerable = True  # someone types here: a message can steer a running response
        hooks.attach(self.agent, session_dir, cwd)
        resumed = bool(self.agent.start())
        self.fresh = not resumed or not self.agent.items
        self.snaps = Snapshots(session_dir, Path(self.agent.cfg.get("workdir") or cwd))
        self.listeners: list[Callable[[dict[str, Any]], Any]] = []
        self.lock = threading.RLock()
        self.busy = False
        self.stopping = False
        self._interrupted_event: dict[str, Any] | None = None
        self.worker: threading.Thread | None = None
        self.queued: list[str] = []
        self.waiting: list[dict[str, Any]] = []
        self.deferred: list[tuple[str, list[tuple[str, bytes]]]] = []
        self.tail: threading.Event | None = None  # set to stop reading the running command's output
        self._last_snap: threading.Event | None = None  # latest background snapshot, awaited by undo/rewind/branch
        self.titling = False
        self._said, self._said_at = "", -1  # the reply being streamed, and the items before it
        # Another fhl process (the terminal, a second server) may run a turn of this session: it holds the
        # session's lock, and what it does goes into the journal. A watcher follows it for an interface.
        self.elsewhere = self.locked_elsewhere()
        self.journal_size = self._journal_size()  # how much of the journal this process has accounted for
        self.closed = False
        self.mcp_names: list[str] | None = None
        self.mcp_refresh: str | None = None
        threading.Thread(target=self.watch, name="fhl-watch", daemon=True).start()

    # ---- what listeners get --------------------------------------------------------------------------------------- #
    def emit(self, event: dict[str, Any]) -> None:
        with self.lock:
            listeners = list(self.listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception:  # noqa: BLE001, S110  (an interface that went away must not stop the turn)
                pass

    # ---- another process at work on this session ------------------------------------------------------------------ #
    def _journal_size(self) -> int:
        try:
            return (self.dir / "log" / "journal.jsonl").stat().st_size
        except OSError:
            return 0

    def locked_elsewhere(self) -> bool:
        """Whether another fhl process runs a turn of this session now: it holds the session's lock. Looked at
        with a shared lock let go at once, and only when there is reason to (see watch), since the other process
        could not take the lock in the moment this one holds it."""
        if fcntl is None or self.busy:
            return False
        try:
            fd = os.open(self.agent.state_dir / "session.lock", os.O_RDONLY)
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return True
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        finally:
            os.close(fd)

    def mine(self) -> None:
        """What this process wrote to the journal is not another's work."""
        self.journal_size = self._journal_size()

    def watch(self) -> None:
        """Follow another process's turn: when the journal grows while nothing runs here, an interface gets the session
        again as it now is ("external"), with whether that turn still runs; once it ends, this agent takes up its
        transcript, so the next message here goes on from it."""
        while not self.closed:
            time.sleep(WATCH_EVERY_S)
            if self.busy:
                continue
            size = self._journal_size()
            if size == self.journal_size and not self.elsewhere:
                continue
            was = self.elsewhere
            now = self.locked_elsewhere()
            if size == self.journal_size and now == was:
                continue
            with self.lock:
                if self.busy or self.closed:
                    continue
                try:
                    shown = history(self.dir)
                except OSError, ValueError:  # a line half written as it was read: looked at again next time
                    continue
                self.journal_size = size
                self.elsewhere = now
                if not now:
                    self.agent.sync()
                    self.fresh = self.fresh and not self.agent.items
                self.emit({"type": "external", "history": shown, "done": was and not now})

    def observe(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "model_call":
            self._said, self._said_at = "", len(self.agent.items)
            self.emit({"type": "model_call", "turn": data.get("turn")})
        elif kind == "stream":
            event, d = data["event"], data["data"]
            if event == "response.output_text.delta":
                self._said += d.get("delta", "")
                self.emit({"type": "text", "delta": d.get("delta", "")})
            elif event == "response.reasoning_summary_text.delta":
                self.emit({"type": "reasoning", "delta": d.get("delta", "")})
            elif event in ("response.output_item.done", "response.completed", "response.reasoning_summary_part.done"):
                self.emit({"type": "block_end"})
        elif kind == "tool_start":
            self.emit({"type": "tool_start", "name": data["name"], "args": data["args"]})
            if data["name"] == "bash":
                self.follow_output()
        elif kind == "tool_end":
            if self.tail:
                self.tail.set()
            output, ok, status = str(data["result"]), True, ""
            if data["name"] == "bash":
                output, ok, status = ui.bash_parts(output)
            self.emit({"type": "tool_end", "name": data["name"], "output": clip(output), "ok": ok, "status": status})
        elif kind == "compaction_start":
            self.emit({"type": kind})
        elif kind in ("compaction", "compaction_failed"):
            self.emit({"type": "compaction", "note": ui.compaction_note(data)})
        elif kind == "transcript_edit":
            self.emit(edit_event(data, data.get("when") == "between turns"))
        elif kind == "delivered":
            text = str(data.get("text", ""))
            with self.lock:
                entry = self.forget_waiting(text, "steer")
                pictures = [
                    export.store_image(self.dir, base64.b64decode(p["image_url"].split(",", 1)[1])).name
                    for p in data.get("images", [])
                ]
            self.emit(
                {
                    "type": "user",
                    "text": text,
                    "queued": True,
                    "queue_id": entry.get("id") if entry else None,
                    "images": len(pictures),
                    "pictures": pictures,
                }
            )
        elif kind == "retry":
            self._said = ""  # the call streams the whole reply again
            self.emit({"type": "retry", **data})
        elif kind == "transport_fallback":
            self._said = ""
            self.emit({"type": kind, **data})

    def follow_output(self) -> None:
        """While a command runs, pass on what it prints. The runtime writes a command's output to a file of its own
        as it comes; that file is read here, so the runtime does not have to know anybody is watching."""
        out_dir = self.agent.out_dir
        try:
            before = set(os.listdir(out_dir))
        except OSError:
            return
        stop = self.tail = threading.Event()

        def read() -> None:
            path, sent, skipped = None, 0, False
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            while sent < OUTPUT_MAX:
                done = stop.wait(TAIL_EVERY_S)
                if path is None:
                    try:
                        new = sorted(set(os.listdir(out_dir)) - before)
                    except OSError:
                        new = []
                    path = out_dir / new[-1] if new else None
                if path is not None:
                    try:
                        with open(path, "rb") as f:
                            f.seek(decoder_pos[0])
                            raw = f.read(OUTPUT_MAX * 4)
                    except OSError:
                        raw = b""
                    decoder_pos[0] += len(raw)
                    text = decoder.decode(raw)
                    if not skipped and "\n" in text:  # the file's first line is the command itself
                        text, skipped = text.split("\n", 1)[1], True
                    elif not skipped:
                        text = ""
                    if text and not done:
                        sent += len(text)
                        self.emit({"type": "tool_output", "delta": text})
                if done:
                    return

        decoder_pos = [0]
        threading.Thread(target=read, name="fhl-tail", daemon=True).start()

    # ---- turns ---------------------------------------------------------------------------------------------------- #
    def send(self, text: str, images: list[tuple[str, bytes]] | None = None, mode: str = "steer") -> str:
        """Start a turn, steer the running one, or defer a separate turn until it finishes.
        Returns "started" or "queued". Raises ControlError when there is nothing to sign a request with."""
        if mode not in ("steer", "queue"):
            raise ControlError("Message mode must be steer or queue.")
        text = text.strip()
        if not text and not images:
            raise ControlError("The message is empty.")
        text = text or "(see the image)"
        with self.lock:
            if self.busy:
                parts = [image_part(data) for _, data in images or []]
                attachments = [
                    {"name": name, "picture": export.store_image(self.dir / ".state" / "queue", data).name}
                    for name, data in images or []
                ]
                self.queued.append(text)
                self.waiting.append({"id": uuid.uuid4().hex, "text": text, "mode": mode, "images": attachments})
                if mode == "queue":
                    self.deferred.append((text, list(images or [])))
                else:
                    self.agent.queue_message(text, [p for p in parts if p])
                self.emit({"type": "queue_changed"})
                return "queued"
            if self.locked_elsewhere():
                self.elsewhere = True
                raise ControlError(
                    "The model is working on this session in another fhl window or terminal. "
                    "Your message stays in the input: send it once that turn is done."
                )
            problem = fhl_config.credentials_problem(self.agent.cfg)
            if problem:
                raise ControlError(problem)
            self.agent.reset_cancel()
            self.stopping = False
            self.busy = True
        self.emit({"type": "user", "text": text, "images": len(images or []), "n": self.asked_count()})
        self.worker = threading.Thread(target=self.work, args=(text, images or []), name="fhl-turn", daemon=True)
        self.worker.start()
        return "started"

    def forget_waiting(self, text: str, mode: str, latest: bool = False) -> dict[str, Any] | None:
        """Delivery and withdrawal must not consume an identical message queued in the other mode."""
        indices = range(len(self.waiting) - 1, -1, -1) if latest else range(len(self.waiting))
        entry = next(
            (
                self.waiting.pop(i)
                for i in indices
                if self.waiting[i]["text"] == text and self.waiting[i]["mode"] == mode
            ),
            None,
        )
        if entry is not None and text in self.queued:
            self.queued.remove(text)
        return entry

    def unqueue(self, text: str, queue_id: str = "") -> None:
        """An ID identifies a particular follow-up even when several have identical text."""
        with self.lock:
            entry = next((e for e in self.waiting if e["id"] == queue_id), None) if queue_id else None
            if queue_id and entry is None:
                raise ControlError("The model has read it already.")
            if entry is not None:
                text = entry["text"]
            if entry is None or entry["mode"] == "queue":
                deferred = [e for e in self.waiting if e["mode"] == "queue"]
                index = next(
                    (
                        i
                        for i in range(len(self.deferred) - 1, -1, -1)
                        if (deferred[i]["id"] == queue_id if queue_id else self.deferred[i][0] == text)
                    ),
                    None,
                )
                if index is not None:
                    del self.deferred[index]
                    removed = deferred[index] if index < len(deferred) else None
                    if removed:
                        self.waiting.remove(removed)
                    self.queued.remove(text)
                    self.emit({"type": "unqueued", "text": text, "queue_id": removed["id"] if removed else None})
                    return
            if entry is not None:
                matches = [e for e in self.waiting if e["mode"] == "steer" and e["text"] == text]
                if matches[-1] is not entry:
                    raise ControlError("Take back the newest matching message first.")
            if text not in self.queued or not self.agent.unqueue(text):
                raise ControlError("The model has read it already.")
            removed = self.forget_waiting(text, "steer", latest=True)
            self.emit({"type": "unqueued", "text": text, "queue_id": removed["id"] if removed else None})

    def name(self) -> None:
        """The session's name, from its first exchange, when the person has not given it one."""
        title = session.auto_title(self.dir)
        if title:
            self.emit({"type": "title", "title": title})

    def asked(self) -> list[dict[str, Any]]:
        """The messages the person sent as turns (not the ones delivered mid-turn), oldest first."""
        return [e for e in export.timeline(self.dir) if e["kind"] == "user" and not e.get("queued")]

    def asked_count(self) -> int:
        """How many messages the person sent as turns, without rebuilding the timeline."""
        return export.asked_count(self.dir)

    def work(self, text: str, images: list[tuple[str, bytes]]) -> None:
        try:
            message: str | None = text
            while message:
                if not self.turn(message, images):
                    break
                with self.lock:
                    leftovers = self.agent.take_pending(limit=1)
                    message, parts = leftovers[0] if leftovers else (None, [])
                    mode = "steer"
                    images = [("image", base64.b64decode(p["image_url"].split(",", 1)[1])) for p in parts]
                    if message is None and self.deferred:
                        message, images = self.deferred.pop(0)
                        mode = "queue"
                        parts = [image_part(data) for _, data in images]
                        parts = [p for p in parts if p]
                    if message:
                        entry = self.forget_waiting(message, mode)
                        self.emit(
                            {
                                "type": "user",
                                "text": message,
                                "images": len(images),
                                "queue_id": entry.get("id") if entry else None,
                                "pics": [p["image_url"] for p in parts],
                                "n": self.asked_count(),
                            }
                        )
                    else:
                        break
        finally:
            if self.tail:
                self.tail.set()
            with self.lock:
                self.mine()
                self.busy = False
                self.stopping = False
                if self.deferred:
                    # A failed turn must not silently discard the follow-ups it never started.
                    self.emit(
                        {
                            "type": "returned",
                            "texts": [text for text, _ in self.deferred],
                            "images": [
                                {
                                    "name": name,
                                    "data": base64.b64encode(data).decode("ascii"),
                                    "url": (image_part(data) or {}).get("image_url"),
                                }
                                for _, images in self.deferred
                                for name, data in images
                            ],
                        }
                    )
                self.queued.clear()
                self.waiting.clear()
                self.deferred.clear()
                # A visible "Stopped" receipt must mean rewind is safe, not that cleanup is still busy.
                stopped, self._interrupted_event = self._interrupted_event, None
                if stopped is not None:
                    self.emit(stopped)
                self.emit({"type": "idle"})

    def turn(self, text: str, images: list[tuple[str, bytes]]) -> bool:
        self.agent.sync()  # turns run meanwhile by another fhl on this session come first
        asked, at, sent = text, len(self.agent.items), time.time()
        tools_before = self.agent.meta["tool_calls"]
        entry = {"items": at, "commit": None, "text": asked[:4000], "time": sent}
        slot: int | None = None
        snap: dict[str, str | None] = {}

        def record(commit: str | None) -> None:
            with self.lock:
                snap["commit"] = commit
                records = self.messages()
                if slot is None:
                    self.save_messages(records + [{**entry, "commit": commit}])
                    return
                # The reply finished first. Only fill in its own placeholder, never a later message's.
                if commit and slot < len(records) and records[slot] == entry:
                    records[slot]["commit"] = commit
                    self.save_messages(records)
            if commit:
                self.snaps.finish(commit, commit)

        def finish_text() -> None:
            # Whichever finishes last closes the checkpoint. No command ran, so later edits are never this turn's.
            nonlocal slot
            with self.lock:
                if "commit" not in snap:
                    # Session ordering and rewind need this message as soon as the reply goes idle.
                    records = self.messages()
                    slot = len(records)
                    self.save_messages(records + [entry])
                commit = snap.get("commit")
            if commit:
                self.snaps.finish(commit, commit)

        # Consecutive replies may finish before their checkpoints. Keep the records in message order without
        # delaying the next model call; commands still wait for their own checkpoint.
        ready = self.snaps.checkpoint_async(asked.splitlines()[0][:80], record, after=self._last_snap)
        self._last_snap = ready
        self.agent.tools_gate = ready
        parts = []
        for _, data in images:
            export.store_image(self.dir, data)
            parts.append(image_part(data))
        if self.fresh:
            trusted = self.agent.cfg.get("project_instructions", True) is not False
            text = session.context_block(self.cwd, project=trusted, mcp_names=self.mcp_names) + text
            self.fresh = False
        elif self.mcp_refresh is not None:
            text = self.mcp_refresh + "\n\n" + text
        self.mcp_refresh = None
        t0 = time.time()
        kept: dict[str, Any] | None = None

        def stopped() -> None:
            # Run by submit() while it still holds the session lock: saved after that, this could replace the turn
            # another window had started meanwhile.
            # The part of a reply on screen when it was stopped stays in the conversation, for the model too: what
            # the person read and answers is what the model goes on from. A call that had ended put its own there.
            nonlocal kept
            cut = self._said.strip() if len(self.agent.items) == self._said_at else ""
            kept = said_item(self.agent.provider.name, cut) if cut else None
            if kept:
                self.agent.journal("assistant", text=cut)
            self.agent.interrupted()
            if kept:
                self.agent.items.append(kept)
                self.agent.save_transcript()
                self.agent.save_meta()

        try:
            status, summary = self.agent.submit(text, [p for p in parts if p], clear_cancel=False, on_cancel=stopped)
        except Cancelled, KeyboardInterrupt:
            self._said = ""
            pending = self.agent.take_pending()
            with self.lock:
                deferred, self.deferred = self.deferred, []
            pending += [(text, [p for _, data in images if (p := image_part(data))]) for text, images in deferred]
            dropped = [text for text, _ in pending]
            returned_images = [
                {"name": "image", "data": p["image_url"].split(",", 1)[1], "url": p["image_url"]}
                for _, parts in pending
                for p in parts
            ]
            # Never block stop on an unfinished initial snapshot, and skip diffing when no tool ran in this turn.
            if ready.is_set() and self.agent.meta["tool_calls"] > tools_before:
                self.report_changes(snap.get("commit"))
            else:
                finish_text()
            # the person's own messages as typed go back to the input (not_sent also holds shared `!` output)
            self._interrupted_event = {
                "type": "turn_end",
                "status": "interrupted",
                "summary": "",
                "not_sent": dropped,
                "give_back": list(self.queued),
                "returned_images": returned_images,
                "kept": bool(kept),
            }
            return False
        except SessionBusy:
            ready.wait()
            # taken by another process just now: the message was not sent, and goes back to the input
            self.elsewhere = True
            self.emit(
                {
                    "type": "turn_end",
                    "status": "error",
                    "not_sent": [asked],
                    "give_back": [asked],
                    "summary": "The model is working on this session in another fhl window or terminal; "
                    "your message was not sent.",
                }
            )
            return False
        except Exception as exc:  # noqa: BLE001
            ready.wait()
            self.report_changes(snap.get("commit"))
            self.emit({"type": "turn_end", "status": "error", "summary": repr(exc)})
            return False
        finally:
            self.agent.tools_gate = None
        if self.agent.meta["tool_calls"] > tools_before:
            ready.wait()
            self.report_changes(snap.get("commit"))
        else:
            finish_text()
        elapsed_s = round(time.time() - t0, 1)
        self.emit(
            {
                "type": "turn_end",
                "status": status,
                "summary": summary if status != "replied" else "",
                "elapsed_s": elapsed_s,
            }
        )
        hooks.run_event(
            "post_turn",
            {"session": self.dir.name, "cwd": str(self.cwd), "status": status, "elapsed_s": elapsed_s},
            cwd=self.cwd,
            blocking=False,
        )
        if status in ("replied", "done") and not self.titling and session.auto_titles():
            self.titling = True  # one try per session opened: a failed one is not repeated
            threading.Thread(target=self.name, name="fhl-title", daemon=True).start()
        return status in ("replied", "done")

    def report_changes(self, commit: str | None) -> None:
        """After a turn: which files it changed, kept in the journal so the conversation shows it again later."""
        if not commit or self.snaps.disabled:
            return
        try:
            found = self.snaps.diff(commit, max_chars=0)
            self.snaps.finish(commit, found["to"])
        except SnapshotError:
            return
        if found["files"]:
            self.agent.journal("changes", files=found["files"][:200], commit=commit, to=found["to"])
            self.emit({"type": "changes", "files": found["files"][:200], "commit": commit, "to": found["to"]})

    def messages(self) -> list[dict[str, Any]]:
        try:
            return json.loads((self.dir / "messages.json").read_text(encoding="utf-8"))
        except FileNotFoundError, ValueError:
            return []

    def save_messages(self, records: list[dict[str, Any]]) -> None:
        """messages.json, as the terminal interface keeps it: what a rewind and an undo go back to."""
        fhl_config._atomic_write_json(self.dir / "messages.json", records)

    def interrupt(self) -> None:
        with self.lock:
            if not self.busy:
                return
            first = not self.stopping
            self.stopping = True
        if first:
            self.emit({"type": "stopping"})
        self.agent.cancel()

    # ---- the person's own commands -------------------------------------------------------------------------------- #
    IMAGE_FILE_MAX = 20_000_000

    def image_file(self, raw: str) -> tuple[bytes, str]:
        """An image the model shows in a reply (`![...](path)`): read for an interface, but only an image (by its bytes),
        and only from the working directory, its Git worktrees, the session or the temp directories, so a reply
        cannot put an unrelated file of the machine on the interface."""
        import tempfile

        from fhl import workbench
        from fhl.runtime.agent import image_mime

        workdir = Path(self.agent.cfg.get("workdir") or self.cwd).expanduser().resolve()
        path = Path(raw.removeprefix("file://")).expanduser()
        path = (path if path.is_absolute() else workdir / path).resolve()
        roots = {workdir.resolve(), self.dir.resolve(), Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve()}
        if not path.is_file() or (
            not any(path == r or r in path.parents for r in roots) and not workbench.in_related_worktree(workdir, path)
        ):
            raise ControlError("No such image here.")
        if path.stat().st_size > self.IMAGE_FILE_MAX:
            raise ControlError("The image is too large to show.")
        data = path.read_bytes()
        kind = image_mime(data)
        if not kind:
            raise ControlError("That is not an image.")
        return data, kind
