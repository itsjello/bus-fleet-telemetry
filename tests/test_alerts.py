from app.alerts import evaluate


def run(temps):
    """Feed temperatures through the rule. Returns a list of alerts as dicts."""
    streak, streak_max, open_alert, found = 0, None, None, []
    for index, temp in enumerate(temps):
        decision = evaluate(streak, streak_max, open_alert["max"] if open_alert else None, temp)
        streak, streak_max = decision.hot_streak, decision.streak_max
        if decision.action == "open":
            open_alert = {"opened": index, "closed": None, "max": decision.max_temp_c}
            found.append(open_alert)
        elif decision.action == "update":
            open_alert["max"] = decision.max_temp_c
        elif decision.action == "close":
            open_alert["closed"] = index
            open_alert = None
    return found


def test_example_from_the_brief():
    assert run([54, 56, 57, 58, 56, 52, 53, 49]) == [{"opened": 3, "closed": 7, "max": 58}]


def test_two_hot_readings_or_a_glitch_do_not_alert():
    assert run([56, 56, 45, 58, 45, 56, 56]) == []


def test_exactly_55_is_not_hot():
    assert run([55, 55, 55, 55]) == []


def test_exactly_50_does_not_close():
    assert run([56, 56, 56, 50])[0]["closed"] is None


def test_hovering_around_55_does_not_flap():
    [alert] = run([56, 56, 56] + [54, 56] * 100)
    assert alert["closed"] is None


def test_max_includes_the_readings_before_the_alert_opened():
    assert run([56, 59, 57])[0]["max"] == 59


def test_long_overheat_is_one_alert():
    assert len(run([57] * 3600)) == 1


def test_can_open_again_after_closing():
    assert len(run([56, 56, 56, 49, 56, 56, 56])) == 2
