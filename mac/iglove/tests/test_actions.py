import pytest

from iglove.actions import FULL, Mapper, Unsupported, key_combo


def m(transport="usb"):
    return Mapper(720, 1560, transport)


def test_scaling_corners_and_clamp():
    mp = m()
    assert mp.to_abs(0, 0) == (0, 0)
    assert mp.to_abs(719, 1559) == (FULL, FULL)
    assert mp.to_abs(-5, 99999) == (0, FULL)
    assert mp.to_abs(359.5, 779.5) == (16384, 16384)


def test_tap_and_double_tap():
    assert m().steps("left_click", {"coordinate": [0, 0]}) == ["abs 0 0", "click"]
    assert m().steps("double_click", {"coordinate": [0, 0]}) == ["abs 0 0", "click", ("sleep", 0.05), "click"]
    assert m().steps("left_click", {}) == ["click"]


def test_drag_glides_with_button_held():
    steps = m().steps("left_click_drag", {"start_coordinate": [0, 1559], "coordinate": [0, 0]})
    assert steps == [f"abs 0 {FULL}", "press", "abs 0 0 245", "release"]


def test_scroll_down_swipes_up():
    steps = m().steps("scroll", {"coordinate": [360, 780], "scroll_direction": "down", "scroll_amount": 3})
    start, end = steps[0], steps[2]
    assert start.startswith("abs ") and end.endswith(" 245")
    y0, y1 = int(start.split()[2]), int(end.split()[2])
    assert y1 < y0
    assert steps[1] == "press" and steps[3] == "release"


def test_type_splits_lines_and_chunks():
    steps = m().steps("type", {"text": "a" * 70 + "\nhi"})
    assert steps == ["type " + "a" * 64, "type " + "a" * 6, "key enter", "type hi"]


def test_keys():
    assert key_combo("Return") == "enter"
    assert key_combo("super+space") == "cmd+space"
    assert key_combo("ctrl+A") == "ctrl+a"
    assert m().steps("key", {"text": "BackSpace", "repeat": 3}) == ["key backspace"] * 3
    with pytest.raises(Unsupported):
        key_combo("F5")


def test_go_home_per_transport():
    assert m("usb").go_home()[0] == "homescreen"
    ble = m("ble").go_home()
    assert ble[1] == "press" and ble[2].endswith(" 4000") and ble[3] == "release"


def test_long_press_and_unsupported():
    assert m().steps("right_click", {"coordinate": [10, 10]})[1] == "press_for 700"
    with pytest.raises(Unsupported):
        m().steps("hold_key", {"text": "shift", "duration": 1})
