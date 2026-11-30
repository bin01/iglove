# pyright: reportUndefinedVariable=false, reportInvalidTypeForm=false, reportInvalidStringEscapeSequence=false
"""Bluetooth LE HID-over-GATT peripheral on BlueZ (D-Bus), the stick's equivalent of the firmware's BLE HID mode.

Services: HID (0x1812), Battery (0x180F), Device Information (0x180A). Reports and the report map need an encrypted
link, so the iPhone pairs (Just Works, like the firmware's NimBLE setup).
"""

import asyncio
import logging

from dbus_fast import Variant
from dbus_fast.aio import MessageBus
from dbus_fast.constants import BusType
from dbus_fast.service import PropertyAccess, ServiceInterface, dbus_property, method

from . import reports as r

log = logging.getLogger("iad.ble")

BLUEZ = "org.bluez"
APP = "/io/iad/app"
ADV = "/io/iad/adv"
AGENT = "/io/iad/agent"
APPEARANCE_MOUSE = 0x03C2

REPORT_INPUT, REPORT_OUTPUT = 1, 2


def uuid16(u: int) -> str:
    return f"0000{u:04x}-0000-1000-8000-00805f9b34fb"


class Descriptor(ServiceInterface):
    def __init__(self, path: str, uuid: int, char_path: str, value: bytes, flags: list[str]):
        super().__init__("org.bluez.GattDescriptor1")
        self.path, self._uuid, self._char, self._value, self._flags = path, uuid16(uuid), char_path, value, flags

    @method()
    def ReadValue(self, options: "a{sv}") -> "ay":
        offset = options["offset"].value if "offset" in options else 0
        return self._value[offset:]

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return self._uuid

    @dbus_property(access=PropertyAccess.READ)
    def Characteristic(self) -> "o":
        return self._char

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> "as":
        return self._flags


class Characteristic(ServiceInterface):
    def __init__(self, path: str, uuid: int, service_path: str, flags: list[str], value: bytes = b""):
        super().__init__("org.bluez.GattCharacteristic1")
        self.path, self._uuid, self._service, self._flags = path, uuid16(uuid), service_path, flags
        self.value = value
        self.notifying = False
        self.descriptors: list[Descriptor] = []

    def add_descriptor(self, uuid: int, value: bytes, flags: list[str]) -> Descriptor:
        d = Descriptor(f"{self.path}/d{len(self.descriptors)}", uuid, self.path, value, flags)
        self.descriptors.append(d)
        return d

    def notify(self, value: bytes) -> None:
        self.value = value
        if self.notifying:
            self.emit_properties_changed({"Value": value})

    @method()
    def ReadValue(self, options: "a{sv}") -> "ay":
        offset = options["offset"].value if "offset" in options else 0
        return self.value[offset:]

    @method()
    def WriteValue(self, value: "ay", options: "a{sv}"):
        self.value = bytes(value)

    @method()
    def StartNotify(self):
        self.notifying = True
        log.info("subscribed %s", self._uuid[4:8])

    @method()
    def StopNotify(self):
        self.notifying = False
        log.info("unsubscribed %s", self._uuid[4:8])

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return self._uuid

    @dbus_property(access=PropertyAccess.READ)
    def Service(self) -> "o":
        return self._service

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> "as":
        return self._flags

    @dbus_property(access=PropertyAccess.READ)
    def Value(self) -> "ay":
        return self.value

    @dbus_property(access=PropertyAccess.READ)
    def Notifying(self) -> "b":
        return self.notifying


class Service(ServiceInterface):
    def __init__(self, path: str, uuid: int):
        super().__init__("org.bluez.GattService1")
        self.path, self._uuid = path, uuid16(uuid)
        self.chars: list[Characteristic] = []

    def add(self, uuid: int, flags: list[str], value: bytes = b"") -> Characteristic:
        c = Characteristic(f"{self.path}/c{len(self.chars)}", uuid, self.path, flags, value)
        self.chars.append(c)
        return c

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return self._uuid

    @dbus_property(access=PropertyAccess.READ)
    def Primary(self) -> "b":
        return True


class Advertisement(ServiceInterface):
    def __init__(self, name: str):
        super().__init__("org.bluez.LEAdvertisement1")
        self._name = name

    @method()
    def Release(self):
        log.info("advertisement released")

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> "s":
        return "peripheral"

    @dbus_property(access=PropertyAccess.READ)
    def ServiceUUIDs(self) -> "as":
        return [uuid16(0x1812)]

    @dbus_property(access=PropertyAccess.READ)
    def LocalName(self) -> "s":
        return self._name

    @dbus_property(access=PropertyAccess.READ)
    def Appearance(self) -> "q":
        return APPEARANCE_MOUSE

    @dbus_property(access=PropertyAccess.READ)
    def Discoverable(self) -> "b":
        return True


class Agent(ServiceInterface):
    """Just Works: accept every pairing and mark the device trusted."""

    def __init__(self, on_paired):
        super().__init__("org.bluez.Agent1")
        self._on_paired = on_paired

    @method()
    def Release(self):
        pass

    @method()
    def RequestPinCode(self, device: "o") -> "s":
        return "0000"

    @method()
    def DisplayPinCode(self, device: "o", pincode: "s"):
        pass

    @method()
    def RequestPasskey(self, device: "o") -> "u":
        return 0

    @method()
    def DisplayPasskey(self, device: "o", passkey: "u", entered: "q"):
        pass

    @method()
    def RequestConfirmation(self, device: "o", passkey: "u"):
        self._on_paired(device)

    @method()
    def RequestAuthorization(self, device: "o"):
        self._on_paired(device)

    @method()
    def AuthorizeService(self, device: "o", uuid: "s"):
        pass

    @method()
    def Cancel(self):
        pass


class BleHid:
    transport = "ble"

    def __init__(self, name: str = "iGlove", adapter: str = "hci0"):
        self.name = name
        self.adapter_path = f"/org/bluez/{adapter}"
        self.bus: MessageBus | None = None
        self.services: list[Service] = []
        self.inputs: dict[int, Characteristic] = {}
        self.sent = 0

    def _build(self) -> None:
        hid = Service(f"{APP}/hid", 0x1812)
        hid.add(0x2A4A, ["read"], bytes([0x11, 0x01, 0x00, 0x03]))  # HID Information: bcdHID 1.11, flags 3
        hid.add(0x2A4B, ["read", "encrypt-read"], r.report_map())
        hid.add(0x2A4C, ["write-without-response"], b"\x00")  # Control Point
        hid.add(0x2A4E, ["read", "write-without-response"], b"\x01")  # Protocol Mode: report
        for rid, size in r.INPUT_SIZES.items():
            c = hid.add(0x2A4D, ["read", "notify", "encrypt-read"], bytes(size))
            c.add_descriptor(0x2908, bytes([rid, REPORT_INPUT]), ["read"])
            self.inputs[rid] = c
        led = hid.add(0x2A4D, ["read", "write", "write-without-response", "encrypt-read", "encrypt-write"], b"\x00")
        led.add_descriptor(0x2908, bytes([r.KEYBOARD_ID, REPORT_OUTPUT]), ["read"])

        battery = Service(f"{APP}/bat", 0x180F)
        battery.add(0x2A19, ["read", "notify"], bytes([100]))

        info = Service(f"{APP}/info", 0x180A)
        info.add(0x2A29, ["read"], b"OpenStick iPhone Agent")
        info.add(0x2A50, ["read"], bytes([0x02, 0x09, 0x12, 0x50, 0x51, 0x01, 0x01]))  # PnP: USB VID 0x1209
        self.services = [hid, battery, info]

    def _export(self, bus: MessageBus) -> None:
        for s in self.services:
            bus.export(s.path, s)
            for c in s.chars:
                bus.export(c.path, c)
                for d in c.descriptors:
                    bus.export(d.path, d)

    async def _props(self, path: str):
        assert self.bus
        obj = self.bus.get_proxy_object(BLUEZ, path, await self.bus.introspect(BLUEZ, path))
        return obj

    def _on_paired(self, device: str) -> None:
        log.info("paired %s", device)
        asyncio.get_running_loop().create_task(self._trust(device))

    async def _trust(self, device: str) -> None:
        try:
            obj = await self._props(device)
            await obj.get_interface("org.freedesktop.DBus.Properties").call_set(  # type: ignore[attr-defined]
                "org.bluez.Device1", "Trusted", Variant("b", True))
        except Exception as e:  # noqa: BLE001 - best effort
            log.warning("trust %s: %s", device, e)

    async def start(self) -> None:
        self.bus = bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        self._build()
        self._export(bus)
        bus.export(ADV, Advertisement(self.name))
        bus.export(AGENT, Agent(self._on_paired))

        adapter = await self._props(self.adapter_path)
        props = adapter.get_interface("org.freedesktop.DBus.Properties")
        for prop, value in (("Powered", Variant("b", True)), ("Alias", Variant("s", self.name)),
                            ("Pairable", Variant("b", True)), ("PairableTimeout", Variant("u", 0)),
                            ("Discoverable", Variant("b", True)), ("DiscoverableTimeout", Variant("u", 0))):
            try:
                await props.call_set("org.bluez.Adapter1", prop, value)  # type: ignore[attr-defined]
            except Exception as e:  # noqa: BLE001 - some are unsupported in LE-only mode
                log.warning("adapter %s: %s", prop, e)

        root = await self._props("/org/bluez")
        agents = root.get_interface("org.bluez.AgentManager1")
        await agents.call_register_agent(AGENT, "NoInputNoOutput")  # type: ignore[attr-defined]
        await agents.call_request_default_agent(AGENT)  # type: ignore[attr-defined]

        await adapter.get_interface("org.bluez.GattManager1").call_register_application(APP, {})  # type: ignore[attr-defined]
        await adapter.get_interface("org.bluez.LEAdvertisingManager1").call_register_advertisement(ADV, {})  # type: ignore[attr-defined]
        log.info("advertising as %r", self.name)

    def not_ready(self) -> str | None:
        if not any(c.notifying for c in self.inputs.values()):
            return "Bluetooth HID not paired"
        return None

    async def send(self, report_id: int, data: bytes) -> None:
        self.inputs[report_id].notify(data)
        self.sent += 1
        await asyncio.sleep(0)

    async def status(self) -> dict:
        connected = []
        if self.bus:
            try:
                root = await self._props("/")
                objs = await root.get_interface("org.freedesktop.DBus.ObjectManager").call_get_managed_objects()  # type: ignore[attr-defined]
                for path, ifaces in objs.items():
                    dev = ifaces.get("org.bluez.Device1")
                    if dev and dev["Connected"].value:
                        connected.append({"path": path, "name": dev.get("Alias", Variant("s", "")).value,
                                          "paired": dev["Paired"].value, "bonded": dev.get("Bonded", Variant("b", False)).value})
            except Exception as e:  # noqa: BLE001
                log.warning("status: %s", e)
        return {"connected": connected, "subscribed": sorted(rid for rid, c in self.inputs.items() if c.notifying),
                "sent": self.sent}
