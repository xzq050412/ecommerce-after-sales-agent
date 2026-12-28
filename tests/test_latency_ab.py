import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_script():
    spec = importlib.util.spec_from_file_location("run_latency_ab", ROOT / "scripts" / "run_latency_ab.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_paired_stats_is_deterministic_and_handles_empty():
    mod = _load_script()
    assert mod.paired_stats([]) == {"n": 0}
    deltas = [100.0, -20.0, 350.0, 40.0, 80.0]
    a = mod.paired_stats(deltas, seed=7, n_boot=200)
    b = mod.paired_stats(deltas, seed=7, n_boot=200)
    assert a == b
    assert a["n"] == 5
    assert a["mean_delta_ms"] == 110.0
    assert a["median_delta_ms"] == 80.0
    assert a["with_vector_slower_ratio"] == 0.8
    lo, hi = a["mean_delta_ci95_ms"]
    assert lo <= a["mean_delta_ms"] <= hi
