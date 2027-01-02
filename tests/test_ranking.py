import random

from anomalynerd.ranking import rank


def _noise(n=3000, seed=1):
    rng = random.Random(seed)
    return [rng.gauss(0, 1) for _ in range(n)]


def test_a_spike_is_ranked_first_and_scores_above_one():
    v = _noise(); v[1500] += 20
    top = rank(v, top=3)
    assert abs(top[0][0] - 1500) <= 1 and top[0][1] > 1


def test_a_sustained_level_change_is_found():
    v = _noise()
    for i in range(1800, 3000):
        v[i] += 3
    pos = [p for p, _, _ in rank(v, top=3)]
    assert any(abs(p - 1800) <= 100 for p in pos)


def test_pure_noise_has_low_scores():
    top = rank(_noise(), top=3)
    assert all(s < 1.2 for _, s, _ in top)


def test_chosen_positions_are_apart():
    v = _noise(); v[500] += 15; v[520] += 15
    pos = [p for p, _, _ in rank(v, top=3, exclusion=100)]
    assert all(abs(a - b) > 100 for i, a in enumerate(pos) for b in pos[i + 1:])
