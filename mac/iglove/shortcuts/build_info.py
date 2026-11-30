"""Build and sign the "iglove info" iPhone shortcut: it reads battery level, Wi-Fi network name, iOS version and
model, and POSTs them as JSON to the stick's inbox (whose token can only post, never control the phone).

  uv run python shortcuts/build_info.py  ->  shortcuts/iglove-info.shortcut (signed)
"""

import plistlib
import subprocess
import sys
import uuid
from pathlib import Path

from iglove import config

HERE = Path(__file__).parent
OBJ = "￼"


def var(uid: str, name: str) -> dict:
    """A text field holding one action's output."""
    return {"Value": {"string": OBJ, "attachmentsByRange": {"{0, 1}": {"OutputUUID": uid, "Type": "ActionOutput",
                                                                         "OutputName": name}}},
            "WFSerializationType": "WFTextTokenString"}


def text(s: str) -> dict:
    return {"Value": {"string": s, "attachmentsByRange": {}}, "WFSerializationType": "WFTextTokenString"}


def field(key: str, value: dict) -> dict:
    return {"WFItemType": 0, "WFKey": text(key), "WFValue": value}


def build(url: str, token: str, wifi_name: bool = True) -> dict:
    """wifi_name=False leaves out the Wi-Fi network name: iOS treats it as location data and asks before every
    run that starts outside the Shortcuts app, which a person has to answer."""
    battery, wifi, ios, model = (str(uuid.uuid4()).upper() for _ in range(4))
    actions = [
        {"WFWorkflowActionIdentifier": "is.workflow.actions.getbatterylevel",
         "WFWorkflowActionParameters": {"UUID": battery}},
        *([{"WFWorkflowActionIdentifier": "is.workflow.actions.getwifi",
            "WFWorkflowActionParameters": {"UUID": wifi, "WFNetworkDetailsNetwork": "Wi-Fi",
                                           "WFWiFiDetail": "Network Name"}}] if wifi_name else []),
        {"WFWorkflowActionIdentifier": "is.workflow.actions.getdevicedetails",
         "WFWorkflowActionParameters": {"UUID": ios, "WFDeviceDetail": "System Version"}},
        {"WFWorkflowActionIdentifier": "is.workflow.actions.getdevicedetails",
         "WFWorkflowActionParameters": {"UUID": model, "WFDeviceDetail": "Device Model"}},
        {"WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
         "WFWorkflowActionParameters": {
             "WFURL": url, "WFHTTPMethod": "POST", "WFHTTPBodyType": "JSON", "ShowHeaders": True,
             "WFHTTPHeaders": {"Value": {"WFDictionaryFieldValueItems": [
                 field("Authorization", text(f"Bearer {token}"))]}, "WFSerializationType": "WFDictionaryFieldValue"},
             "WFJSONValues": {"Value": {"WFDictionaryFieldValueItems": [
                 field("kind", text("info")),
                 field("battery_level", var(battery, "Battery Level")),
                 *([field("wifi_network", var(wifi, "Network Details"))] if wifi_name else []),
                 field("ios_version", var(ios, "Device Details")),
                 field("model", var(model, "Device Details")),
             ]}, "WFSerializationType": "WFDictionaryFieldValue"}}},
    ]
    return {"WFWorkflowActions": actions, "WFWorkflowClientVersion": "2607.0.0", "WFWorkflowMinimumClientVersion": 900,
            "WFWorkflowMinimumClientVersionString": "900",
            "WFWorkflowIcon": {"WFWorkflowIconStartColor": 463140863, "WFWorkflowIconGlyphNumber": 59511},
            "WFWorkflowImportQuestions": [], "WFWorkflowInputContentItemClasses": [], "WFWorkflowTypes": [],
            "WFWorkflowOutputContentItemClasses": [], "WFWorkflowHasOutputFallback": False,
            "WFWorkflowHasShortcutInputVariables": False, "WFQuickActionSurfaces": []}


def main() -> None:
    token = (config.HOME / "inbox-token").read_text().strip()
    url = f"{config.STICK_URL}/inbox"
    name = sys.argv[1] if len(sys.argv) > 1 else "iglove-info"
    raw, signed = HERE / f"{name}.unsigned.shortcut", HERE / f"{name}.shortcut"
    raw.write_bytes(plistlib.dumps(build(url, token, wifi_name=name == "iglove-info"), fmt=plistlib.FMT_BINARY))
    r = subprocess.run(["shortcuts", "sign", "--mode", "anyone", "--input", str(raw), "--output", str(signed)],
                       capture_output=True, text=True, check=False)
    raw.unlink()
    if r.returncode != 0:
        sys.exit(f"signing failed: {r.stderr.strip() or r.stdout.strip()}")
    print(f"signed: {signed} ({signed.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
