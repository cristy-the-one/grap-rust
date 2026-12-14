"""Finite architecture choices. Clocks, placement and scheduling can change, evidence cannot."""

from dataclasses import dataclass
from math import prod

from . import chain_resources, recordings
from .state_product import MAX_US


MAX_DESIGNS = 4096
MAX_VALUES = 256
OBJECTIVES = ("edits", "worst_us", "cpu_us_per_s", "bus_us_per_s")
_FIELDS = {"tasks": {"period_us", "phase_us", "cpu", "priority"},
           "frames": {"bus", "priority"}, "background": {"phase_us", "priority"}}


@dataclass(frozen=True)
class Axis:
    section: str
    name: str
    field: str
    choices: tuple

    @property
    def key(self):
        return f"{self.section}.{self.name}.{self.field}"

    @property
    def clock(self):
        return self.section == "tasks" and self.field in ("period_us", "phase_us")


def _options(field, raw, buses):
    if isinstance(raw, dict) and field not in ("cpu", "bus") and set(raw) == {"from", "through", "step"}:
        lo = recordings._integer(raw["from"], 0, MAX_US, "from")
        hi = recordings._integer(raw["through"], lo, MAX_US, "through")
        step = recordings._integer(raw["step"], 1, MAX_US, "step")
        if (hi - lo) // step >= MAX_VALUES:
            raise ValueError(f"{field} range has too many choices")
        raw = list(range(lo, hi + 1, step))
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_VALUES:
        raise ValueError(f"{field} needs 1 to {MAX_VALUES} choices")
    for value in raw:
        if field in ("cpu", "bus"):
            chain_resources._name(value)
            if (value in buses) != (field == "bus"):
                raise ValueError("use a declared bus and separate CPU names")
        else:
            recordings._integer(value, int(field == "period_us"), MAX_US, field)
    if len(set(raw)) != len(raw):
        raise ValueError(f"duplicate {field} choice")
    return tuple(raw)


def _devices(profile):
    return set(profile.get("buses", {})) | {v["cpu"] for section in ("tasks", "background")
                                            for v in profile.get(section, {}).values() if "cpu" in v}


def space(request, profile):
    """Compile the grid before expansion. Caller supplied list order breaks objective ties."""
    settings = {"deadline_us", "max_regression_us", "max_load_pct", "minimize"}
    if not isinstance(request, dict) or set(request) - settings - _FIELDS.keys():
        raise ValueError("invalid synthesis specification")
    recordings._integer(request.get("deadline_us"), 1, MAX_US, "deadline_us")
    if request.get("max_regression_us", 0) is not None:
        recordings._integer(request.get("max_regression_us", 0), 0, MAX_US, "max_regression_us")
    objectives = request.get("minimize", list(OBJECTIVES))
    if (not isinstance(objectives, list) or not objectives or any(v not in OBJECTIVES for v in objectives)
            or len(set(objectives)) != len(objectives)):
        raise ValueError(f"minimize needs distinct objectives from {OBJECTIVES}")
    buses = profile.get("buses", {})
    devices = _devices(profile)
    axes = []
    for section, allowed in _FIELDS.items():
        choices = request.get(section, {})
        if not isinstance(choices, dict):
            raise ValueError(f"{section} choices must be an object")
        for name, changes in sorted(choices.items()):
            if name not in profile.get(section, {}):
                raise ValueError(f"unknown {section} job {name}")
            if not isinstance(changes, dict) or not changes or set(changes) - allowed:
                raise ValueError(f"choose only {sorted(allowed)} for {section}")
            for field, raw in sorted(changes.items()):
                values = _options(field, raw, buses)
                if field == "cpu":
                    devices.update(values)
                axes.append(Axis(section, name, field, values))
    size = prod(len(a.choices) for a in axes)
    if not axes or size > MAX_DESIGNS:
        raise ValueError(f"provide a search grid with 1 to {MAX_DESIGNS} designs")
    caps = request.get("max_load_pct", {})
    if not isinstance(caps, dict) or set(caps) - devices:
        raise ValueError("max_load_pct must refer to available CPUs and buses")
    for cap in caps.values():
        if type(cap) not in (int, float) or not 0 <= cap <= 100:
            raise ValueError("max_load_pct limits must be percentages between 0 and 100")
    return axes, size, objectives


def apply(profile, axes, values):
    """Copy only edited jobs. Validate resource names and priorities after all moves."""
    clocks = {}
    revised = profile.copy()
    for axis, value in zip(axes, values, strict=True):
        section, name = axis.section, axis.name
        if axis.clock:
            clocks.setdefault(name, {})[axis.field] = value
            continue
        if revised[section] is profile[section]:
            revised[section] = profile[section].copy()
        revised[section][name] = {**revised[section][name], axis.field: value}
    return clocks, revised


def pinned(request, axes, values, profile):
    """A single-point search replaying exactly the selected settings."""
    result = {k: v for k, v in request.items() if k not in _FIELDS}
    devices = _devices(profile)
    for axis, value in zip(axes, values, strict=True):
        result.setdefault(axis.section, {}).setdefault(axis.name, {})[axis.field] = [value]
        if axis.field == "cpu":
            devices.add(value)
    if "max_load_pct" in result:
        result["max_load_pct"] = {k: v for k, v in result["max_load_pct"].items() if k in devices}
    return result
