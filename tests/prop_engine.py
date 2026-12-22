"""Zero-dependency pure-Python property-based testing & stateful model engine (stdlib only).

Features:
- Deterministic seeded generation (`LOCEZOS_PROP_SEED`, `LOCEZOS_PROP_EXAMPLES`, `LOCEZOS_PROP_MAX_SHRINKS`)
- Integrated lazy rose-tree shrinking (`Tree[T]`): `map`, `flatmap`, and `filter` shrink automatically
  while preserving dependent construction invariants
- Composable strategies (`just`, `booleans`, `integers`, `floats`, `sampled_from`, `one_of`,
  `weighted_one_of`, `optional`, `tuples`, `lists`, `sets`, `dicts`, `fixed_dicts`, `text`, `builds`)
- `@property_test` / `@forall` decorators compatible with `unittest.TestCase` and plain functions
- `RuleBasedStateMachine` (`@rule`, `@invariant`, `run_state_machine`) with 2-phase trace shrinking
  (delta-debugging step deletion + per-step argument tree shrinking)
"""

from __future__ import annotations

from dataclasses import dataclass
import functools
import inspect
import math
import os
import random
import traceback
from typing import Any, Callable, Generic, Iterable, Iterator, Sequence, TypeVar
import zlib

T = TypeVar("T")
U = TypeVar("U")
K = TypeVar("K")
V = TypeVar("V")

DEFAULT_EXAMPLES = 60
DEFAULT_MAX_SHRINKS = 200


class AssumeRejected(Exception):
    """Raised by `assume(False)` to discard an example that fails a precondition."""


class PropertyFailure(AssertionError):
    """Raised when a property or stateful invariant fails, carrying seed and shrunk counterexample."""


def assume(condition: bool) -> None:
    if not condition:
        raise AssumeRejected()


def _empty_children() -> tuple[Tree[Any], ...]:
    return ()


def _default_seed(name: str) -> int:
    env_seed = os.environ.get("LOCEZOS_PROP_SEED", "").strip()
    if env_seed:
        try:
            return int(env_seed, 0)
        except ValueError:
            return zlib.crc32(env_seed.encode("utf-8")) & 0xFFFFFFFF
    return zlib.crc32(name.encode("utf-8")) & 0xFFFFFFFF


def _default_examples(explicit: int | None) -> int:
    if explicit is not None:
        return max(1, explicit)
    env_val = os.environ.get("LOCEZOS_PROP_EXAMPLES", "").strip()
    if env_val.isdigit() and int(env_val) > 0:
        return int(env_val)
    return DEFAULT_EXAMPLES


def _default_max_shrinks(explicit: int | None) -> int:
    if explicit is not None:
        return max(0, explicit)
    env_val = os.environ.get("LOCEZOS_PROP_MAX_SHRINKS", "").strip()
    if env_val.isdigit():
        return int(env_val)
    return DEFAULT_MAX_SHRINKS


# ---------------------------------------------------------------------------
# Lazy Rose Tree (integrated shrinking)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Tree(Generic[T]):
    """Value paired with a lazy iterable of strictly simpler shrink candidates."""

    value: T
    _children: Callable[[], Iterable[Tree[T]]] = _empty_children

    def children(self) -> Iterable[Tree[T]]:
        return self._children()

    def map(self, fn: Callable[[T], U]) -> Tree[U]:
        return Tree(fn(self.value), lambda: (c.map(fn) for c in self.children()))

    def flatmap(self, fn: Callable[[T], Tree[U]]) -> Tree[U]:
        inner = fn(self.value)

        def _kids() -> Iterator[Tree[U]]:
            for c in self.children():
                yield c.flatmap(fn)
            yield from inner.children()

        return Tree(inner.value, _kids)

    def filter(self, pred: Callable[[T], bool]) -> Tree[T] | None:
        if not pred(self.value):
            return None

        def _kids() -> Iterator[Tree[T]]:
            for c in self.children():
                kept = c.filter(pred)
                if kept is not None:
                    yield kept

        return Tree(self.value, _kids)


# ---------------------------------------------------------------------------
# Composable Strategy abstraction
# ---------------------------------------------------------------------------

class Strategy(Generic[T]):
    """Composable generator producing `Tree[T]` with optional deterministic boundary edge cases."""

    def __init__(
        self,
        draw_fn: Callable[[random.Random, int], Tree[T]],
        *,
        edge_cases: Sequence[T | Tree[T]] = (),
    ) -> None:
        self._draw_fn = draw_fn
        self.edge_cases: tuple[Tree[T], ...] = tuple(
            e if isinstance(e, Tree) else Tree(e) for e in edge_cases
        )

    def draw(self, rng: random.Random, size: int = 50) -> Tree[T]:
        return self._draw_fn(rng, size)

    def example(self, seed: int = 0, size: int = 35) -> T:
        return self.draw(random.Random(seed), size).value

    def with_edges(self, *edges: T | Tree[T]) -> Strategy[T]:
        return Strategy(self._draw_fn, edge_cases=(*self.edge_cases, *edges))

    def map(self, fn: Callable[[T], U]) -> Strategy[U]:
        mapped_edges: list[Tree[U]] = []
        for e in self.edge_cases:
            try:
                mapped_edges.append(e.map(fn))
            except Exception:
                pass
        return Strategy(lambda rng, size: self.draw(rng, size).map(fn), edge_cases=mapped_edges)

    def flatmap(self, fn: Callable[[T], Strategy[U]]) -> Strategy[U]:
        def _draw(rng: random.Random, size: int) -> Tree[U]:
            outer = self.draw(rng, size)
            sub_seed = rng.getrandbits(64)
            return outer.flatmap(lambda val: fn(val).draw(random.Random(sub_seed), size))

        return Strategy(_draw)

    def filter(self, pred: Callable[[T], bool], *, max_tries: int = 100) -> Strategy[T]:
        filtered_edges = tuple(kept for e in self.edge_cases if (kept := e.filter(pred)) is not None)

        def _draw(rng: random.Random, size: int) -> Tree[T]:
            for _ in range(max_tries):
                tree = self.draw(rng, size)
                kept = tree.filter(pred)
                if kept is not None:
                    return kept
            raise AssumeRejected(f"filter rejected {max_tries} consecutive draws")

        return Strategy(_draw, edge_cases=filtered_edges)


# ---------------------------------------------------------------------------
# Primitive & Combinator Strategies
# ---------------------------------------------------------------------------

def just(value: T) -> Strategy[T]:
    return Strategy(lambda _rng, _size: Tree(value), edge_cases=(value,))


def booleans() -> Strategy[bool]:
    def _draw(rng: random.Random, _size: int) -> Tree[bool]:
        val = rng.choice((False, True))
        return Tree(val, (lambda: (Tree(False),)) if val else _empty_children)

    return Strategy(_draw, edge_cases=(Tree(False), Tree(True, lambda: (Tree(False),))))


def _int_tree(val: int, target: int) -> Tree[int]:
    if val == target:
        return Tree(val)

    def _kids() -> Iterator[Tree[int]]:
        yield Tree(target)
        diff = val - target
        step = diff // 2 if diff > 0 else -((-diff) // 2)
        seen = {val, target}
        while step != 0:
            cand = val - step
            if cand not in seen:
                seen.add(cand)
                yield _int_tree(cand, target)
            if abs(step) == 1:
                break
            step = step // 2 if step > 0 else -((-step) // 2)
        near = val - (1 if diff > 0 else -1)
        if near not in seen:
            yield _int_tree(near, target)

    return Tree(val, _kids)


def integers(min_value: int = 0, max_value: int = 100) -> Strategy[int]:
    if min_value > max_value:
        raise ValueError(f"integers: min_value ({min_value}) > max_value ({max_value})")
    target = 0 if min_value <= 0 <= max_value else (min_value if min_value > 0 else max_value)
    edges = [min_value, max_value]
    for e in (0, 1, -1):
        if min_value <= e <= max_value and e not in edges:
            edges.append(e)

    def _draw(rng: random.Random, size: int) -> Tree[int]:
        if size <= 10 and rng.random() < 0.35:
            val = rng.choice(edges)
        elif size < 60 and rng.random() < 0.65:
            span = max(1, round((max_value - min_value) * (max(size, 5) / 100.0)))
            lo = max(min_value, target - span)
            hi = min(max_value, target + span)
            val = rng.randint(lo, hi)
        else:
            val = rng.randint(min_value, max_value)
        return _int_tree(val, target)

    return Strategy(_draw, edge_cases=[_int_tree(e, target) for e in edges])


def _float_tree(val: float, target: float) -> Tree[float]:
    if val == target:
        return Tree(val)

    def _kids() -> Iterator[Tree[float]]:
        yield Tree(target)
        trunc = float(int(val))
        if trunc != val and min(val, target) <= trunc <= max(val, target):
            yield _float_tree(trunc, target)
        mid = round((val + target) / 2.0, 4)
        if mid != val and mid != target:
            yield _float_tree(mid, target)

    return Tree(val, _kids)


def floats(
    min_value: float = 0.0,
    max_value: float = 100.0,
    *,
    allow_nan: bool = False,
    allow_infinity: bool = False,
) -> Strategy[float]:
    if min_value > max_value:
        raise ValueError(f"floats: min_value ({min_value}) > max_value ({max_value})")
    target = 0.0 if min_value <= 0.0 <= max_value else (min_value if min_value > 0.0 else max_value)
    edges: list[float] = [float(min_value), float(max_value)]
    if min_value <= 0.0 <= max_value and 0.0 not in edges:
        edges.append(0.0)
    if allow_nan:
        edges.append(float("nan"))
    if allow_infinity:
        edges.extend((float("inf"), float("-inf")))

    def _draw(rng: random.Random, size: int) -> Tree[float]:
        if allow_nan and rng.random() < 0.05:
            return Tree(float("nan"), lambda: (Tree(target),))
        if allow_infinity and rng.random() < 0.05:
            return Tree(rng.choice((float("inf"), float("-inf"))), lambda: (Tree(target),))
        val = round(rng.uniform(min_value, max_value), 3)
        return _float_tree(val, target)

    edge_trees = [
        Tree(e, lambda: (Tree(target),)) if (math.isnan(e) or math.isinf(e)) else _float_tree(e, target)
        for e in edges
    ]
    return Strategy(_draw, edge_cases=edge_trees)


def sampled_from(elements: Sequence[T]) -> Strategy[T]:
    items = tuple(elements)
    if not items:
        raise ValueError("sampled_from requires a non-empty sequence")
    return integers(0, len(items) - 1).map(items.__getitem__)


def one_of(*strategies: Strategy[Any]) -> Strategy[Any]:
    if not strategies:
        raise ValueError("one_of requires at least one strategy")
    edges: list[Any] = []
    for s in strategies:
        if s.edge_cases:
            edges.append(s.edge_cases[0])
    strat = integers(0, len(strategies) - 1).flatmap(lambda idx: strategies[idx])
    return Strategy(strat._draw_fn, edge_cases=edges)


def weighted_one_of(weighted: Sequence[tuple[float, Strategy[Any]]]) -> Strategy[Any]:
    if not weighted:
        raise ValueError("weighted_one_of requires at least one (weight, strategy) pair")
    weights = [w for w, _ in weighted]
    strats = [s for _, s in weighted]
    edges = [s.edge_cases[0] for s in strats if s.edge_cases]

    def _draw(rng: random.Random, size: int) -> Tree[Any]:
        idx = rng.choices(range(len(strats)), weights=weights, k=1)[0]
        sub_seed = rng.getrandbits(64)
        return _int_tree(idx, 0).flatmap(lambda i: strats[i].draw(random.Random(sub_seed), size))

    return Strategy(_draw, edge_cases=edges)


def optional(strat: Strategy[T]) -> Strategy[T | None]:
    return one_of(just(None), strat)


def _tuple_tree(trees: tuple[Tree[Any], ...]) -> Tree[tuple[Any, ...]]:
    val = tuple(t.value for t in trees)

    def _kids() -> Iterator[Tree[tuple[Any, ...]]]:
        for i, t in enumerate(trees):
            for child in t.children():
                yield _tuple_tree((*trees[:i], child, *trees[i + 1 :]))

    return Tree(val, _kids)


def tuples(*strategies: Strategy[Any]) -> Strategy[tuple[Any, ...]]:
    def _draw(rng: random.Random, size: int) -> Tree[tuple[Any, ...]]:
        return _tuple_tree(tuple(s.draw(rng, size) for s in strategies))

    return Strategy(_draw)


def _list_tree(
    trees: tuple[Tree[T], ...],
    min_size: int,
    unique_by: Callable[[T], Any] | None = None,
) -> Tree[list[T]]:
    val = [t.value for t in trees]

    def _valid(cand: tuple[Tree[T], ...]) -> bool:
        if unique_by is None:
            return True
        seen: set[Any] = set()
        for t in cand:
            k = unique_by(t.value)
            if k in seen:
                return False
            seen.add(k)
        return True

    def _kids() -> Iterator[Tree[list[T]]]:
        n = len(trees)
        # 1. Binary chunk removals (fast shrinking for long lists)
        if n > min_size:
            if min_size == 0 and n > 1:
                yield Tree([])
            chunk = max(1, (n - min_size) // 2)
            while chunk >= 1:
                if n - chunk >= min_size:
                    for start in range(0, n - chunk + 1, chunk):
                        sub = trees[:start] + trees[start + chunk :]
                        if len(sub) >= min_size:
                            yield _list_tree(sub, min_size, unique_by)
                if chunk == 1:
                    break
                chunk //= 2
        # 2. Shrink individual elements in place
        for i, t in enumerate(trees):
            for child in t.children():
                cand = (*trees[:i], child, *trees[i + 1 :])
                if _valid(cand):
                    yield _list_tree(cand, min_size, unique_by)

    return Tree(val, _kids)


def lists(
    elem: Strategy[T],
    *,
    min_size: int = 0,
    max_size: int = 10,
    unique_by: Callable[[T], Any] | None = None,
) -> Strategy[list[T]]:
    if min_size < 0 or min_size > max_size:
        raise ValueError(f"lists: invalid bounds ({min_size}, {max_size})")
    edges: list[list[T]] = []
    if min_size == 0:
        edges.append([])

    def _draw(rng: random.Random, size: int) -> Tree[list[T]]:
        scaled_max = min_size + round((max_size - min_size) * min(max(size, 0), 100) / 100.0)
        target_len = rng.randint(min_size, max(min_size, scaled_max))
        picked: list[Tree[T]] = []
        seen: set[Any] = set()
        attempts = 0
        max_attempts = max(20, target_len * 10)
        while len(picked) < target_len and attempts < max_attempts:
            attempts += 1
            t = elem.draw(rng, size)
            if unique_by is not None:
                key = unique_by(t.value)
                if key in seen:
                    continue
                seen.add(key)
            picked.append(t)
        if len(picked) < min_size:
            raise AssumeRejected(f"could not draw {min_size} unique elements")
        return _list_tree(tuple(picked), min_size, unique_by)

    return Strategy(_draw, edge_cases=edges)


def sets(elem: Strategy[T], *, min_size: int = 0, max_size: int = 10) -> Strategy[set[T]]:
    return lists(elem, min_size=min_size, max_size=max_size, unique_by=lambda x: x).map(set)


def dicts(
    keys: Strategy[K],
    values: Strategy[V],
    *,
    min_size: int = 0,
    max_size: int = 8,
) -> Strategy[dict[K, V]]:
    return lists(
        tuples(keys, values),
        min_size=min_size,
        max_size=max_size,
        unique_by=lambda kv: kv[0],
    ).map(dict)


def fixed_dicts(mapping: dict[str, Strategy[Any]]) -> Strategy[dict[str, Any]]:
    keys = tuple(mapping.keys())
    strats = tuple(mapping[k] for k in keys)
    return tuples(*strats).map(lambda vals: dict(zip(keys, vals)))


def text(
    alphabet: str | Sequence[str] = "abcdefghijklmnopqrstuvwxyz0123456789_-",
    *,
    min_size: int = 0,
    max_size: int = 16,
) -> Strategy[str]:
    chars = tuple(alphabet)
    if not chars:
        raise ValueError("text requires a non-empty alphabet")
    return lists(sampled_from(chars), min_size=min_size, max_size=max_size).map("".join)


def builds(fn: Callable[..., T], *args: Strategy[Any], **kwargs: Strategy[Any]) -> Strategy[T]:
    kw_keys = tuple(kwargs.keys())
    all_strats = (*args, *(kwargs[k] for k in kw_keys))
    n_pos = len(args)

    def _combine(vals: tuple[Any, ...]) -> T:
        return fn(*vals[:n_pos], **dict(zip(kw_keys, vals[n_pos:])))

    return tuples(*all_strats).map(_combine)


# ---------------------------------------------------------------------------
# Property Runner & Shrinking Loop
# ---------------------------------------------------------------------------

def _shrink_tree(
    root: Tree[T],
    exc: Exception,
    check_fn: Callable[[T], None],
    max_shrinks: int,
) -> tuple[T, Exception, int]:
    best = root
    best_exc = exc
    shrinks = 0
    seen: set[str] = {repr(root.value)}

    while shrinks < max_shrinks:
        improved = False
        for child in best.children():
            key = repr(child.value)
            if key in seen:
                continue
            seen.add(key)
            try:
                check_fn(child.value)
            except AssumeRejected:
                continue
            except Exception as child_exc:
                best = child
                best_exc = child_exc
                shrinks += 1
                improved = True
                break
        if not improved:
            break
    return best.value, best_exc, shrinks


def check_property(
    fn: Callable[..., None],
    strategies: dict[str, Strategy[Any]],
    *,
    examples: int | None = None,
    seed: int | None = None,
    max_shrinks: int | None = None,
    name: str | None = None,
) -> None:
    """Execute `fn(**drawn)` over seeded examples, shrinking any failure to a minimal counterexample."""
    label = name or getattr(fn, "__qualname__", repr(fn))
    resolved_seed = _default_seed(label) if seed is None else seed
    n_examples = _default_examples(examples)
    shrink_budget = _default_max_shrinks(max_shrinks)
    rng = random.Random(resolved_seed)

    keys = tuple(strategies.keys())
    combined = fixed_dicts(strategies)

    # Collect a bounded prefix of deterministic edge-case combinations (preserving shrink trees!)
    edge_combos: list[Tree[dict[str, Any]]] = []
    if all(strategies[k].edge_cases for k in keys) and keys:
        max_edge_count = min(max(len(strategies[k].edge_cases) for k in keys), max(1, n_examples // 4))
        for i in range(max_edge_count):
            coord_trees = tuple(
                strategies[k].edge_cases[i % len(strategies[k].edge_cases)]
                for k in keys
            )
            edge_combos.append(_tuple_tree(coord_trees).map(lambda vals: dict(zip(keys, vals))))

    passed = 0
    rejected = 0
    max_rejections = max(50, n_examples * 5)

    for idx in range(n_examples + max_rejections):
        if passed >= n_examples:
            break
        size = 0 if n_examples <= 1 else round(100 * passed / (n_examples - 1))
        if idx < len(edge_combos):
            tree = edge_combos[idx]
        else:
            try:
                tree = combined.draw(rng, size)
            except AssumeRejected:
                rejected += 1
                if rejected > max_rejections:
                    raise PropertyFailure(f"{label}: exceeded {max_rejections} rejected draws (seed={resolved_seed})")
                continue

        try:
            fn(**tree.value)
            passed += 1
        except AssumeRejected:
            rejected += 1
            if rejected > max_rejections:
                raise PropertyFailure(f"{label}: exceeded {max_rejections} assume() rejections (seed={resolved_seed})")
            continue
        except Exception as exc:
            shrunk_val, shrunk_exc, n_shrinks = _shrink_tree(
                tree,
                exc,
                lambda kw: fn(**kw),
                shrink_budget,
            )
            tb_tail = "".join(traceback.format_exception_only(type(shrunk_exc), shrunk_exc)).strip()
            msg = (
                f"Property failed: {label}\n"
                f"  Reproduce: LOCEZOS_PROP_SEED={resolved_seed}\n"
                f"  Example:   #{passed + 1}/{n_examples} (shrunk in {n_shrinks} step(s))\n"
                f"  Falsifying counterexample: {shrunk_val!r}\n"
                f"  Error:     {tb_tail}"
            )
            raise PropertyFailure(msg) from shrunk_exc


def property_test(
    *,
    examples: int | None = None,
    seed: int | None = None,
    max_shrinks: int | None = None,
    **strategies: Strategy[Any],
) -> Callable[[Callable[..., None]], Callable[..., None]]:
    """Decorator turning a test function or `unittest.TestCase` method into a property test."""
    if not strategies:
        raise ValueError("property_test requires at least one keyword strategy")

    def _decorator(func: Callable[..., None]) -> Callable[..., None]:
        sig = inspect.signature(func)
        params = list(sig.parameters.keys())
        is_method = bool(params and params[0] == "self")

        @functools.wraps(func)
        def _wrapper(*args: Any, **kwargs: Any) -> None:
            if is_method:
                self_obj = args[0]
                bound = lambda **drawn: func(self_obj, **drawn)
            else:
                bound = func
            check_property(
                bound,
                strategies,
                examples=examples,
                seed=seed,
                max_shrinks=max_shrinks,
                name=func.__qualname__,
            )

        return _wrapper

    return _decorator


forall = property_test


# ---------------------------------------------------------------------------
# Stateful Model Testing (RuleBasedStateMachine + 2-phase trace shrinker)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _RuleSpec:
    name: str
    fn: Callable[..., Any]
    arg_specs: dict[str, Strategy[Any] | Callable[[Any], Strategy[Any]]]
    precond: Callable[[Any], bool] | None


@dataclass(frozen=True)
class _Step:
    rule_name: str
    arg_trees: dict[str, Tree[Any]]

    @property
    def args(self) -> dict[str, Any]:
        return {k: t.value for k, t in self.arg_trees.items()}

    def format(self) -> str:
        rendered = ", ".join(f"{k}={v!r}" for k, v in self.args.items())
        return f"{self.rule_name}({rendered})"


def rule(
    *,
    precond: Callable[[Any], bool] | None = None,
    **arg_specs: Strategy[Any] | Callable[[Any], Strategy[Any]],
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Mark a `RuleBasedStateMachine` method as a transition rule.

    Each keyword value may be a `Strategy[T]` OR a callable `lambda machine: Strategy[T]`
    evaluated dynamically against the live machine state before invoking the rule.
    """
    def _decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        setattr(fn, "_prop_rule_meta", (arg_specs, precond))
        return fn

    return _decorator


def invariant() -> Callable[[Callable[[Any], None]], Callable[[Any], None]]:
    """Mark a `RuleBasedStateMachine` method to be asserted after setup and every rule step."""
    def _decorator(fn: Callable[[Any], None]) -> Callable[[Any], None]:
        setattr(fn, "_prop_is_invariant", True)
        return fn

    return _decorator


class RuleBasedStateMachine:
    """Base class for stateful model-vs-SUT property tests."""

    def setup(self, rng: random.Random) -> None:
        """Initialize fresh model & SUT state for one trace."""

    def teardown(self) -> None:
        """Clean up temporary resources (always called via finally)."""

    @classmethod
    def _collect_rules_and_invariants(cls) -> tuple[list[_RuleSpec], list[Callable[[Any], None]]]:
        rules: list[_RuleSpec] = []
        invariants: list[Callable[[Any], None]] = []
        for name in dir(cls):
            if name.startswith("__"):
                continue
            attr = getattr(cls, name)
            if callable(attr) and hasattr(attr, "_prop_rule_meta"):
                arg_specs, precond = getattr(attr, "_prop_rule_meta")
                rules.append(_RuleSpec(name, attr, dict(arg_specs), precond))
            elif callable(attr) and getattr(attr, "_prop_is_invariant", False):
                invariants.append(attr)
        return rules, invariants


def _replay_trace(
    machine_cls: type[RuleBasedStateMachine],
    rules_by_name: dict[str, _RuleSpec],
    invariants: list[Callable[[Any], None]],
    init_seed: int,
    steps: list[_Step],
) -> tuple[Exception | None, list[_Step]]:
    """Replay a trace from fresh setup; returns (failure_exc_or_None, executed_steps)."""
    machine = machine_cls()
    executed: list[_Step] = []
    try:
        machine.setup(random.Random(init_seed))
        for inv in invariants:
            inv(machine)
        for step in steps:
            rspec = rules_by_name[step.rule_name]
            if rspec.precond is not None and not rspec.precond(machine):
                continue
            executed.append(step)
            rspec.fn(machine, **step.args)
            for inv in invariants:
                inv(machine)
        return None, executed
    except AssumeRejected:
        return None, executed
    except Exception as exc:
        return exc, executed
    finally:
        machine.teardown()


def _shrink_stateful_trace(
    machine_cls: type[RuleBasedStateMachine],
    rules_by_name: dict[str, _RuleSpec],
    invariants: list[Callable[[Any], None]],
    init_seed: int,
    steps: list[_Step],
    initial_exc: Exception,
    max_shrinks: int,
) -> tuple[list[_Step], Exception, int]:
    best_steps = list(steps)
    best_exc = initial_exc
    shrinks = 0

    # Phase 1: Delta-debug step deletions (half chunks down to single steps)
    chunk = max(1, len(best_steps) // 2)
    while len(best_steps) > 1 and shrinks < max_shrinks:
        reduced = False
        i = 0
        while i < len(best_steps) and shrinks < max_shrinks:
            cand = best_steps[:i] + best_steps[i + chunk :]
            if not cand:
                i += chunk
                continue
            exc, executed = _replay_trace(machine_cls, rules_by_name, invariants, init_seed, cand)
            if exc is not None:
                best_steps = executed
                best_exc = exc
                shrinks += 1
                reduced = True
                break
            i += chunk
        if not reduced:
            if chunk == 1:
                break
            chunk = max(1, chunk // 2)

    # Phase 2: Shrink individual step arguments using each arg's rose tree
    for idx in range(len(best_steps)):
        if shrinks >= max_shrinks:
            break
        for arg_name in tuple(best_steps[idx].arg_trees.keys()):
            while shrinks < max_shrinks:
                cur_tree = best_steps[idx].arg_trees[arg_name]
                improved = False
                for child in cur_tree.children():
                    new_trees = {**best_steps[idx].arg_trees, arg_name: child}
                    cand = [*best_steps[:idx], _Step(best_steps[idx].rule_name, new_trees), *best_steps[idx + 1 :]]
                    exc, executed = _replay_trace(machine_cls, rules_by_name, invariants, init_seed, cand)
                    if exc is not None:
                        best_steps = executed if len(executed) <= len(cand) else cand
                        best_exc = exc
                        shrinks += 1
                        improved = True
                        break
                if not improved or idx >= len(best_steps):
                    break

    return best_steps, best_exc, shrinks


def run_state_machine(
    machine_cls: type[RuleBasedStateMachine],
    *,
    examples: int | None = None,
    max_steps: int = 20,
    seed: int | None = None,
    max_shrinks: int | None = None,
) -> None:
    """Run seeded stateful traces against `machine_cls` and shrink any failing trace."""
    rules, invariants = machine_cls._collect_rules_and_invariants()
    if not rules:
        raise ValueError(f"{machine_cls.__name__} defines no @rule methods")
    rules_by_name = {r.name: r for r in rules}

    label = machine_cls.__qualname__
    resolved_seed = _default_seed(label) if seed is None else seed
    n_examples = _default_examples(examples)
    shrink_budget = _default_max_shrinks(max_shrinks)
    master_rng = random.Random(resolved_seed)

    for ex_idx in range(n_examples):
        init_seed = master_rng.getrandbits(64)
        step_rng = random.Random(master_rng.getrandbits(64))
        size = 0 if n_examples <= 1 else round(100 * ex_idx / (n_examples - 1))
        n_steps = step_rng.randint(1, max(1, max_steps))

        machine = machine_cls()
        trace: list[_Step] = []
        failed_exc: Exception | None = None
        try:
            machine.setup(random.Random(init_seed))
            for inv in invariants:
                inv(machine)
            for _ in range(n_steps):
                eligible = [r for r in rules if r.precond is None or r.precond(machine)]
                if not eligible:
                    break
                chosen = step_rng.choice(eligible)
                arg_trees: dict[str, Tree[Any]] = {}
                try:
                    for k, spec in chosen.arg_specs.items():
                        strat = spec(machine) if callable(spec) and not isinstance(spec, Strategy) else spec
                        arg_trees[k] = strat.draw(step_rng, size)
                except AssumeRejected:
                    continue
                step = _Step(chosen.name, arg_trees)
                trace.append(step)
                try:
                    chosen.fn(machine, **step.args)
                except AssumeRejected:
                    trace.pop()
                    continue
                for inv in invariants:
                    inv(machine)
        except Exception as exc:
            failed_exc = exc
        finally:
            machine.teardown()

        if failed_exc is not None:
            shrunk_steps, shrunk_exc, n_shrinks = _shrink_stateful_trace(
                machine_cls,
                rules_by_name,
                invariants,
                init_seed,
                trace,
                failed_exc,
                shrink_budget,
            )
            trace_lines = "\n".join(f"    {i + 1}. {st.format()}" for i, st in enumerate(shrunk_steps)) or "    (failed in setup)"
            tb_tail = "".join(traceback.format_exception_only(type(shrunk_exc), shrunk_exc)).strip()
            msg = (
                f"Stateful invariant failed: {label}\n"
                f"  Reproduce: LOCEZOS_PROP_SEED={resolved_seed}\n"
                f"  Trace:     example #{ex_idx + 1}/{n_examples} ({len(trace)} -> {len(shrunk_steps)} step(s), {n_shrinks} shrink(s))\n"
                f"  Minimal reproducer:\n{trace_lines}\n"
                f"  Error:     {tb_tail}"
            )
            raise PropertyFailure(msg) from shrunk_exc


__all__ = [
    "AssumeRejected",
    "PropertyFailure",
    "RuleBasedStateMachine",
    "Strategy",
    "Tree",
    "assume",
    "booleans",
    "builds",
    "check_property",
    "dicts",
    "fixed_dicts",
    "floats",
    "forall",
    "integers",
    "invariant",
    "just",
    "lists",
    "one_of",
    "optional",
    "property_test",
    "rule",
    "run_state_machine",
    "sampled_from",
    "sets",
    "text",
    "tuples",
    "weighted_one_of",
]
