from anomalynerd.caption_compare import compare_captions


def test_range_end_is_not_a_negative_value():
    rep = compare_captions("accuracy ranges 0.91-0.93 across seeds",
                           "accuracy between 0.91 and 0.93 across seeds")
    assert "('value', 0.93)" in rep["shared"]
    assert "('value', -0.93)" not in rep["generated_claims"]


def test_thousands_separator_is_one_value():
    rep = compare_captions("trained on 1,000 samples", "trained on 1000 samples")
    assert "('value', 1000.0)" in rep["shared"]


def test_scientific_notation_values_stay_distinct():
    rep = compare_captions("error 1e-3 at convergence", "error 2e-3 at convergence")
    assert "('value', 0.001)" in rep["generated_only"]
    assert "('value', 0.002)" in rep["real_only"]


def test_genuine_negative_still_parsed():
    rep = compare_captions("the effect is -0.5 overall", "the effect is -0.5 overall")
    assert "('value', -0.5)" in rep["shared"]
