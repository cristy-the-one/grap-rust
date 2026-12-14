"""Finite, deterministic test inputs. A stimulus never specifies a measured output."""

from __future__ import annotations

from itertools import combinations, product
import re

from .temporal import unsigned


class Switches:
    driver = ""
    mode = "switches"

    def __init__(self, sites):
        mains = [s for s in sites if not s["owner"] and s["name"] == "main"]
        if len(mains) != 1 or "switches" not in mains[0]:
            raise ValueError("need a single main and pygrap built from this checkout")
        self.locations = dict(mains[0]["switches"])
        if not self.locations:
            raise ValueError("no supported argument switches in main. Use --drive for a silence check")
        self.flags = tuple(self.locations)

    def describe(self):
        return dict(mode=self.mode, switches=self.locations, combinations=2 ** len(self.flags))

    def candidates(self):
        # Start with controls and the combined configuration. Enumerate the
        # remaining space lazily so even a large number of flags is budgeted.
        yield ()
        yield self.flags
        for size in range(1, len(self.flags)):
            yield from combinations(self.flags, size)

    def accepts(self, args):
        return len(set(args)) == len(args) and all(f in self.locations for f in args)

    def reductions(self, args):
        for i in range(len(args)):
            yield args[:i] + args[i+1:]


def _driver(rule, sites):
    # Only verified identifiers from the Rust AST become code. Experiment
    # arguments are data parsed by the generated binary at run time.
    methods = []
    owners = set()
    for event in ("arm", "heartbeat", "disarm", "warning"):
        choices = [s for s in sites if s["event"] == event and rule["requirement"] in s["links"]]
        result = "bool" if event == "warning" else "()"
        if len(choices) != 1:
            raise ValueError(f"expected exactly one {event} method")
        site = choices[0]
        if (not site.get("borrowed_self") or not site["owner"] or not site["plain"]
                or site["parameters"] != {"now_us": "u64"} or site["result"] != result
                or site["may_escape"] or not all(re.fullmatch(r"[a-zA-Z_]\w*", s, re.ASCII)
                                                for s in (site["owner"], site["name"]))):
            raise ValueError(f"unsupported {event} method. Check the signature and rebuild pygrap")
        owners.add(site["owner"])
        methods.append(f'                "{event}" => {{ let _ = __grap_device.{site["name"]}(__grap_us); }}')
    if len(owners) != 1:
        raise ValueError("the driven methods must belong to one controller")
    return '''if ::std::env::args().len() > 1 {
            let mut __grap_device: %s = ::std::default::Default::default();
            for __grap_step in ::std::env::args().skip(1) {
                let (__grap_action, __grap_time) = __grap_step.split_once('@').unwrap();
                let __grap_us = __grap_time.parse::<u64>().unwrap();
                match __grap_action {
%s
                    _ => panic!("unknown stimulus"),
                }
            }
            return;
        }''' % (owners.pop(), ",\n".join(methods) + ",")


def _windows(events, limit):
    """Boundary samples actually observed, indexed by pulses in consecutive armed periods."""
    history, origin = [], None
    for event in events:
        name, us = event["event"], event["us"]
        if name == "arm":
            history.append(0)
            origin = us
        elif name == "disarm":
            origin = None
        elif origin is not None and name == "heartbeat":
            history[-1] += 1
            origin = us
        elif origin is not None and name == "warning":
            delta = us - origin - limit
            if -1 <= delta <= 1:
                yield tuple(history), delta, event["active"]


class Silence:
    """One or two armed periods, each with zero, one or two refreshes."""

    mode = "silence"

    def __init__(self, rule, sites, prior=()):
        if rule["kind"] != "silence":
            raise ValueError("--drive supports a silence rule")
        self.check = rule["id"]
        self.driver = _driver(rule, sites)
        self.limit = rule["limit_us"]
        self.after_disarm = rule.get("after_disarm") == "off"
        # Largest timestamp in the two-period, four-pulse history.
        if not unsigned(self.limit + (10 if self.after_disarm else 7)):
            raise ValueError("limit leaves no room for all generated sample times")
        self.histories = [path for n in (1, 2) for path in product(range(3), repeat=n)]
        self.covered = set()
        for stream in prior:
            if stream["check"] == self.check and not stream["lost"]:
                self.covered.update((path, delta) for path, delta, _ in _windows(stream["events"], self.limit))
        self._valid = {self._args(path, tail): (path, tail) for path in self.histories for tail in (False, True)}

    def describe(self):
        return dict(mode=self.mode, check=self.check, limit_us=self.limit, histories=len(self.histories),
                    windows=[dict(pulses=list(path), missing_us=[self.limit + offset for offset in (-1, 0, 1)
                                                                if (path, offset) not in self.covered])
                             for path in self.histories])

    def _args(self, path, tail=True):
        actions = ["arm"]
        for i, count in enumerate(path):
            if i:
                actions.extend(("disarm", "warning", "arm") if self.after_disarm else ("disarm", "arm"))
            actions.extend(["heartbeat"] * count)
        args = [f"{name}@{us}" for us, name in enumerate(actions)]
        due = len(actions) - 1 + self.limit
        args.extend(f"warning@{t}" for t in (due - 1, due))
        if tail:
            args.append(f"warning@{due + 1}")
        if self.after_disarm:
            stop = due + (2 if tail else 1)
            args.extend((f"disarm@{stop}", f"warning@{stop + 1}"))
        return tuple(args)

    def candidates(self):
        def priority(path):
            seen = sum((path, offset) in self.covered for offset in (-1, 0, 1))
            # Try sustained activity before shortening any failing history.
            return seen, len(path), -sum(path[:-1]), path[-1]

        for path in sorted(self.histories, key=priority):
            yield self._args(path)

    def accepts(self, args):
        return args in self._valid

    def reductions(self, args):
        path, tail = self._valid[args]
        if len(path) > 1:
            for i in range(len(path)):
                yield self._args(path[:i] + path[i+1:], tail)
        for i, count in enumerate(path):
            if count:
                yield self._args(path[:i] + (count - 1,) + path[i+1:], tail)
        if tail:
            yield self._args(path, False)

    def check_capture(self, args, streams):
        if len(streams) != 1 or streams[0]["check"] != self.check:
            raise ValueError("expected one driven stream")
        if not streams[0]["lost"]:
            actual = tuple(f"{e['event']}@{e['us']}" for e in streams[0]["events"])
            if actual != args:
                raise ValueError("recorded controller calls differ from the generated stimulus")
            return [dict(pulses=list(path), offset=delta, active=active)
                    for path, delta, active in _windows(streams[0]["events"], self.limit)]
        return []

    def coverage(self, trials):
        samples = {}
        for trial in trials:
            for sample in trial.get("samples", []):
                key = tuple(sample["pulses"]), sample["offset"]
                outcomes = samples.setdefault(key, {})
                outcomes.setdefault("on" if sample["active"] else "off", trial["id"])
        rows = [dict(pulses=list(path), samples=[samples.get((path, d), {}) for d in (-1, 0, 1)])
                for path in self.histories]
        return dict(total=len(rows) * 3, sampled=len(samples), rows=rows)
