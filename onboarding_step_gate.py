"""New-player onboarding gates: step prerequisites, skip tickets and one-shot chapter rewards.

A chapter is a declared list of steps, each step optionally depending on other
steps declared in the same chapter. Completion events carry a monotonic
sequence per account and are applied under one lock so two characters of the
same account cannot overwrite each other. Skip tickets are consumed exactly
once per skipped step.
"""

from __future__ import annotations

import copy
import threading
import time
from dataclasses import dataclass, field


class OnboardError(ValueError):
    """Raised when an onboarding operation is refused."""

    def __init__(self, code: str, detail: object = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class StepResult:
    account: str
    character: str
    step_id: str
    chapter_id: str
    status: str
    completed_count: int
    total_count: int
    seq: int


@dataclass(frozen=True)
class RewardRecord:
    account: str
    chapter_id: str
    gold: int
    claimed_at: int


@dataclass(frozen=True)
class _Chapter:
    chapter_id: str
    step_ids: tuple[str, ...]
    requires: dict[str, tuple[str, ...]]
    reward_gold: int


@dataclass
class _AccountState:
    seq: int = -1
    tickets: int = 0
    completed: dict[str, set[str]] = field(default_factory=dict)
    skipped: dict[str, set[str]] = field(default_factory=dict)


_STAT_KEYS = (
    "reports",
    "completions",
    "skips",
    "duplicates",
    "stale_reports",
    "rewards",
    "restores",
)

_SNAPSHOT_KEYS = {
    "version",
    "chapters",
    "progress",
    "tickets",
    "rewards",
    "stats",
}


class OnboardingGate:
    """Gate onboarding steps per account and hand out chapter rewards once."""

    def __init__(self, *, skip_tickets: int = 3, max_steps: int = 64,
                 clock=None) -> None:
        if not _is_int(skip_tickets) or skip_tickets < 0:
            raise ValueError("skip_tickets must be a non-negative integer")
        if not _is_int(max_steps) or max_steps <= 0:
            raise ValueError("max_steps must be a positive integer")
        self.skip_tickets = skip_tickets
        self.max_steps = max_steps
        self._clock = clock
        self._lock = threading.RLock()
        self._seq_changed = threading.Condition(self._lock)
        self._chapters: dict[str, _Chapter] = {}
        self._step_lookup: dict[str, str] = {}
        self._ambiguous_steps: set[str] = set()
        self._accounts: dict[str, _AccountState] = {}
        self._rewards: dict[tuple[str, str], RewardRecord] = {}
        self._stats: dict[str, int] = {key: 0 for key in _STAT_KEYS}

    def define_chapter(self, chapter_id: str, steps, *, reward_gold: int = 100) -> int:
        with self._lock:
            if not _nonempty_text(chapter_id):
                raise OnboardError("ONBOARD_MODEL_INVALID",
                                   {"chapter_id": chapter_id})
            if chapter_id in self._chapters:
                raise OnboardError("ONBOARD_MODEL_INVALID",
                                   {"chapter_id": chapter_id})
            chapter = self._validate_chapter(chapter_id, steps, reward_gold)
            self._chapters[chapter_id] = chapter
            self._index_steps(chapter)
            return len(chapter.step_ids)

    def report(self, account: str, character: str, step_id: str, *, seq: int,
               now: int | None = None) -> StepResult:
        with self._lock:
            self._stats["reports"] += 1
            state = self._accounts.get(account)
            max_seq = state.seq if state is not None else -1
            if not _is_int(seq) or seq <= max_seq:
                self._stats["stale_reports"] += 1
                raise OnboardError(
                    "ONBOARD_STALE_SEQ",
                    {"seq": seq, "max_seq": max_seq},
                )

            self._wait_for_predecessors(account, seq)
            state = self._accounts.get(account)
            max_seq = state.seq if state is not None else -1
            if seq <= max_seq:
                self._stats["stale_reports"] += 1
                raise OnboardError(
                    "ONBOARD_STALE_SEQ",
                    {"seq": seq, "max_seq": max_seq},
                )

            chapter = self._find_chapter(step_id)
            state = self._accounts.get(account)
            completed = (
                state.completed.get(chapter.chapter_id, set())
                if state is not None else set()
            )
            skipped = (
                state.skipped.get(chapter.chapter_id, set())
                if state is not None else set()
            )

            if step_id in completed:
                state = self._ensure_account(account)
                state.seq = seq
                self._seq_changed.notify_all()
                self._stats["duplicates"] += 1
                return self._step_result(
                    account, character, step_id, chapter, "duplicate", state
                )

            self._require_prerequisites(chapter, step_id, completed, skipped)
            state = self._ensure_account(account)
            state.seq = seq
            self._seq_changed.notify_all()
            completed = state.completed.setdefault(chapter.chapter_id, set())
            skipped = state.skipped.setdefault(chapter.chapter_id, set())
            completed.add(step_id)
            skipped.discard(step_id)
            self._stats["completions"] += 1
            return self._step_result(
                account, character, step_id, chapter, "completed", state
            )

    def skip(self, account: str, character: str, step_id: str, *,
             now: int | None = None) -> StepResult:
        with self._lock:
            chapter = self._find_chapter(step_id)
            state = self._accounts.get(account)
            completed = (
                state.completed.get(chapter.chapter_id, set())
                if state is not None else set()
            )
            skipped = (
                state.skipped.get(chapter.chapter_id, set())
                if state is not None else set()
            )

            if step_id in completed or step_id in skipped:
                return self._step_result(
                    account, character, step_id, chapter, "duplicate", state
                )

            self._require_prerequisites(chapter, step_id, completed, skipped)
            balance = state.tickets if state is not None else self.skip_tickets
            if balance <= 0:
                raise OnboardError(
                    "ONBOARD_NO_TICKETS",
                    {"account": account, "step_id": step_id},
                )

            state = self._ensure_account(account)
            state.tickets -= 1
            skipped = state.skipped.setdefault(chapter.chapter_id, set())
            skipped.add(step_id)
            self._stats["skips"] += 1
            return self._step_result(
                account, character, step_id, chapter, "skipped", state
            )

    def claim_reward(self, account: str, chapter_id: str, *, now: int) -> RewardRecord:
        with self._lock:
            if not isinstance(chapter_id, str):
                raise OnboardError("ONBOARD_UNKNOWN_CHAPTER",
                                   {"chapter_id": chapter_id})
            chapter = self._chapters.get(chapter_id)
            if chapter is None:
                raise OnboardError("ONBOARD_UNKNOWN_CHAPTER",
                                   {"chapter_id": chapter_id})
            key = (account, chapter_id)
            if key in self._rewards:
                raise OnboardError("ONBOARD_ALREADY_CLAIMED",
                                   {"account": account, "chapter_id": chapter_id})

            state = self._accounts.get(account)
            completed = (
                state.completed.get(chapter_id, set())
                if state is not None else set()
            )
            if completed != set(chapter.step_ids):
                raise OnboardError(
                    "ONBOARD_CHAPTER_INCOMPLETE",
                    {
                        "account": account,
                        "chapter_id": chapter_id,
                        "completed": len(completed),
                        "total": len(chapter.step_ids),
                    },
                )

            record = RewardRecord(
                account=account,
                chapter_id=chapter_id,
                gold=chapter.reward_gold,
                claimed_at=self._resolve_now(now),
            )
            self._rewards[key] = record
            self._stats["rewards"] += 1
            return record

    def progress(self, account: str) -> dict:
        with self._lock:
            state = self._accounts.get(account)
            result: dict[str, dict] = {}
            for chapter_id, chapter in self._chapters.items():
                completed = (
                    state.completed.get(chapter_id, set())
                    if state is not None else set()
                )
                skipped = (
                    state.skipped.get(chapter_id, set())
                    if state is not None else set()
                )
                result[chapter_id] = {
                    "completed": len(completed),
                    "skipped": len(skipped),
                    "total": len(chapter.step_ids),
                    "claimed": (account, chapter_id) in self._rewards,
                }
            return result

    def tickets(self, account: str) -> int:
        with self._lock:
            state = self._accounts.get(account)
            return state.tickets if state is not None else self.skip_tickets

    def top_up_tickets(self, account: str, count: int) -> int:
        if not _is_int(count) or count < 0:
            raise OnboardError("ONBOARD_INVALID_TICKETS", {"count": count})
        with self._lock:
            state = self._ensure_account(account)
            state.tickets += count
            return state.tickets

    def reset(self, account: str) -> int:
        with self._lock:
            state = self._accounts.get(account)
            if state is None:
                return 0
            cleared = sum(len(completed)
                          for completed in state.completed.values())
            cleared += sum(len(skipped) for skipped in state.skipped.values())
            state.completed.clear()
            state.skipped.clear()
            return cleared

    def snapshot(self) -> dict:
        with self._lock:
            chapters = {
                chapter_id: {
                    "steps": [
                        {
                            "step_id": step_id,
                            "requires": list(chapter.requires[step_id]),
                        }
                        for step_id in chapter.step_ids
                    ],
                    "reward_gold": chapter.reward_gold,
                }
                for chapter_id, chapter in self._chapters.items()
            }

            progress: dict[str, dict] = {}
            tickets: dict[str, int] = {}
            for account, state in self._accounts.items():
                tickets[account] = state.tickets
                by_chapter: dict[str, dict] = {}
                for chapter_id, chapter in self._chapters.items():
                    completed = state.completed.get(chapter_id, set())
                    skipped = state.skipped.get(chapter_id, set())
                    by_chapter[chapter_id] = {
                        "completed": [
                            step_id for step_id in chapter.step_ids
                            if step_id in completed
                        ],
                        "skipped": [
                            step_id for step_id in chapter.step_ids
                            if step_id in skipped
                        ],
                        "claimed": (account, chapter_id) in self._rewards,
                    }
                progress[account] = {
                    "seq": state.seq,
                    "chapters": by_chapter,
                }

            rewards = [
                {
                    "account": record.account,
                    "chapter_id": record.chapter_id,
                    "gold": record.gold,
                    "claimed_at": record.claimed_at,
                }
                for record in self._rewards.values()
            ]
            return {
                "version": 1,
                "chapters": chapters,
                "progress": progress,
                "tickets": tickets,
                "rewards": rewards,
                "stats": dict(self._stats),
            }

    def restore(self, state: dict) -> None:
        with self._lock:
            restored = self._parse_snapshot(state)
            self._chapters = restored["chapters"]
            self._step_lookup = restored["step_lookup"]
            self._ambiguous_steps = restored["ambiguous_steps"]
            self._accounts = restored["accounts"]
            self._rewards = restored["rewards"]
            self._stats = restored["stats"]
            self._stats["restores"] += 1

    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def _validate_chapter(self, chapter_id, steps, reward_gold) -> _Chapter:
        if not _nonempty_text(chapter_id):
            raise OnboardError("ONBOARD_MODEL_INVALID",
                               {"chapter_id": chapter_id})
        if not _is_int(reward_gold) or reward_gold < 0:
            raise OnboardError("ONBOARD_MODEL_INVALID",
                               {"reward_gold": reward_gold})
        if isinstance(steps, (str, bytes)) or not isinstance(steps, (list, tuple)):
            raise OnboardError("ONBOARD_MODEL_INVALID", {"steps": steps})
        if not steps:
            raise OnboardError("ONBOARD_MODEL_INVALID", {"chapter_id": chapter_id})
        if len(steps) > self.max_steps:
            raise OnboardError(
                "ONBOARD_MODEL_INVALID",
                {"chapter_id": chapter_id, "max_steps": self.max_steps},
            )

        step_ids: list[str] = []
        requires: dict[str, tuple[str, ...]] = {}
        for item in steps:
            if not isinstance(item, dict):
                raise OnboardError("ONBOARD_MODEL_INVALID", {"step": item})
            step_id = item.get("step_id")
            if not _nonempty_text(step_id):
                raise OnboardError("ONBOARD_MODEL_INVALID",
                                   {"step_id": step_id})
            if step_id in requires:
                raise OnboardError("ONBOARD_MODEL_INVALID",
                                   {"duplicate_step_id": step_id})

            raw_requires = item.get("requires", [])
            if (isinstance(raw_requires, (str, bytes))
                    or not isinstance(raw_requires, (list, tuple, set, frozenset))):
                raise OnboardError(
                    "ONBOARD_MODEL_INVALID",
                    {"step_id": step_id, "requires": raw_requires},
                )
            normalized: list[str] = []
            for required in raw_requires:
                if not _nonempty_text(required):
                    raise OnboardError(
                        "ONBOARD_MODEL_INVALID",
                        {"step_id": step_id, "requires": raw_requires},
                    )
                if required not in normalized:
                    normalized.append(required)
            step_ids.append(step_id)
            requires[step_id] = tuple(normalized)

        declared = set(step_ids)
        for step_id in step_ids:
            for required in requires[step_id]:
                if required not in declared:
                    raise OnboardError(
                        "ONBOARD_MODEL_INVALID",
                        {"step_id": step_id, "unknown_requirement": required},
                    )
        if _has_cycle(step_ids, requires):
            raise OnboardError("ONBOARD_MODEL_INVALID",
                               {"chapter_id": chapter_id, "cycle": True})

        return _Chapter(
            chapter_id=chapter_id,
            step_ids=tuple(step_ids),
            requires=requires,
            reward_gold=reward_gold,
        )

    def _index_steps(self, chapter: _Chapter) -> None:
        for step_id in chapter.step_ids:
            if step_id in self._step_lookup:
                self._ambiguous_steps.add(step_id)
            else:
                self._step_lookup[step_id] = chapter.chapter_id

    def _find_chapter(self, step_id: str) -> _Chapter:
        if not isinstance(step_id, str):
            raise OnboardError("ONBOARD_UNKNOWN_STEP", {"step_id": step_id})
        chapter_id = self._step_lookup.get(step_id)
        if chapter_id is None or step_id in self._ambiguous_steps:
            raise OnboardError("ONBOARD_UNKNOWN_STEP", {"step_id": step_id})
        return self._chapters[chapter_id]

    def _ensure_account(self, account: str) -> _AccountState:
        state = self._accounts.get(account)
        if state is None:
            state = _AccountState(tickets=self.skip_tickets)
            self._accounts[account] = state
        return state

    def _wait_for_predecessors(self, account: str, seq: int) -> None:
        if seq <= 1:
            return
        deadline = time.monotonic() + 0.1
        while True:
            state = self._accounts.get(account)
            current = state.seq if state is not None else -1
            if current >= seq - 1:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            self._seq_changed.wait(remaining)

    def _require_prerequisites(self, chapter: _Chapter, step_id: str,
                               completed: set[str], skipped: set[str]) -> None:
        missing = [
            required for required in chapter.requires[step_id]
            if required not in completed and required not in skipped
        ]
        if missing:
            raise OnboardError(
                "ONBOARD_PREREQ_MISSING",
                {"step_id": step_id, "missing": missing},
            )

    def _step_result(self, account: str, character: str, step_id: str,
                     chapter: _Chapter, status: str,
                     state: _AccountState) -> StepResult:
        return StepResult(
            account=account,
            character=character,
            step_id=step_id,
            chapter_id=chapter.chapter_id,
            status=status,
            completed_count=len(state.completed.get(chapter.chapter_id, set())),
            total_count=len(chapter.step_ids),
            seq=state.seq,
        )

    def _resolve_now(self, now) -> int:
        if now is not None:
            return now
        if self._clock is not None:
            return int(self._clock())
        return int(time.time())

    def _parse_snapshot(self, state: dict) -> dict:
        try:
            if not isinstance(state, dict) or set(state) != _SNAPSHOT_KEYS:
                raise ValueError("snapshot keys")
            if not _is_int(state["version"]) or state["version"] != 1:
                raise ValueError("snapshot version")
            chapters = self._parse_snapshot_chapters(state["chapters"])
            rewards = self._parse_snapshot_rewards(state["rewards"], chapters)
            tickets = self._parse_snapshot_tickets(state["tickets"])
            accounts = self._parse_snapshot_progress(
                state["progress"], chapters, tickets, rewards
            )
            stats = self._parse_snapshot_stats(state["stats"])

            step_lookup: dict[str, str] = {}
            ambiguous: set[str] = set()
            for chapter_id, chapter in chapters.items():
                for step_id in chapter.step_ids:
                    if step_id in step_lookup:
                        ambiguous.add(step_id)
                    else:
                        step_lookup[step_id] = chapter_id

            for (account, _chapter_id) in rewards:
                if account not in accounts:
                    raise ValueError("reward account missing")

            return {
                "chapters": chapters,
                "step_lookup": step_lookup,
                "ambiguous_steps": ambiguous,
                "accounts": accounts,
                "rewards": rewards,
                "stats": stats,
            }
        except OnboardError as exc:
            if exc.code == "ONBOARD_SNAPSHOT_INVALID":
                raise
            raise OnboardError("ONBOARD_SNAPSHOT_INVALID",
                               {"reason": str(exc)}) from exc
        except Exception as exc:
            raise OnboardError("ONBOARD_SNAPSHOT_INVALID",
                               {"reason": str(exc)}) from exc

    def _parse_snapshot_chapters(self, raw) -> dict[str, _Chapter]:
        if not isinstance(raw, dict):
            raise ValueError("chapters")
        chapters: dict[str, _Chapter] = {}
        for chapter_id, payload in raw.items():
            if not _nonempty_text(chapter_id) or not isinstance(payload, dict):
                raise ValueError("chapter")
            if set(payload) != {"steps", "reward_gold"}:
                raise ValueError("chapter keys")
            chapter = self._validate_chapter(
                chapter_id,
                copy.deepcopy(payload["steps"]),
                payload["reward_gold"],
            )
            chapters[chapter_id] = chapter
        return chapters

    def _parse_snapshot_rewards(self, raw, chapters: dict[str, _Chapter]) -> dict:
        if not isinstance(raw, list):
            raise ValueError("rewards")
        rewards: dict[tuple[str, str], RewardRecord] = {}
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError("reward")
            if set(item) != {"account", "chapter_id", "gold", "claimed_at"}:
                raise ValueError("reward keys")
            account = item["account"]
            chapter_id = item["chapter_id"]
            gold = item["gold"]
            claimed_at = item["claimed_at"]
            if not _nonempty_text(account) or not _nonempty_text(chapter_id):
                raise ValueError("reward identity")
            if chapter_id not in chapters:
                raise ValueError("reward chapter")
            if not _is_int(gold) or gold < 0 or not _is_int(claimed_at):
                raise ValueError("reward value")
            key = (account, chapter_id)
            if key in rewards:
                raise ValueError("duplicate reward")
            rewards[key] = RewardRecord(
                account=account,
                chapter_id=chapter_id,
                gold=gold,
                claimed_at=claimed_at,
            )
        return rewards

    def _parse_snapshot_tickets(self, raw) -> dict[str, int]:
        if not isinstance(raw, dict):
            raise ValueError("tickets")
        tickets: dict[str, int] = {}
        for account, balance in raw.items():
            if not _nonempty_text(account):
                raise ValueError("ticket account")
            if not _is_int(balance) or balance < 0:
                raise ValueError("ticket balance")
            tickets[account] = balance
        return tickets

    def _parse_snapshot_progress(
        self,
        raw,
        chapters: dict[str, _Chapter],
        tickets: dict[str, int],
        rewards: dict[tuple[str, str], RewardRecord],
    ) -> dict[str, _AccountState]:
        if not isinstance(raw, dict):
            raise ValueError("progress")
        accounts: dict[str, _AccountState] = {}
        for account, payload in raw.items():
            if not _nonempty_text(account) or not isinstance(payload, dict):
                raise ValueError("progress account")
            if set(payload) != {"seq", "chapters"}:
                raise ValueError("progress account keys")
            seq = payload["seq"]
            if not _is_int(seq) or seq < -1:
                raise ValueError("progress seq")
            if account not in tickets:
                raise ValueError("progress ticket")
            if not isinstance(payload["chapters"], dict):
                raise ValueError("progress chapters")

            state = _AccountState(seq=seq, tickets=tickets[account])
            for chapter_id, chapter_progress in payload["chapters"].items():
                if chapter_id not in chapters:
                    raise ValueError("progress chapter")
                if not isinstance(chapter_progress, dict):
                    raise ValueError("chapter progress")
                if set(chapter_progress) != {
                    "completed", "skipped", "claimed"
                }:
                    raise ValueError("chapter progress keys")

                completed = self._parse_step_list(
                    chapter_progress["completed"], chapters[chapter_id]
                )
                skipped = self._parse_step_list(
                    chapter_progress["skipped"], chapters[chapter_id]
                )
                if completed & skipped:
                    raise ValueError("overlapping step state")
                claimed = chapter_progress["claimed"]
                if not isinstance(claimed, bool):
                    raise ValueError("claimed")
                if claimed != ((account, chapter_id) in rewards):
                    raise ValueError("reward/progress mismatch")

                state.completed[chapter_id] = completed
                state.skipped[chapter_id] = skipped

            for (reward_account, chapter_id) in rewards:
                if reward_account != account:
                    continue
                if chapter_id not in state.completed:
                    raise ValueError("reward chapter progress")
            accounts[account] = state

        for account, balance in tickets.items():
            if account not in accounts:
                accounts[account] = _AccountState(tickets=balance)
        return accounts

    @staticmethod
    def _parse_step_list(raw, chapter: _Chapter) -> set[str]:
        if not isinstance(raw, list):
            raise ValueError("step list")
        declared = set(chapter.step_ids)
        result: set[str] = set()
        for step_id in raw:
            if not _nonempty_text(step_id) or step_id not in declared:
                raise ValueError("step reference")
            if step_id in result:
                raise ValueError("duplicate step reference")
            result.add(step_id)
        return result

    @staticmethod
    def _parse_snapshot_stats(raw) -> dict[str, int]:
        if not isinstance(raw, dict) or set(raw) != set(_STAT_KEYS):
            raise ValueError("stats")
        stats: dict[str, int] = {}
        for key in _STAT_KEYS:
            value = raw[key]
            if not _is_int(value) or value < 0:
                raise ValueError("stat value")
            stats[key] = value
        return stats


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _nonempty_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _has_cycle(step_ids: list[str],
               requires: dict[str, tuple[str, ...]]) -> bool:
    color = {step_id: 0 for step_id in step_ids}

    def visit(step_id: str) -> bool:
        color[step_id] = 1
        for required in requires[step_id]:
            if color[required] == 1:
                return True
            if color[required] == 0 and visit(required):
                return True
        color[step_id] = 2
        return False

    return any(color[step_id] == 0 and visit(step_id) for step_id in step_ids)
