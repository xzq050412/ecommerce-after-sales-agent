import pytest

from as_agent.domain.money import allocate_cents, div_round_half_up, yuan


@pytest.mark.parametrize(
    ("num", "den", "expected"),
    [(5, 2, 3), (4, 2, 2), (2, 4, 1), (1, 3, 0), (2, 3, 1), (7, 1, 7), (0, 5, 0)],
)
def test_div_round_half_up(num, den, expected):
    assert div_round_half_up(num, den) == expected


def test_div_rejects_non_positive_denominator():
    with pytest.raises(ValueError):
        div_round_half_up(10, 0)


def test_allocate_tail_goes_to_last_item():
    # 100/3 = 33.33 -> [33, 33, 34]
    assert allocate_cents(100, [1, 1, 1]) == [33, 33, 34]
    # 1000 * 100/400 = 250, 1000 * 300/400 = 750
    assert allocate_cents(1000, [100, 300]) == [250, 750]


def test_allocate_sum_always_equals_total():
    import random

    rng = random.Random(7)
    for _ in range(200):
        weights = [rng.randint(1, 5000) for _ in range(rng.randint(1, 5))]
        total = rng.randint(0, 100000)
        shares = allocate_cents(total, weights)
        assert sum(shares) == total
        assert all(s >= 0 for s in shares)


def test_allocate_empty_and_zero_weights():
    assert allocate_cents(100, []) == []
    with pytest.raises(ValueError):
        allocate_cents(100, [0, 0])


def test_yuan_format():
    assert yuan(12345) == "123.45"
    assert yuan(5) == "0.05"
    assert yuan(0) == "0.00"
    assert yuan(-250) == "-2.50"
