# pyright: reportAttributeAccessIssue=false
"""On-device text recognition with Apple's Vision framework: what text is on the screen, and where.

Measured on a 589x1280 phone screenshot (M-series Mac): fast level about 10 ms, accurate level about 90 ms.
Coordinates are pixels of the image passed in, origin top-left, like every other iglove coordinate.
"""

import re
import sys
from dataclasses import dataclass


@dataclass
class TextBox:
    text: str
    x: int
    y: int
    w: int
    h: int
    conf: float

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2


def available() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        import Quartz  # noqa: F401
        import Vision  # noqa: F401
    except ImportError:
        return False
    return True


def recognize(jpeg: bytes, accurate: bool = False) -> list[TextBox]:
    import Quartz
    import Vision
    from Foundation import NSData

    data = NSData.dataWithBytes_length_(jpeg, len(jpeg))
    src = Quartz.CGImageSourceCreateWithData(data, None)
    img = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    w, h = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(0 if accurate else 1)  # 0 accurate, 1 fast
    req.setUsesLanguageCorrection_(accurate)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(img, None)
    handler.performRequests_error_([req], None)
    out = []
    for obs in req.results() or []:
        cand = obs.topCandidates_(1)[0]
        b = obs.boundingBox()  # normalised, origin bottom-left
        out.append(TextBox(str(cand.string()), round(b.origin.x * w), round((1 - b.origin.y - b.size.height) * h),
                           round(b.size.width * w), round(b.size.height * h), float(cand.confidence())))
    out.sort(key=lambda t: (t.y, t.x))
    return out


def _norm(s: str) -> str:
    # Vision reads a leading "i" as "¡" fairly often ("¡Phone Storage", "¡OS Version")
    s = s.replace("\u00a1", "i")
    for sym, word in (("\u00d7", " times "), ("\u00f7", " divide "), ("+", " plus "), ("\u2212", " minus "),
                      ("=", " equals ")):
        s = s.replace(sym, word)  # calculator keys and other symbol-only labels stay matchable
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def find(boxes: list[TextBox], query: str) -> list[TextBox]:
    """Boxes matching query, best first: exact label, then label starting with it, then containing it."""
    q = _norm(query)
    if not q:
        return []
    exact = [b for b in boxes if _norm(b.text) == q]
    starts = [b for b in boxes if _norm(b.text).startswith(q) and b not in exact]
    contains = [b for b in boxes if q in _norm(b.text) and b not in exact and b not in starts]
    return exact + starts + contains


def find_tappable(boxes: list[TextBox], query: str) -> list[TextBox]:
    """Matches safe to TAP: exact labels, else a prefix match only if it is the only one. Never a substring:
    "Settings" must not hit "Reset Network Settings"."""
    q = _norm(query)
    if not q:
        return []
    exact = [b for b in boxes if _norm(b.text) == q]
    if exact:
        return exact
    starts = [b for b in boxes if _norm(b.text).startswith(q + " ") or _norm(b.text) == q]
    return starts if len(starts) == 1 else []


def as_lines(boxes: list[TextBox]) -> str:
    """Compact text rendering of the screen, one recognised line per row with its position."""
    return "\n".join(f"{b.text}  @({b.center[0]},{b.center[1]})" for b in boxes)
