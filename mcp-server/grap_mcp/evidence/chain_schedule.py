"""Event-driven fixed-priority execution for one periodic chain and its competitors.

Task inputs are latched at release. A completed write becomes visible only after
both its nominal transfer and any required CPU and frame service have finished.
"""

from bisect import bisect_left
from collections import deque
from dataclasses import dataclass
from fractions import Fraction
from heapq import heappop, heappush
from math import lcm

from . import chain_timing
from .state_product import MAX_US


@dataclass(frozen=True)
class Stream:
    name: str
    resource: str
    bus: bool
    priority: int
    cost: int
    deadline: int
    period: int
    phase: int
    stage: int | None = None

    @property
    def frame(self):
        return self.bus and self.stage is not None


@dataclass
class Job:
    stream: Stream
    release: int
    write: int
    source: int | None
    remaining: int
    counters: dict
    start: int | None = None

    def state(self, now):
        return (self.stream.name, self.release - now, self.write - now, self.remaining,
                None if self.source is None else self.source - now)


class Server:
    """A preemptive CPU or a bus that finishes the current frame before arbitration."""

    def __init__(self, bus):
        self.bus = bus
        self.running = None
        self.ready = []
        self.counters = {}
        self.worst = {}
        self.history = deque(maxlen=24)

    def enqueue(self, stream, now, write, source):
        job = Job(stream, now, write, source, stream.cost, self.counters.copy())
        heappush(self.ready, (stream.priority, now, job))

    def dispatch(self, now):
        if not self.ready:
            return
        job = self.running
        if job:
            if self.bus or self.ready[0][0] >= job.stream.priority:
                return
            heappush(self.ready, (job.stream.priority, job.release, job))
        self.running = heappop(self.ready)[2]
        if self.running.start is None:
            self.running.start = now

    def advance(self, elapsed, now):
        job = self.running
        if not job:
            return None
        s = job.stream
        if self.history and self.history[-1][0] == s.name and self.history[-1][2] == now - elapsed:
            self.history[-1][2] = now
        else:
            self.history.append([s.name, now - elapsed, now])
        self.counters[s.name] = self.counters.get(s.name, 0) + elapsed
        job.remaining -= elapsed
        if job.remaining:
            return None
        self.running = None
        response = now - job.release
        if s.name not in self.worst or self.worst[s.name]["response_us"] < response:
            # Work executed while this job was pending, including any older
            # job of the same stream. A ready job keeps the server busy.
            work = {k: v - job.counters.get(k, 0) for k, v in self.counters.items()}
            work[s.name] -= s.cost
            self.worst[s.name] = dict(release_us=job.release, start_us=job.start, finish_us=now,
                                      response_us=response, margin_us=s.deadline - response,
                                      interference_us={k: v for k, v in work.items() if v})
            if response > s.deadline:
                self.worst[s.name]["timeline"] = [
                    dict(job=name, start_us=max(a, job.release), end_us=b)
                    for name, a, b in self.history if b > job.release]
        return job

    def state(self, now):
        return (self.running.state(now) if self.running else None,
                tuple(job.state(now) for _, _, job in sorted(self.ready)))


class Inbox:
    """Poll ordered physical completions once their nominal delivery time has passed."""

    def __init__(self, stage):
        self.stage = stage
        self.policy = stage.get("delivery", {"kind": "latest"})
        self.inflight = deque()
        self.buffer = deque()
        self.current = None

    def send(self, job):
        p = self.policy
        if p["kind"] == "loss":
            index = (job.write - self.stage["phase_us"]) // self.stage["period_us"]
            if index % p["every"] == p["offset"]:
                return
        # Every delay in this class first becomes eligible on the same
        # receiver poll. Physical completion can postpone that poll.
        self.inflight.append((job.write + self.stage["transfer_us"][1], job.source))

    def poll(self, now):
        p = self.policy
        while self.inflight and self.inflight[0][0] <= now:
            _, value = self.inflight.popleft()
            if p["kind"] == "fifo":
                if len(self.buffer) == p["capacity"]:
                    if p["overflow"] == "drop_newest":
                        continue
                    self.buffer.popleft()
                self.buffer.append(value)
            elif p["kind"] == "lag":
                self.buffer.append(value)
                if len(self.buffer) > p["writes"]:
                    self.current = self.buffer.popleft()
            else:
                self.current = value
        if p["kind"] == "fifo" and self.buffer:
            self.current = self.buffer.popleft()
        return self.current

    def state(self, now):
        def offset(t):
            return None if t is None else t - now

        return (offset(self.current), tuple(map(offset, self.buffer)),
                tuple((at - now, offset(t)) for at, t in self.inflight))


@dataclass
class Responses:
    """An initial sequence of (input sample, endpoint finish) pairs and an exact periodic tail."""

    deliveries: list
    repeat: int
    cycle: int

    def window(self, onset):
        offset = max(0, (onset - self.repeat) // self.cycle) * self.cycle
        source, finish = self.deliveries[bisect_left(self.deliveries, (onset - offset,))]
        return finish + offset, source + offset

    def bounds(self):
        start, low, high, worst = 0, MAX_US, -1, 0
        for source, finish in self.deliveries:
            low = min(low, finish - source)
            if finish - start > high:
                high, worst = finish - start, start
            start = source + 1
        return dict(range_us=[low, high], worst_onset_us=worst,
                    repeat_from_us=self.repeat, cycle_us=self.cycle)


class Schedule:
    def __init__(self, stages, streams):
        self.inboxes = [Inbox(s) for s in stages[:-1]]
        self.frames = {s.stage: s for s in streams if s.frame}
        self.servers = {s.resource: Server(s.bus) for s in streams}
        self.releases = []
        self.deliveries = []
        self.period = lcm(chain_timing.cycle_us(stages), *(s.period for s in streams))
        for s in streams:
            if not s.frame:
                heappush(self.releases, (s.phase, s.name, s))

    def release(self, now):
        while self.releases[0][0] == now:
            _, _, s = heappop(self.releases)
            source = None
            if s.stage is not None:
                source = self.inboxes[s.stage - 1].poll(now) if s.stage else now
            self.servers[s.resource].enqueue(s, now, now, source)
            heappush(self.releases, (now + s.period, s.name, s))

    def complete(self, job, now):
        i = job.stream.stage
        if i is None:
            return
        if i == len(self.inboxes):
            if job.source is not None and (not self.deliveries or job.source > self.deliveries[-1][0]):
                self.deliveries.append((job.source, now))
        elif not job.stream.frame and i in self.frames:
            frame = self.frames[i]
            self.servers[frame.resource].enqueue(frame, now, job.write, job.source)
        else:
            self.inboxes[i].send(job)

    def simulate(self, budget):
        """Stop on a repeated state at the same clock phase, including any carry-in.

        Complete service at a boundary before taking the snapshot and before
        releasing new tasks. Future external releases and loss ordinals repeat
        by construction. A time limit or exhausted budget cannot prove a pass.
        """
        seen = {}
        now = boundary = 0
        while now <= MAX_US:
            if now == boundary:
                boundary += self.period
                if self.deliveries:
                    size = sum(1 + len(s.ready) for s in self.servers.values())
                    size += sum(1 + len(q.buffer) + len(q.inflight) for q in self.inboxes)
                    if size > budget[0]:
                        return None
                    budget[0] -= size
                    last = self.deliveries[-1][0]
                    key = (last - now, tuple(s.state(now) for s in self.servers.values()),
                           tuple(q.state(now) for q in self.inboxes))
                    if key in seen:
                        start, source = seen[key]
                        return Responses(self.deliveries, source + 1, now - start)
                    seen[key] = now, last
            if budget[0] <= 0 or boundary > MAX_US:
                return None
            budget[0] -= 1
            self.release(now)
            end = min(boundary, self.releases[0][0])
            for server in self.servers.values():
                server.dispatch(now)
                if server.running:
                    end = min(end, now + server.running.remaining)
            # Update all servers before releasing frames at this instant.
            done = [s.advance(end - now, end) for s in self.servers.values() if s.running]
            now = end
            for job in done:
                if job:
                    self.complete(job, now)


def utilization(streams):
    """Keep admission and ranking decisions exact even close to a utilization limit."""
    loads = {}
    for s in streams:
        loads[s.resource] = loads.get(s.resource, 0) + Fraction(s.cost, s.period)
    return loads


def run(stages, streams, budget):
    """Report exact offered load before attempting a periodic execution proof."""
    loads, jobs = utilization(streams), {}
    for s in streams:
        jobs[s.name] = dict(resource=s.resource, kind="bus" if s.bus else "cpu", cost_us=s.cost,
                            period_us=s.period, priority=s.priority, deadline_us=s.deadline)
    overloaded = [name for name, load in loads.items() if load > 1]
    result = dict(state="overload" if overloaded else "limited", overloaded=overloaded,
                  loads={name: float(load) for name, load in loads.items()}, jobs=jobs)
    if overloaded:
        return result, None
    schedule = Schedule(stages, streams)
    responses = schedule.simulate(budget)
    if responses:
        for server in schedule.servers.values():
            for name, worst in server.worst.items():
                jobs[name].update(worst)
        misses = [name for name, job in jobs.items() if job["margin_us"] < 0]
        result.update(state="miss" if misses else "feasible", misses=misses, **responses.bounds())
    return result, responses
