"""lab progress and lab test: history, skills, timed runs."""

from tests.test_scenarios import lab, start, submit
from triagelab.core import progress, scenarios


def flat(r):
    return " ".join(r.output.split())


def test_progress_empty(store):
    r = lab("init")
    assert r.exit_code == 0
    assert "Nothing yet" in flat(lab("progress"))


def test_practice_attempt_shows_up(store):
    start("nic-x8")
    submit("--force", "--cause", "1")
    out = flat(lab("progress"))
    assert "1 attempts" in out and "nic-x8" in out
    assert "Skills" in out
    with store.transaction() as tx:
        rows = progress.attempts(tx)
    assert len(rows) == 1 and rows[0]["mode"] == "practice"
    assert rows[0]["lost"]  # nothing fixed, so it lost points somewhere


def test_progress_survives_reset(store):
    start("nic-x8")
    submit("--force", "--cause", "1")
    assert lab("reset", "-y").exit_code == 0
    with store.transaction() as tx:
        assert len(progress.attempts(tx)) == 1


def test_pick_covers_skills_and_is_repeatable():
    a = [sc.id for sc in progress.pick("hard", 3, seed=7)]
    b = [sc.id for sc in progress.pick("hard", 3, seed=7)]
    assert a == b and len(set(a)) == 3
    for sid in a:
        assert scenarios.find(sid).difficulty in ("hard", "expert")
    # three tickets should touch more skills than any one ticket does
    skills = {sk for sid in a for sk in scenarios.find(sid).skills}
    assert len(skills) > max(len(scenarios.find(sid).skills) for sid in a)


def test_pars_stay_in_the_5_to_10_minute_range():
    for sc in scenarios.builtin():
        if sc.difficulty != "tutorial":
            assert 5 <= sc.par_minutes <= 10, sc.id


def test_pick_rejects_bad_input():
    for tier, count in (("nope", 3), ("hard", 0), ("hard", 99)):
        try:
            progress.pick(tier, count, None)
        except progress.ExamError:
            continue
        raise AssertionError((tier, count))


def test_skills_test_rules_and_flow(store, clk):
    r = lab("test", "start", "--count", "2", "--seed", "1", "-y")
    assert r.exit_code == 0, r.output
    assert "ticket 1 of 2" in flat(r)

    # no hints, no hopping to another ticket, no spoilers
    assert lab("scenario", "hint").exit_code == 1
    assert lab("scenario", "start", "nic-x8", "-y").exit_code == 1
    assert lab("test", "start", "-y").exit_code == 1

    clk.advance(60)
    assert "Ticket 1 of 2" in flat(lab("test", "status"))

    r = lab("scenario", "hint")
    assert r.exit_code == 1 and "No hints in a skills test" in flat(r)

    # skip the first one, the second starts on its own
    r = lab("test", "skip", "-y")
    assert r.exit_code == 0 and "ticket 2 of 2" in flat(r)
    with store.transaction() as tx:
        t = progress.active_test(tx)
        assert t["index"] == 1 and t["results"][0]["score"] == 0

    r = lab("test", "skip", "-y")
    out = flat(r)
    assert "Skills test report" in out and "FAIL" in out
    with store.transaction() as tx:
        assert progress.active_test(tx) is None
        done = progress.tests(tx)
    assert len(done) == 1 and done[0]["how"] == "finished" and not done[0]["passed"]
    assert "Skills tests" in flat(lab("progress"))

    # hints work again once it's over
    start("nic-x8")
    assert lab("scenario", "hint").exit_code == 0


def test_abandon_whole_test(store):
    lab("test", "start", "--count", "3", "--seed", "2", "-y")
    r = lab("test", "abandon", "-y")
    assert r.exit_code == 0 and "Skills test report" in flat(r)
    with store.transaction() as tx:
        t = progress.tests(tx)[-1]
        assert progress.active_test(tx) is None
        assert not tx.get_meta(scenarios.ACTIVE)
    assert t["how"] == "abandoned" and len(t["scores"]) == 3
    assert lab("test", "abandon", "-y").output.strip() == "No skills test running."


def test_reset_ends_a_test(store):
    lab("test", "start", "--count", "1", "--seed", "3", "-y")
    r = lab("reset", "-y")
    assert r.exit_code == 0 and "abandoned" in r.output
    with store.transaction() as tx:
        assert progress.active_test(tx) is None


def test_overtime_costs_points_only_when_timed(store, clk):
    lab("test", "start", "--tier", "medium", "--count", "1", "--seed", "4", "-y")
    with store.transaction() as tx:
        sid = progress.active_test(tx)["queue"][0]
    par = scenarios.find(sid).par_minutes
    clk.advance((par + 6) * 60)
    out = submit("--force", "--cause", "1")
    assert "min over par" in out
    with store.transaction() as tx:
        att = progress.attempts(tx)[-1]
    assert att["mode"] == "test"
    assert any(x["kind"] == "overtime" and x["points"] == -12 for x in att["lost"])

    # same slow run in practice: no clock penalty
    start(sid)
    clk.advance((par + 6) * 60)
    assert "min over par" not in submit("--force", "--cause", "1")


def test_scenario_list_goes_easy_to_expert():
    order = [scenarios.TIERS.index(sc.difficulty) for sc in scenarios.builtin()]
    assert order == sorted(order)


def test_abandon_and_stop_end_the_whole_test(store):
    for how in (("scenario", "abandon"), ("test", "stop"), ("test", "abandon")):
        lab("test", "start", "--count", "3", "--seed", "5", "-y")
        r = lab(*how, "-y")
        assert r.exit_code == 0 and "Skills test ended" in flat(r), how
        with store.transaction() as tx:
            assert progress.active_test(tx) is None
            assert len(progress.tests(tx)[-1]["scores"]) == 3
