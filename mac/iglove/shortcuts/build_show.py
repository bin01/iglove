"""Build and sign "iglove-show": reads battery level, Wi-Fi network name, iOS version and model and shows them on
screen as one line ("IGLOVE battery=42 wifi=... ios=... model=..."), for iglove to read with text recognition.
Nothing is sent over the network, so iOS has no data-sharing prompt to show.

  uv run python shortcuts/build_show.py [--no-wifi]  ->  shortcuts/iglove-show.shortcut (signed)
"""

import plistlib
import subprocess
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).parent
OBJ = "￼"


def build(wifi_name: bool = True) -> dict:
    battery, wifi, ios, model = (str(uuid.uuid4()).upper() for _ in range(4))
    parts: list[tuple[str, str | None, str | None]] = [("IGLOVE battery=", battery, "Battery Level")]
    if wifi_name:
        parts.append((" wifi=", wifi, "Network Details"))
    parts += [(" ios=", ios, "Device Details"), (" model=", model, "Device Details"), (" END", None, None)]
    string, attachments = "", {}
    for prefix, uid, name in parts:
        string += prefix
        if uid:
            attachments[f"{{{len(string)}, 1}}"] = {"OutputUUID": uid, "Type": "ActionOutput", "OutputName": name}
            string += OBJ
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
        {"WFWorkflowActionIdentifier": "is.workflow.actions.showresult",
         "WFWorkflowActionParameters": {"Text": {"Value": {"string": string, "attachmentsByRange": attachments},
                                                 "WFSerializationType": "WFTextTokenString"}}},
    ]
    return {"WFWorkflowActions": actions, "WFWorkflowClientVersion": "2607.0.0", "WFWorkflowMinimumClientVersion": 900,
            "WFWorkflowMinimumClientVersionString": "900",
            "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4282601983, "WFWorkflowIconGlyphNumber": 59511},
            "WFWorkflowImportQuestions": [], "WFWorkflowInputContentItemClasses": [], "WFWorkflowTypes": [],
            "WFWorkflowOutputContentItemClasses": [], "WFWorkflowHasOutputFallback": False,
            "WFWorkflowHasShortcutInputVariables": False, "WFQuickActionSurfaces": []}


def main() -> None:
    wifi = "--no-wifi" not in sys.argv
    name = "iglove-show" if wifi else "iglove-show-nowifi"
    raw, signed = HERE / f"{name}.unsigned.shortcut", HERE / f"{name}.shortcut"
    raw.write_bytes(plistlib.dumps(build(wifi), fmt=plistlib.FMT_BINARY))
    r = subprocess.run(["shortcuts", "sign", "--mode", "anyone", "--input", str(raw), "--output", str(signed)],
                       capture_output=True, text=True, check=False)
    raw.unlink()
    if r.returncode != 0:
        sys.exit(f"signing failed: {r.stderr.strip() or r.stdout.strip()}")
    print(f"signed: {signed} ({signed.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
