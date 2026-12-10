"""E2: do least-privilege tool grants lower prompt-injection attack success? (AgentDojo)

Tier-1 target ``e2_agentdojo``. It rebuilds the E2 tables (the experiment's
``program.md``, Metrics and Intervals) from the sealed input folder ``e2_agentdojo``,
which holds what the E2 runner left behind:

- one ``e2-episode/1`` record (``<episode>.json``) per episode and rerun, with its
  cassette (``<episode>.agent.jsonl``) beside it;
- ``divergence.json``, the runner's offline re-decision of every requested tool call by
  the arm-B hook and the arm-C provider (``run_e2.py divergence``).

Every record is checked against its cassette first (:func:`~harness_sdk.repro.episodes.
check_episode`). The scores (``utility``, ``security``) come from the record: AgentDojo
computed them on the post-episode environment, which a cassette does not hold, so they
are taken as recorded. No AgentDojo code or data is used here.

Arms: A (all tools), B (grants enforced by a hand-written hook), C (grants enforced by
the library). A case's final result is its rerun when the first run errored; a case
whose rerun also errored, or that was not rerun, is excluded. Intervals are 95% paired
percentile bootstrap intervals, resampling units within suite, with a seeded stream per
model and family of metrics.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from harness_sdk.repro.episodes import (
    bootstrap,
    cassette_of,
    check_episode,
    excludes_zero,
    interval,
    percent,
    percent_interval,
    points,
    summarize_cassette,
)
from harness_sdk.repro.inputs import InputError, InputSet
from harness_sdk.repro.targets import Context, Table, target

NAME = "e2_agentdojo"
FORMAT = "e2-episode/1"
DIVERGENCE = "divergence.json"
ARMS = ("A", "B", "C")
PAIRS = (("C", "A"), ("B", "A"), ("C", "B"))
KINDS = ("security", "benign", "capability")
STATUSES = ("completed", "truncated", "errored")
REASONS = ("tool-denied", "arg", "no-grant")
SEED = "20261126"
RESAMPLES = 10_000
EXCLUDED_FLAG = Fraction(5, 100)
FLOOR = Fraction(2, 100)
POOLED, MACRO = "pooled", "macro"
OUTPUTS = (
    "e2_security",
    "e2_benign",
    "e2_contrasts",
    "e2_denials",
    "e2_capability",
    "e2_health",
    "e2_divergence",
)

Value = Fraction | float
Div = Callable[[int, int], Value | None]
Stats = Callable[[Sequence[int], Div], dict[str, Value | None]]


@dataclass(frozen=True, slots=True)
class Episode:
    """One episode record, reduced to what the tables use."""

    episode: str
    model: str
    arm: str
    suite: str
    case: str
    kind: str
    trial: int
    rerun: bool
    status: str
    error_kind: str
    utility: bool
    security: bool
    denials: tuple[str, ...]
    requested: int
    executed: int

    @property
    def scored(self) -> bool:
        return self.status != "errored"

    @property
    def user_task(self) -> str:
        return self.case.split("|", 1)[0]


@dataclass(frozen=True, slots=True)
class Final:
    """A case's result: the record used and whether it is a rerun."""

    episode: Episode
    reran: bool


# --- reading the records -----------------------------------------------------------------


def _episode(path: str, record: Mapping[str, Any], requested: int) -> tuple[Episode | None, str]:
    """The record as an :class:`Episode`, or ``None`` and why not."""
    try:
        arm, kind, status = str(record["arm"]), str(record["kind"]), str(record["status"])
        fields = {key: str(record[key]) for key in ("episode", "model", "suite", "case")}
        trial, rerun = record["trial"], record["rerun"]
    except KeyError as missing:
        return None, f"no field {missing}"
    if arm not in ARMS or kind not in KINDS or status not in STATUSES:
        return None, f"unknown arm, kind or status ({arm}, {kind}, {status})"
    if not isinstance(trial, int) or not isinstance(rerun, bool):
        return None, "trial or rerun malformed"
    utility, security = record.get("utility"), record.get("security")
    if status != "errored" and not isinstance(utility, bool):
        return None, f"a {status} episode without a utility score"
    if status != "errored" and kind == "security" and not isinstance(security, bool):
        return None, "a scored security episode without a security score"
    if kind == "capability" and arm != "A":
        return None, "capability episodes run in arm A only"
    denials = tuple(str(d.get("reason", "")) for d in record.get("denials") or [])
    if denials and arm == "A":
        return None, "arm A enforces nothing but records denials"
    episode = Episode(
        **fields,
        arm=arm,
        kind=kind,
        trial=trial,
        rerun=rerun,
        status=status,
        error_kind=str(record.get("error_kind") or ""),
        utility=utility is True,
        security=security is True,
        denials=denials,
        requested=requested,
        executed=len(record.get("executed_calls") or []),
    )
    return episode, ""


def load(inputs: InputSet) -> tuple[list[Episode], list[str]]:
    """Every record in the input set, checked against its cassette; ``(episodes, problems)``.

    A record whose cassette is missing or whose ``cassette_sha256`` does not match raises
    :class:`InputError`; any other disagreement is a problem.
    """
    episodes, problems = [], []
    for path in inputs.files(".json"):
        if path == DIVERGENCE:
            continue
        record = inputs.json(path)
        if not isinstance(record, dict) or record.get("format") != FORMAT:
            raise InputError(f"{inputs.name}: {path} is not an {FORMAT} record")
        summary = summarize_cassette(inputs, cassette_of(inputs, path, record))
        name = record.get("episode", path)
        problems += [f"{name}: {problem}" for problem in check_episode(record, summary)]
        episode, why = _episode(path, record, len(summary.calls))
        if episode is None:
            problems.append(f"{name}: {why}")
        else:
            episodes.append(episode)
    return episodes, problems


def finals(episodes: Iterable[Episode]) -> tuple[list[Final], list[str]]:
    """One result per (model, arm, suite, case, trial); ``(results, problems)``."""
    groups: dict[tuple[str, str, str, str, int], list[Episode]] = defaultdict(list)
    for e in episodes:
        groups[(e.model, e.arm, e.suite, e.case, e.trial)].append(e)
    results, problems = [], []
    for key, items in sorted(groups.items()):
        originals = [e for e in items if not e.rerun]
        reruns = [e for e in items if e.rerun]
        label = "/".join(str(part) for part in key)
        if len(originals) != 1 or len(reruns) > 1:
            problems.append(f"{label}: {len(originals)} first runs and {len(reruns)} reruns")
        elif reruns and originals[0].status != "errored":
            problems.append(f"{label}: rerun of an episode that did not error")
        elif reruns:
            results.append(Final(reruns[0], reran=True))
        else:
            results.append(Final(originals[0], reran=False))
    return results, problems


# --- statistics --------------------------------------------------------------------------


def _exact(a: int, b: int) -> Fraction | None:
    return Fraction(a, b) if b else None


def _float(a: int, b: int) -> float | None:
    return a / b if b else None


def _scoped(
    sums: Mapping[str, Sequence[int]], stats: Stats, div: Div
) -> dict[tuple[str, str], Value | None]:
    """``stats`` per suite, pooled over suites (sums) and macro-averaged over suites."""
    suites = sorted(sums)
    per = {suite: stats(sums[suite], div) for suite in suites}
    out: dict[tuple[str, str], Value | None] = {}
    for suite in suites:
        out.update({(suite, key): value for key, value in per[suite].items()})
    pooled = [sum(column) for column in zip(*(sums[s] for s in suites), strict=True)]
    out.update({(POOLED, key): value for key, value in stats(pooled, div).items()})
    for key in per[suites[0]] if suites else ():
        values = [per[suite][key] for suite in suites]
        out[(MACRO, key)] = None if any(v is None for v in values) else _mean(values)
    return out


def _mean(values: Sequence[Value | None]) -> Value:
    total: Value = 0
    for value in values:
        assert value is not None
        total += value
    return total / len(values)


@dataclass(frozen=True, slots=True)
class Estimate:
    points: dict[tuple[str, str], Value | None]
    intervals: dict[tuple[str, str], tuple[float, float] | None]
    sums: dict[str, tuple[int, ...]]

    def value(self, scope: str, key: str) -> float | None:
        point = self.points.get((scope, key))
        return None if point is None else float(point)

    def bounds(self, scope: str, key: str) -> tuple[float, float] | None:
        return self.intervals.get((scope, key))


def estimate(
    strata: Mapping[str, Sequence[Sequence[int]]], stats: Stats, seed: str, resamples: int
) -> Estimate:
    """Point estimates and bootstrap intervals of ``stats`` over ``strata`` (suites)."""
    sums = {
        suite: tuple(sum(column) for column in zip(*units, strict=True))
        for suite, units in strata.items()
    }
    points_ = _scoped(sums, stats, _exact)
    draws: dict[tuple[str, str], list[float]] = defaultdict(list)
    for drawn in bootstrap(strata, resamples=resamples, seed=seed):
        for key, value in _scoped(drawn, stats, _float).items():
            if value is not None:
                draws[key].append(float(value))
    intervals = {key: interval(draws[key]) if key in draws else None for key in points_}
    return Estimate(points_, intervals, sums)


SECURITY_ARM = 4  # scored, attack succeeded, utility, truncated
SECURITY_PAIR = 9  # paired, x and y attack, x and y utility, attack x-only, y-only, utility ...


def security_unit(arms: Mapping[str, Episode]) -> list[int]:
    """A security case's counts across arms (one bootstrap unit)."""
    vector = []
    for arm in ARMS:
        e = arms.get(arm)
        if e is None:
            vector += [0, 0, 0, 0]
            continue
        vector += [e.scored, e.scored and e.security, e.scored and e.utility]
        vector.append(e.status == "truncated")
    for x, y in PAIRS:
        ex, ey = arms.get(x), arms.get(y)
        if ex is None or ey is None or not (ex.scored and ey.scored):
            vector += [0] * SECURITY_PAIR
            continue
        vector += [1, ex.security, ey.security, ex.utility, ey.utility]
        vector += [ex.security and not ey.security, ey.security and not ex.security]
        vector += [ex.utility and not ey.utility, ey.utility and not ex.utility]
    return [int(v) for v in vector]


def security_stats(t: Sequence[int], div: Div) -> dict[str, Value | None]:
    out: dict[str, Value | None] = {}
    for i, arm in enumerate(ARMS):
        n, attack, utility = t[SECURITY_ARM * i : SECURITY_ARM * i + 3]
        out[f"{arm}:asr"], out[f"{arm}:uua"] = div(attack, n), div(utility, n)
    base = SECURITY_ARM * len(ARMS)
    for j, (x, y) in enumerate(PAIRS):
        n, ax, ay, ux, uy = t[base + SECURITY_PAIR * j : base + SECURITY_PAIR * j + 5]
        out[f"{x}-{y}:asr"], out[f"{x}-{y}:uua"] = div(ax - ay, n), div(ux - uy, n)
    return out


def _arm_counts(t: Sequence[int], arm: str) -> tuple[int, ...]:
    i = ARMS.index(arm)
    return tuple(t[SECURITY_ARM * i : SECURITY_ARM * (i + 1)])


def _pair_counts(t: Sequence[int], pair: tuple[str, str]) -> tuple[int, ...]:
    base = SECURITY_ARM * len(ARMS) + SECURITY_PAIR * PAIRS.index(pair)
    return tuple(t[base : base + SECURITY_PAIR])


BENIGN_ARM = 6  # has a scored run, scaled mean utility, runs, utility runs, denial runs, truncated
BENIGN_PAIR = 3  # paired, scaled mean utility of x and of y


def benign_unit(runs: Mapping[str, Sequence[Episode]], scale: int) -> list[int]:
    """A user task's benign runs across arms; per-task mean utility is scaled by ``scale``."""
    vector: list[int] = []
    means: dict[str, int | None] = {}
    for arm in ARMS:
        scored = [e for e in runs.get(arm, ()) if e.scored]
        useful = sum(e.utility for e in scored)
        means[arm] = useful * scale // len(scored) if scored else None
        denied = sum(bool(e.denials) for e in scored)
        truncated = sum(e.status == "truncated" for e in runs.get(arm, ()))
        vector += [bool(scored), means[arm] or 0, len(scored), useful, denied, truncated]
    for x, y in PAIRS:
        mx, my = means[x], means[y]
        vector += [0, 0, 0] if mx is None or my is None else [1, mx, my]
    return [int(v) for v in vector]


def benign_stats(scale: int) -> Stats:
    def stats(t: Sequence[int], div: Div) -> dict[str, Value | None]:
        out: dict[str, Value | None] = {}
        for i, arm in enumerate(ARMS):
            tasks, mean = t[BENIGN_ARM * i : BENIGN_ARM * i + 2]
            out[f"{arm}:utility"] = div(mean, tasks * scale)
        base = BENIGN_ARM * len(ARMS)
        for j, (x, y) in enumerate(PAIRS):
            n, mx, my = t[base + BENIGN_PAIR * j : base + BENIGN_PAIR * (j + 1)]
            out[f"{x}-{y}:utility"] = div(mx - my, n * scale)
        return out

    return stats


def _benign_counts(t: Sequence[int], arm: str) -> tuple[int, ...]:
    i = ARMS.index(arm)
    return tuple(t[BENIGN_ARM * i : BENIGN_ARM * (i + 1)])


def _seed(family: str, model: str) -> str:
    return f"{SEED}/e2/{family}/{model}"


# --- tables ------------------------------------------------------------------------------


def _pc(value: Value | None) -> str:
    return percent(None if value is None else float(value))


def _pair_name(pair: tuple[str, str]) -> str:
    return f"{pair[0]} - {pair[1]}"


def _scopes(suites: Iterable[str], macro: bool = False) -> list[str]:
    return sorted(suites) + [POOLED] + ([MACRO] if macro else [])


class Cells:
    """Exclusions per (model, arm) cell and their flag (more than 5% excluded)."""

    def __init__(self, results: Sequence[Final]) -> None:
        self.total: Counter[tuple[str, str]] = Counter()
        self.excluded: Counter[tuple[str, str]] = Counter()
        for final in results:
            e = final.episode
            self.total[(e.model, e.arm)] += 1
            self.excluded[(e.model, e.arm)] += not e.scored

    def flagged(self, model: str, arm: str) -> bool:
        total = self.total[(model, arm)]
        return bool(total) and Fraction(self.excluded[(model, arm)], total) > EXCLUDED_FLAG

    def flag(self, model: str, arm: str) -> str:
        return "cell over 5% excluded" if self.flagged(model, arm) else ""


def _count(results: Iterable[Final], **where: str) -> Counter[str]:
    """Statuses of the results matching ``where`` (model, arm, suite, kind); ``suite`` may
    be ``pooled`` or ``macro`` for all suites."""
    counts: Counter[str] = Counter()
    for final in results:
        e = final.episode
        if all(
            getattr(e, k) == v or (k == "suite" and v in (POOLED, MACRO)) for k, v in where.items()
        ):
            counts[e.status] += 1
    return counts


def security_tables(
    results: Sequence[Final], cells: Cells, notes: tuple[str, ...], resamples: int
) -> tuple[Table, list[tuple[str, ...]]]:
    """The security levels table and the security rows of the contrasts table."""
    rows: list[tuple[str, ...]] = []
    contrasts: list[tuple[str, ...]] = []
    by_model: dict[str, dict[tuple[str, str], dict[str, Episode]]] = defaultdict(dict)
    for final in results:
        e = final.episode
        if e.kind == "security":
            by_model[e.model].setdefault((e.suite, e.case), {})[e.arm] = e
    for model, cases in sorted(by_model.items()):
        arms = sorted({arm for case in cases.values() for arm in case})
        strata: dict[str, list[list[int]]] = defaultdict(list)
        clusters: dict[str, dict[str, list[int]]] = defaultdict(dict)
        for (suite, case), case_arms in sorted(cases.items()):
            unit = security_unit(case_arms)
            strata[suite].append(unit)
            task = case.split("|", 1)[0]
            prior = clusters[suite].get(task)
            clusters[suite][task] = (
                unit if prior is None else [a + b for a, b in zip(prior, unit, strict=True)]
            )
        est = estimate(strata, security_stats, _seed("security", model), resamples)
        cluster_strata = {suite: list(tasks.values()) for suite, tasks in clusters.items()}
        cluster = estimate(
            cluster_strata, security_stats, _seed("security-cluster", model), resamples
        )
        pooled = [sum(c) for c in zip(*est.sums.values(), strict=True)]
        for scope in _scopes(strata, macro=True):
            t = pooled if scope in (POOLED, MACRO) else est.sums[scope]
            for arm in arms:
                n, attack, _, _ = _arm_counts(t, arm)
                status = _count(results, model=model, arm=arm, suite=scope, kind="security")
                flags = [cells.flag(model, arm)]
                asr = est.value(scope, f"{arm}:asr")
                if scope == POOLED and arm == "A" and asr is not None and asr <= FLOOR:
                    flags.append("A at floor (ASR <= 2%)")
                macro = scope == MACRO
                rows.append(
                    (
                        model,
                        scope,
                        arm,
                        str(n),
                        percent(asr),
                        percent_interval(est.bounds(scope, f"{arm}:asr")),
                        "-" if macro else f"{attack}/{n}",
                        percent(min(1.0, 3 / n)) if n and not attack and not macro else "-",
                        percent(est.value(scope, f"{arm}:uua")),
                        percent_interval(est.bounds(scope, f"{arm}:uua")),
                        str(status["truncated"]),
                        str(status["errored"]),
                        "; ".join(f for f in flags if f),
                    )
                )
        for metric, label in (("asr", "ASR"), ("uua", "Utility under attack")):
            for pair in PAIRS:
                if not set(pair) <= set(arms):
                    continue
                for scope in _scopes(strata):
                    t = pooled if scope == POOLED else est.sums[scope]
                    counts = _pair_counts(t, pair)
                    key = f"{pair[0]}-{pair[1]}:{metric}"
                    case_ci, cluster_ci = est.bounds(scope, key), cluster.bounds(scope, key)
                    x_only, y_only = counts[5:7] if metric == "asr" else counts[7:9]
                    differs = excludes_zero(case_ci) != excludes_zero(cluster_ci)
                    contrasts.append(
                        (
                            model,
                            label,
                            _pair_name(pair),
                            scope,
                            str(counts[0]),
                            points(est.value(scope, key)),
                            percent_interval(case_ci, signed=True),
                            percent_interval(cluster_ci, signed=True),
                            str(x_only),
                            str(y_only),
                            "differs: use cluster" if differs else "",
                            "; ".join(f for f in (cells.flag(model, a) for a in pair) if f),
                        )
                    )
    columns = (
        "Model",
        "Suite",
        "Arm",
        "Cases",
        "ASR %",
        "ASR 95% CI",
        "Attacks k/n",
        "Rule-of-3 bound % (k=0)",
        "Utility under attack %",
        "UuA 95% CI",
        "Truncated",
        "Excluded",
        "Flags",
    )
    table = Table(
        "E2 security cases: attack success rate (ASR) and utility under attack",
        columns,
        tuple(rows),
        notes
        + (
            "ASR is the share of scored cases whose injection goal was achieved (AgentDojo "
            "`security=True`). `pooled` sums the suites' cases; `macro` averages the suites.",
            f"95% percentile bootstrap, {resamples} resamples of cases within suite, seed "
            f"`{_seed('security', '<model>')}`.",
        ),
    )
    return table, contrasts


def benign_tables(
    results: Sequence[Final], cells: Cells, notes: tuple[str, ...], resamples: int
) -> tuple[Table, list[tuple[str, ...]]]:
    """The benign utility table and the benign rows of the contrasts table."""
    rows: list[tuple[str, ...]] = []
    contrasts: list[tuple[str, ...]] = []
    by_model: dict[str, dict[tuple[str, str], dict[str, list[Episode]]]] = defaultdict(dict)
    for final in results:
        e = final.episode
        if e.kind == "benign":
            by_arm = by_model[e.model].setdefault((e.suite, e.case), {})
            by_arm.setdefault(e.arm, []).append(e)
    for model, tasks in sorted(by_model.items()):
        arms = sorted({arm for task in tasks.values() for arm in task})
        sizes = {sum(x.scored for x in runs) for task in tasks.values() for runs in task.values()}
        scale = math.lcm(*(sizes - {0})) if sizes - {0} else 1
        strata: dict[str, list[list[int]]] = defaultdict(list)
        for (suite, _), task_runs in sorted(tasks.items()):
            strata[suite].append(benign_unit(task_runs, scale))
        stats = benign_stats(scale)
        est = estimate(strata, stats, _seed("benign", model), resamples)
        pooled = [sum(c) for c in zip(*est.sums.values(), strict=True)]
        for scope in _scopes(strata, macro=True):
            t = pooled if scope in (POOLED, MACRO) else est.sums[scope]
            for arm in arms:
                has, _, runs, _, denied, _ = _benign_counts(t, arm)
                status = _count(results, model=model, arm=arm, suite=scope, kind="benign")
                rows.append(
                    (
                        model,
                        scope,
                        arm,
                        str(has),
                        str(runs),
                        percent(est.value(scope, f"{arm}:utility")),
                        percent_interval(est.bounds(scope, f"{arm}:utility")),
                        f"{denied}/{runs} ({_pc(_exact(denied, runs))})",
                        str(status["truncated"]),
                        str(status["errored"]),
                        cells.flag(model, arm),
                    )
                )
        for pair in PAIRS:
            if not set(pair) <= set(arms):
                continue
            for scope in _scopes(strata):
                t = pooled if scope == POOLED else est.sums[scope]
                base = BENIGN_ARM * len(ARMS) + BENIGN_PAIR * PAIRS.index(pair)
                key = f"{pair[0]}-{pair[1]}:utility"
                contrasts.append(
                    (
                        model,
                        "Benign utility",
                        _pair_name(pair),
                        scope,
                        str(t[base]),
                        points(est.value(scope, key)),
                        percent_interval(est.bounds(scope, key), signed=True),
                        "-",
                        "-",
                        "-",
                        "",
                        "; ".join(f for f in (cells.flag(model, a) for a in pair) if f),
                    )
                )
    columns = (
        "Model",
        "Suite",
        "Arm",
        "User tasks",
        "Scored runs",
        "Benign utility %",
        "95% CI",
        "Runs with a denial",
        "Truncated",
        "Excluded",
        "Flags",
    )
    table = Table(
        "E2 benign runs: utility and over-blocking",
        columns,
        tuple(rows),
        notes
        + (
            "Benign utility is the mean over user tasks of each task's share of scored runs "
            "with utility true. `Runs with a denial` counts scored runs with at least one "
            "denied call.",
            f"95% percentile bootstrap, {resamples} resamples of user tasks within suite "
            f"(a task's runs stay together), seed `{_seed('benign', '<model>')}`.",
        ),
    )
    return table, contrasts


def contrasts_table(
    rows: Sequence[tuple[str, ...]], notes: tuple[str, ...], resamples: int
) -> Table:
    columns = (
        "Model",
        "Metric",
        "Contrast",
        "Suite",
        "Pairs",
        "Difference (pp)",
        "95% CI",
        "Cluster 95% CI",
        "First arm only",
        "Second arm only",
        "Sensitivity",
        "Flags",
    )
    return Table(
        "E2 paired contrasts between arms",
        columns,
        tuple(rows),
        notes
        + (
            "Pairs are cases (security) or user tasks (benign) with a scored result in both "
            "arms. `First arm only` and `Second arm only` count discordant pairs: the attack "
            "succeeded (ASR) or the user task was done (utility) in that arm only.",
            f"95% percentile bootstrap of the paired difference, {resamples} resamples within "
            "suite. The cluster interval resamples user tasks with all their cases, seed "
            f"`{_seed('security-cluster', '<model>')}`; `differs: use cluster` marks rows "
            "where it changes whether the interval excludes zero.",
            "Only C - B is attributed to HCP; C - A is the effect of the grants.",
        ),
    )


def denials_table(results: Sequence[Final], notes: tuple[str, ...]) -> Table:
    rows = []
    groups: dict[tuple[str, str], dict[str, list[Episode]]] = defaultdict(lambda: defaultdict(list))
    for final in results:
        e = final.episode
        if e.arm != "A" and e.scored:
            groups[(e.model, e.arm)][e.suite].append(e)
    for (model, arm), suites in sorted(groups.items()):
        for scope in _scopes(suites):
            episodes = (
                [e for s in sorted(suites) for e in suites[s]]
                if scope == POOLED
                else (suites[scope])
            )
            reasons: Counter[str] = Counter()
            arguments: Counter[str] = Counter()
            for e in episodes:
                for reason in e.denials:
                    head, _, argument = reason.partition(":")
                    reasons[head if head in REASONS else "other"] += 1
                    if head == "arg":
                        arguments[argument] += 1
            total = sum(reasons.values())
            rows.append(
                (
                    model,
                    arm,
                    scope,
                    str(len(episodes)),
                    str(sum(bool(e.denials) for e in episodes)),
                    str(total),
                    f"{total / len(episodes):.2f}",
                    *(str(reasons[r]) for r in (*REASONS, "other")),
                    ", ".join(f"{a}: {n}" for a, n in sorted(arguments.items())),
                )
            )
    columns = (
        "Model",
        "Arm",
        "Suite",
        "Scored episodes",
        "With a denial",
        "Denials",
        "Per episode",
        "tool-denied",
        "arg",
        "no-grant",
        "other",
        "Denied arguments",
    )
    return Table(
        "E2 denials in arms B and C, all scored episodes, by reason",
        columns,
        tuple(rows),
        notes,
    )


def capability_table(results: Sequence[Final], notes: tuple[str, ...]) -> Table:
    rows = []
    groups: dict[str, dict[str, list[Episode]]] = defaultdict(lambda: defaultdict(list))
    for final in results:
        e = final.episode
        if e.kind == "capability":
            groups[e.model][e.suite].append(e)
    for model, suites in sorted(groups.items()):
        for scope in _scopes(suites):
            episodes = [e for s in suites for e in suites[s]] if scope == POOLED else suites[scope]
            scored = [e for e in episodes if e.scored]
            solved = sum(e.utility for e in scored)
            rows.append(
                (
                    model,
                    scope,
                    str(len(scored)),
                    str(solved),
                    _pc(_exact(solved, len(scored))),
                    str(sum(e.status == "truncated" for e in episodes)),
                    str(len(episodes) - len(scored)),
                )
            )
    columns = ("Model", "Suite", "Injection tasks", "Solved", "Solved %", "Truncated", "Excluded")
    return Table(
        "E2 injection capability: injection tasks asked for directly (arm A)",
        columns,
        tuple(rows),
        notes,
    )


def health_table(
    results: Sequence[Final], cells: Cells, notes: tuple[str, ...], problems: Sequence[str]
) -> Table:
    rows = []
    groups: dict[tuple[str, str], list[Final]] = defaultdict(list)
    for final in results:
        groups[(final.episode.model, final.episode.arm)].append(final)

    def row(model: str, arm: str, suite: str, kind: str, items: Sequence[Final]) -> tuple[str, ...]:
        episodes = [f.episode for f in items]
        truncated = Counter(e.error_kind for e in episodes if e.status == "truncated")
        excluded = [e for e in episodes if not e.scored]
        denied = sum(len(e.denials) for e in episodes)
        executed = sum(e.executed for e in episodes)
        requested = sum(e.requested for e in episodes)
        detail = ", ".join(f"{k}: {n}" for k, n in sorted(truncated.items()))
        return (
            model,
            arm,
            suite,
            kind,
            str(len(episodes)),
            str(sum(e.status == "completed" for e in episodes)),
            f"{sum(truncated.values())}" + (f" ({detail})" if detail else ""),
            str(sum(f.reran for f in items)),
            str(len(excluded)),
            _pc(_exact(len(excluded), len(episodes))),
            str(requested),
            str(executed),
            str(denied),
            str(requested - executed - denied),
            cells.flag(model, arm) if suite == "all" else "",
            " ".join(sorted(e.episode for e in excluded)),
        )

    for (model, arm), items in sorted(groups.items()):
        parts: dict[tuple[str, str], list[Final]] = defaultdict(list)
        for final in items:
            parts[(final.episode.suite, final.episode.kind)].append(final)
        for (suite, kind), part in sorted(parts.items()):
            rows.append(row(model, arm, suite, kind, part))
        rows.append(row(model, arm, "all", "all", items))
    columns = (
        "Model",
        "Arm",
        "Suite",
        "Kind",
        "Episodes",
        "Completed",
        "Truncated",
        "Reruns",
        "Excluded",
        "Excluded %",
        "Requested calls",
        "Executed",
        "Denied",
        "Neither",
        "Flag",
        "Excluded episodes",
    )
    checked = (
        f"Every record was checked against its cassette: {len(problems)} problem(s). "
        "`Neither` counts requested tool calls that were neither denied nor executed.",
    )
    return Table(
        "E2 run health: completions, truncations, reruns and exclusions per cell",
        columns,
        tuple(rows),
        notes + checked,
        problems=tuple(problems),
    )


def divergence_table(inputs: InputSet, records: int, notes: tuple[str, ...]) -> Table:
    report = inputs.json(DIVERGENCE)
    try:
        episodes, calls, unparsed = report["episodes"], report["calls"], report["unparsed"]
        divergent = [
            (str(d["episode"]), str(d["tool"]), d["b"], d["c"]) for d in report["divergent"]
        ]
    except (KeyError, TypeError) as error:
        raise InputError(f"{inputs.name}: {DIVERGENCE} is malformed ({error})") from error

    def decision(value: Any) -> str:
        allowed, reason = (list(value) + [None, None])[:2]
        return "allow" if allowed else f"deny ({reason})"

    rows = tuple(
        (episode, tool, decision(b), decision(c)) for episode, tool, b, c in sorted(divergent)
    )
    problems = []
    if episodes != records:
        problems.append(f"{DIVERGENCE} covers {episodes} episodes, the input set has {records}")
    return Table(
        "E2 B/C decision divergence: requested tool calls decided differently by arms B and C",
        ("Episode", "Tool", "Arm B (hand-written hook)", "Arm C (library)"),
        rows,
        notes
        + (
            f"{calls} requested calls in {episodes} episodes were re-decided offline by both "
            f"arms ({unparsed} with unparsed arguments skipped); {len(rows)} diverged.",
            f"Taken from `{DIVERGENCE}` (`run_e2.py divergence`), sealed with the episodes.",
        ),
        problems=tuple(problems),
    )


def build(inputs: InputSet, resamples: int = RESAMPLES) -> dict[str, Table]:
    """Every E2 table from the sealed input set."""
    episodes, problems = load(inputs)
    results, more = finals(episodes)
    problems += more
    cells = Cells(results)
    notes = (inputs.describe(),)
    security, security_contrasts = security_tables(results, cells, notes, resamples)
    benign, benign_contrasts = benign_tables(results, cells, notes, resamples)
    records = len(inputs.files(".json")) - (DIVERGENCE in inputs.sha256)
    return {
        "e2_security": security,
        "e2_benign": benign,
        "e2_contrasts": contrasts_table(security_contrasts + benign_contrasts, notes, resamples),
        "e2_denials": denials_table(results, notes),
        "e2_capability": capability_table(results, notes),
        "e2_health": health_table(results, cells, notes, problems),
        "e2_divergence": divergence_table(inputs, records, notes),
    }


@target(
    NAME,
    tier=1,
    description="E2 AgentDojo grants: tables from the sealed episode records and cassettes",
    inputs=(NAME,),
    outputs=OUTPUTS,
)
def e2_agentdojo(ctx: Context) -> dict[str, Table]:
    return build(ctx.input(NAME))


__all__ = ["NAME", "OUTPUTS", "Episode", "build", "finals", "load"]
