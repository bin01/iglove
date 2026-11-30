"""Computer toolset actions (Claude's view: pixels of the mirrored screenshot) to the stick's command lines.

A step is either a command line for the stick or ("sleep", seconds). The stick's absolute pointer maps
0..32767 across the screen, so a pixel becomes its fraction of the screenshot.
"""

from dataclasses import dataclass, field

FULL = 32767
DRAG_STEP = 245
FLICK_STEP = 4000
TYPE_CHUNK = 64

Step = str | tuple[str, float]

KEY_NAMES = {
    "return": "enter", "enter": "enter", "kp_enter": "enter", "escape": "esc", "esc": "esc",
    "backspace": "backspace", "tab": "tab", "space": "space", "delete": "delete",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "super": "cmd", "cmd": "cmd", "command": "cmd", "meta": "cmd", "win": "cmd",
    "ctrl": "ctrl", "control": "ctrl", "alt": "alt", "option": "alt", "shift": "shift",
}


class Unsupported(ValueError):
    pass


def key_combo(text: str) -> str:
    parts = []
    for p in text.replace(" ", "").split("+"):
        name = KEY_NAMES.get(p.lower())
        if name:
            parts.append(name)
        elif len(p) == 1:
            parts.append(p.lower() if p.isalpha() else p)
        else:
            raise Unsupported(f"key {p!r} is not available on the iPhone keyboard")
    return "+".join(parts)


@dataclass
class Mapper:
    width: int
    height: int
    transport: str = "usb"
    cursor: tuple[int, int] = field(default=(0, 0))

    def to_abs(self, x: float, y: float) -> tuple[int, int]:
        fx = min(max(x / max(self.width - 1, 1), 0.0), 1.0)
        fy = min(max(y / max(self.height - 1, 1), 0.0), 1.0)
        return round(fx * FULL), round(fy * FULL)

    def _move(self, coord, step: int | None = None) -> list[Step]:
        if coord is None:
            return []
        x, y = coord
        self.cursor = (int(x), int(y))
        ax, ay = self.to_abs(x, y)
        return [f"abs {ax} {ay}" + (f" {step}" if step else "")]

    def _drag(self, start, end, step: int = DRAG_STEP) -> list[Step]:
        return [*self._move(start), "press", *self._move(end, step), "release"]

    def go_home(self) -> list[Step]:
        if self.transport == "usb":
            return ["homescreen", ("sleep", 0.6)]
        bottom = (self.width / 2, self.height - 1)
        mid = (self.width / 2, self.height * 0.55)
        return [*self._drag(bottom, mid, FLICK_STEP), ("sleep", 0.6)]

    def steps(self, name: str, inp: dict) -> list[Step]:
        coord = inp.get("coordinate")
        if name == "left_click":
            return [*self._move(coord), "click"]
        if name in ("double_click", "triple_click"):
            n = 2 if name == "double_click" else 3
            out: list[Step] = [*self._move(coord)]
            for i in range(n):
                out += ["click"] + ([("sleep", 0.05)] if i < n - 1 else [])
            return out
        if name == "right_click":  # no right button on a phone: a long press opens the context menu
            return [*self._move(coord), "press_for 700", ("sleep", 0.8)]
        if name == "middle_click":
            return [*self._move(coord), "click"]
        if name == "left_click_drag":
            return self._drag(inp["start_coordinate"], coord)
        if name == "mouse_move":
            return self._move(coord, DRAG_STEP)
        if name == "left_mouse_down":
            return ["press"]
        if name == "left_mouse_up":
            return ["release"]
        if name == "scroll":
            return self._scroll(inp)
        if name == "type":
            return self._type(inp["text"])
        if name == "key":
            combo = key_combo(inp["text"])
            return [f"key {combo}"] * int(inp.get("repeat", 1))
        if name == "wait":
            return [("sleep", float(inp.get("duration", 1)))]
        raise Unsupported(f"{name} is not supported on the iPhone")

    def _scroll(self, inp: dict) -> list[Step]:
        cx, cy = inp.get("coordinate") or (self.width / 2, self.height / 2)
        amount = max(1, int(inp.get("scroll_amount", 3)))
        direction = inp.get("scroll_direction", "down")
        # A swipe moves content with the finger: to scroll down, drag up. One wheel click ~ 8% of the screen.
        dist_y = min(self.height * 0.08 * amount, self.height * 0.6)
        dist_x = min(self.width * 0.15 * amount, self.width * 0.7)
        dx, dy = {"down": (0, -dist_y), "up": (0, dist_y), "right": (-dist_x, 0), "left": (dist_x, 0)}[direction]
        end = (min(max(cx + dx, 0), self.width - 1), min(max(cy + dy, 0), self.height - 1))
        start = (end[0] - dx, end[1] - dy)
        return [*self._drag(start, end), ("sleep", 0.4)]

    def _type(self, text: str) -> list[Step]:
        out: list[Step] = []
        for i, line in enumerate(text.split("\n")):
            if i:
                out.append("key enter")
            out += [f"type {line[j:j + TYPE_CHUNK]}" for j in range(0, len(line), TYPE_CHUNK)]
        return out
