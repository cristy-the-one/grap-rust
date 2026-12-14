"""Periodic communication links indexed by publication number, starting at reset.

No inbox is replayed per observation. Both the selected write and the first
delivery of a persistent change are monotone maps with closed-form inverses.
"""

from . import recordings
from .state_product import MAX_US


def alternatives(value, limit):
    choices = value if isinstance(value, list) else [value]
    if not 1 <= len(choices) <= limit:
        raise ValueError(f"delivery needs one through {limit} alternatives")
    result = []
    for option in choices:
        if not isinstance(option, dict):
            raise ValueError("each delivery alternative needs a kind")
        kind = option.get("kind")
        if kind == "latest" and set(option) == {"kind"}:
            policy = dict(kind=kind)
        elif kind == "lag" and set(option) == {"kind", "writes"}:
            policy = dict(kind=kind, writes=recordings._integer(option["writes"], 1, MAX_US, "writes"))
        elif kind == "fifo" and set(option) == {"kind", "capacity", "overflow"}:
            depth = recordings._integer(option["capacity"], 1, MAX_US, "capacity")
            if option["overflow"] not in ("drop_oldest", "drop_newest"):
                raise ValueError("overflow needs drop_oldest or drop_newest")
            policy = dict(kind=kind, capacity=depth, overflow=option["overflow"])
        elif kind == "loss" and set(option) == {"kind", "every", "offset"}:
            every = recordings._integer(option["every"], 2, MAX_US, "every")
            offset = recordings._integer(option["offset"], 0, every - 1, "offset")
            policy = dict(kind=kind, every=every, offset=offset)
        else:
            raise ValueError("delivery needs latest, lag with writes, fifo with capacity and overflow, "
                             "or loss with every and offset")
        if policy in result:
            raise ValueError("duplicate delivery choice")
        result.append(policy)
    return result


def last_tick(stage, when):
    """Floor before reset as well. A negative source means the initial value."""
    phase, period = stage["phase_us"], stage["period_us"]
    return phase + (when - phase) // period * period


def next_tick(stage, when):
    """First evaluation at or after a nonnegative time, with arrival winning ties."""
    return last_tick(stage, when + stage["period_us"] - 1)


def _fifo_lag(policy, p, q):
    """Steady-state lag in an overloaded FIFO (consumer period q > sender period p)."""
    depth = policy["capacity"]
    if policy["overflow"] == "drop_oldest":
        return (depth - 1) * p
    # In a full queue the slot for this item was freed depth polls ago.
    # Take the first write strictly after that poll, even on a tie.
    return depth * q - p


def selected(left, right, tick, delay):
    """Sender tick supplying a receiver poll. An empty inbox holds the last value."""
    policy = left.get("delivery")
    if not policy or policy["kind"] == "latest":
        return last_tick(left, tick - delay)
    p, q = left["period_us"], right["period_us"]
    start = left["phase_us"]
    arrival = start + delay
    index = (tick - arrival) // p
    if policy["kind"] == "lag":
        index -= policy["writes"]
    elif policy["kind"] == "loss":
        if index % policy["every"] == policy["offset"]:
            index -= 1
    elif q > p:
        # Every poll starting with the first arrival has an item. Before
        # overflow poll n reads write n. After overflow its index is the
        # steady expression, which grows at least as fast as n.
        n = (tick - next_tick(right, arrival)) // q
        index = (tick - arrival - _fifo_lag(policy, p, q)) // p
        if n >= 0:
            index = max(n, index)
    return start + index * p


def first_read(left, right, write, delay):
    """First receiver tick using this publication or a newer one."""
    policy = left.get("delivery")
    if not policy or policy["kind"] == "latest":
        return next_tick(right, write + delay)
    p, q = left["period_us"], right["period_us"]
    index = (write - left["phase_us"]) // p
    if policy["kind"] == "lag":
        write += policy["writes"] * p
    elif policy["kind"] == "loss":
        if index % policy["every"] == policy["offset"]:
            write += p
    elif q > p:
        first = next_tick(right, left["phase_us"] + delay)
        return min(first + index * q, next_tick(right, write + delay + _fifo_lag(policy, p, q)))
    return next_tick(right, write + delay)


def steady_from(stages):
    """A live tick from which the entire prefix repeats up to a time shift.

    Return None when no filling transient is needed. Ordinary clock maps,
    fixed staleness and periodic loss extend periodically through negative
    timestamps, all of which select the same reset value.
    """
    ready = stages[0]["phase_us"]
    transient = False
    for left, right in zip(stages, stages[1:]):
        delay = left["transfer_us"][1]
        ready = first_read(left, right, ready, delay)
        policy = left.get("delivery")
        p, q = left["period_us"], right["period_us"]
        if not policy or policy["kind"] != "fifo" or q <= p:
            continue
        arrival = left["phase_us"] + delay
        first = next_tick(right, arrival)
        # At poll n the steady index reaches n once slack + n(q-p) >= lag.
        remaining = _fifo_lag(policy, p, q) - (first - arrival)
        if remaining > 0:
            polls = (remaining + q - p - 1) // (q - p)
            ready = max(ready, first + polls * q)
            transient = True
    return ready if transient else None


def skipped_by(left, write):
    """Explain a change carried by a later write at the first receiving poll."""
    policy = left["delivery"]
    if policy["kind"] == "fifo":
        return "evicted" if policy["overflow"] == "drop_oldest" else "rejected"
    if policy["kind"] == "loss":
        index = (write - left["phase_us"]) // left["period_us"]
        if index % policy["every"] == policy["offset"]:
            return "lost"
    return "superseded"


def snapshot(left, right, tick):
    """Explain one live read. Counts are cumulative from reset, after this poll."""
    delay = left["transfer_us"][0]
    start, p, q = left["phase_us"], left["period_us"], right["period_us"]
    latest = last_tick(left, tick - delay)
    write = selected(left, right, tick, delay)
    offered = (latest - start) // p + 1
    policy = left["delivery"]
    dropped = pending = 0
    if policy["kind"] == "fifo" and q > p:
        polls = (tick - next_tick(right, start + delay)) // q + 1
        pending = min(policy["capacity"] - 1, offered - polls)
        dropped = offered - polls - pending
    elif policy["kind"] == "loss":
        dropped = (offered + policy["every"] - 1 - policy["offset"]) // policy["every"]
    return dict(write_us=write, latest_us=latest, behind_us=latest - write,
                offered=offered, dropped=dropped, pending=pending)
