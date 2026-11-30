from iglove import routes
from iglove.ocr import TextBox


def box(text, x, y, w=100, h=24):
    return TextBox(text, x, y, w, h, 1.0)


BATTERY = [box("Battery Health", 160, 110, 260), box("Maximum Capacity", 40, 300, 220), box("93%", 480, 300, 50),
           box("Normal", 470, 360, 80)]


def test_slots_find_values_and_labels_next_to_them():
    slots = routes._slots("Your battery Maximum Capacity is 93%, and Battery Health shows Normal.", BATTERY)
    assert [(s.token, s.anchor, s.relation) for s in slots] == [("93%", "Maximum Capacity", "row")]


def test_several_values_in_one_box_are_read_from_their_own_group():
    screen = [box("iPhone Storage", 160, 110, 260), box("iPhone", 40, 300, 80),
              box("288.25 GB of 512 GB used", 300, 300, 260), box("223.75 GB available", 40, 360, 200)]
    answer = "Using 288.25 GB of 512 GB; 223.75 GB available."
    route = routes.Route("g", [], answer, routes._slots(answer, screen))
    later = [box("iPhone", 40, 300, 80), box("290.10 GB of 512 GB used", 300, 300, 260),
             box("221.90 GB available", 40, 360, 200)]
    assert routes.fill(route, later) == "Using 290.10 GB of 512 GB; 221.90 GB available."


def test_a_value_with_no_label_is_read_from_its_position():
    calc = [box("7,006,652", 150, 400, 400)]
    route = routes.Route("g", [], "It shows 7,006,652.", routes._slots("It shows 7,006,652.", calc))
    assert route.slots[0].relation == "pos"
    assert routes.fill(route, [box("12", 400, 410, 60)]) == "It shows 12."


def test_replay_reads_the_new_value_into_the_template():
    route = routes.Route("g", [], "Maximum Capacity is 93%.",
                         routes._slots("Maximum Capacity is 93%.", BATTERY))
    later = [box("Maximum Capacity", 40, 305, 220), box("91%", 482, 302, 50)]
    assert routes.fill(route, later) == "Maximum Capacity is 91%."


def test_replay_fails_when_the_value_is_gone():
    route = routes.Route("g", [], "x 93%", routes._slots("x 93%", BATTERY))
    try:
        routes.fill(route, [box("Something else", 10, 10)])
    except routes.ReplayFailed:
        return
    raise AssertionError("expected ReplayFailed")


def test_quoted_names_are_values_found_below_a_label():
    wifi = [box("Wi-Fi", 50, 600, 80), box("HomeNet", 95, 680, 160)]
    slots = routes._slots('Connected to "HomeNet".', wifi)
    assert [(s.token, s.anchor, s.relation) for s in slots] == [("HomeNet", "Wi-Fi", "below")]
    route = routes.Route("g", [], 'Connected to "HomeNet".', slots)
    assert routes.fill(route, [box("Wi-Fi", 50, 600, 80), box("HomeNet", 95, 682, 140)]) == 'Connected to "HomeNet".'


def test_label_at_picks_the_text_under_the_tap():
    boxes = [box("General", 120, 960, 120), box("Wi-Fi", 120, 1040, 80)]
    assert routes._label_at(boxes, 150, 972) == ("General", 0)
    assert routes._label_at(boxes, 500, 1050) == ("Wi-Fi", 0)  # right side of the row
    assert routes._label_at(boxes, 300, 400) is None


def test_goal_key_ignores_case_space_and_final_dot():
    assert routes.goal_key("  Open Settings.  ") == routes.goal_key("open   settings")


def test_a_name_must_be_where_it_was_and_look_like_a_name():
    root = [box("Wi-Fi", 116, 960, 80), box("HomeNet", 380, 960, 140)]
    route = routes.Route("g", [], 'Connected to "HomeNet".', routes._slots('Connected to "HomeNet".', root))
    wifi_page = [box("Wi-Fi", 200, 340, 120), box("Connect to Wi-Fi, view available networks", 54, 420, 470)]
    try:
        routes.fill(route, wifi_page)
    except routes.ReplayFailed:
        pass
    else:
        raise AssertionError("must not read a sentence from another page as the network name")
    assert routes.fill(route, [box("Wi-Fi", 116, 962, 80), box("HomeNet", 392, 961, 120)]) == 'Connected to "HomeNet".'


def test_keypad_taps_are_batched_but_navigation_is_not():
    steps = [{"action": "spotlight", "args": {"query": "Calculator"}, "small": False}]
    steps += [{"action": "tap", "args": {"x": i, "y": 900}, "small": True} for i in range(4)]
    steps += [{"action": "tap_text", "args": {"text": "General", "nth": 0}, "small": False}]
    out = routes._batch(steps)
    assert [s["action"] for s in out] == ["spotlight", "tap_batch", "tap_text"]
    assert len(out[1]["args"]["taps"]) == 4 and all("small" not in s for s in out)


def test_final_screen_check_needs_most_of_the_recorded_text():
    route = routes.Route("g", [], "", checks=["Battery Health", "Maximum Capacity", "Normal"])
    assert routes.screen_matches(route, [box("Battery Health", 0, 100), box("Maximum Capacity", 0, 300),
                                         box("Normal", 0, 360)])
    assert not routes.screen_matches(route, [box("Settings", 0, 100), box("Wi-Fi", 0, 300)])


def test_values_must_be_whole_tokens_and_not_in_the_status_bar():
    screen = [box("51", 500, 40, 30), box("iPhone", 40, 300, 80), box("288.25 GB of 512 GB used", 300, 300, 260)]
    toks = [sl.token for sl in routes._slots("Using 288.25 GB of 512 GB.", screen)]
    assert "51" not in toks and "288.25 GB" in toks and "512 GB" in toks
    assert routes._in_text("93%", "is 93%, and") and not routes._in_text("51", "512 GB")


def test_ocr_reads_inverted_exclamation_as_i():
    from iglove import ocr

    assert ocr._norm("\u00a1Phone Storage") == ocr._norm("iPhone Storage")


def test_tap_targets_are_exact_or_a_unique_prefix_never_a_substring():
    from iglove import ocr

    rows = [box("Reset Network Settings", 50, 300, 300), box("Share Accessibility Settings", 50, 400, 300)]
    assert ocr.find_tappable(rows, "Settings") == []
    assert ocr.find_tappable(rows + [box("Settings", 100, 100, 120)], "Settings")[0].text == "Settings"
    assert ocr.find_tappable([box("Battery Health", 50, 300, 200)], "Battery")[0].text == "Battery Health"
    assert ocr.find_tappable([box("Battery Health", 50, 300, 200), box("Battery Percentage", 50, 380, 200)],
                             "Battery") == []
