#!/usr/bin/env python3
"""Enable, read or disable the GP-50 hidden USB reamp setting.

Standalone Python 3 script using built-in macOS CoreMIDI. No pip packages.
Only runtime controls are sent; no firmware updates or preset writes.
"""
import argparse
import ctypes as C
import json
import platform
import queue
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def crc8(data):
    value = 0
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = ((value << 1) ^ 7) & 255 if value & 128 else (value << 1) & 255
    return value


def packet(payload):
    raw = bytearray([0, 1, 0, len(payload)]) + payload
    raw[0] = crc8(raw)
    wire = bytes([0xf0]) + bytes(n for b in raw for n in (b >> 4, b & 15)) + bytes([0xf7])
    return {"sysex_hex": wire.hex(" ")}

PAYLOADS = {
    "read": bytes.fromhex("12 10"),
    "enable": bytes.fromhex("11 11 06 04 01 00 01"),
    "disable": bytes.fromhex("11 11 06 04 01 00 00"),
}


def selftest():
    # Exact packets used in the successful hardware session.
    fixtures = {
        "read": "f0 0b 09 00 01 00 00 00 02 01 02 01 00 f7",
        "enable": "f0 0d 05 00 01 00 00 00 07 01 01 01 01 00 06 00 04 00 01 00 00 00 01 f7",
        "disable": "f0 0d 02 00 01 00 00 00 07 01 01 01 01 00 06 00 04 00 01 00 00 00 00 f7",
    }
    for action, expected in fixtures.items():
        if packet(PAYLOADS[action])["sysex_hex"] != expected:
            raise RuntimeError(f"Fixture mismatch: {action}")
    # Apple MIDIServices.h uses pack(4): first packet offset 4, data offset 10.
    class MidiPacket(C.Structure):
        _layout_ = "ms"  # Explicit packed layout; offsets checked below.
        _pack_ = 4
        _fields_ = [("timestamp", C.c_uint64), ("length", C.c_uint16),
                    ("data", C.c_ubyte * 256)]
    class PacketList(C.Structure):
        _layout_ = "ms"
        _pack_ = 4
        _fields_ = [("count", C.c_uint32), ("packet", MidiPacket)]
    if PacketList.packet.offset != 4 or MidiPacket.data.offset != 10:
        raise RuntimeError("Unexpected packet layout")


def decode_settings(chunks):
    """Validate/reassemble a complete settings reply, without any device API."""
    stream = bytes(b for chunk in chunks for b in chunk if b < 0xf8)
    frames = []
    pos = 0
    while pos < len(stream):
        if stream[pos] != 0xf0:
            raise RuntimeError("Unexpected non-SysEx data in settings reply")
        end = stream.find(b"\xf7", pos + 1)
        if end < 0:
            raise RuntimeError("Incomplete SysEx reply")
        nib = stream[pos + 1:end]
        if len(nib) % 2 or any(n > 15 for n in nib):
            raise RuntimeError("Invalid nibble framing")
        raw = bytes((nib[i] << 4) | nib[i+1] for i in range(0, len(nib), 2))
        if len(raw) < 4 or raw[0] != crc8(raw[1:]) or raw[3] != len(raw) - 4:
            raise RuntimeError("Reply CRC/length mismatch")
        frames.append(raw)
        pos = end + 1
    if not frames:
        raise RuntimeError("No settings reply")
    frames.sort(key=lambda f: f[2])
    if any(f[1] != len(frames) or f[2] != i for i, f in enumerate(frames)):
        raise RuntimeError("Incomplete or duplicate reply frames")
    body = b"".join(f[4:] for f in frames)
    if body[:2] != b"\x12\x10":
        raise RuntimeError("Reply is not global settings")
    settings = {}
    pos = 2
    while pos < len(body):
        if pos + 4 > len(body):
            raise RuntimeError("Truncated setting header")
        key = int.from_bytes(body[pos:pos+2], "little")
        length = int.from_bytes(body[pos+2:pos+4], "little")
        pos += 4
        if not length or pos + length > len(body) or f"{key:04x}" in settings:
            raise RuntimeError("Invalid setting length or duplicate key")
        settings[f"{key:04x}"] = body[pos:pos+length].hex(" ")
        pos += length
    return {"validated_frames": len(frames), "settings_hex": settings,
            "reamp_0406": settings.get("0406"),
            "rec_mode_l_0404": settings.get("0404"),
            "rec_mode_r_0405": settings.get("0405")}


class Midi:
    def __init__(self):
        if sys.platform != "darwin":
            raise RuntimeError("CoreMIDI requires macOS")
        self.cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self.m = C.CDLL("/System/Library/Frameworks/CoreMIDI.framework/CoreMIDI")
        self.client = C.c_uint32()
        self.inport = C.c_uint32()
        self.outport = C.c_uint32()
        self.received = queue.SimpleQueue()
        self.source = None
        self.callback = C.CFUNCTYPE(None, C.c_void_p, C.c_void_p, C.c_void_p)(self.receive)
        self.bind(self.cf, "CFStringCreateWithCString", C.c_void_p, C.c_void_p, C.c_char_p, C.c_uint32)
        self.bind(self.cf, "CFStringGetCString", C.c_bool, C.c_void_p, C.c_void_p, C.c_long, C.c_uint32)
        self.bind(self.cf, "CFRelease", None, C.c_void_p)
        self.bind(self.m, "MIDIClientCreate", C.c_int32, C.c_void_p, C.c_void_p, C.c_void_p, C.POINTER(C.c_uint32))
        for fn in ["MIDIClientDispose", "MIDIPortDispose"]:
            self.bind(self.m, fn, C.c_int32, C.c_uint32)
        for kind in ["Sources", "Destinations"]:
            self.bind(self.m, "MIDIGetNumberOf" + kind, C.c_size_t)
        for kind in ["Source", "Destination"]:
            self.bind(self.m, "MIDIGet" + kind, C.c_uint32, C.c_size_t)
        self.bind(self.m, "MIDIObjectGetStringProperty", C.c_int32, C.c_uint32, C.c_void_p, C.POINTER(C.c_void_p))
        self.bind(self.m, "MIDIOutputPortCreate", C.c_int32, C.c_uint32, C.c_void_p, C.POINTER(C.c_uint32))
        self.bind(self.m, "MIDIInputPortCreate", C.c_int32, C.c_uint32, C.c_void_p, C.c_void_p, C.c_void_p, C.POINTER(C.c_uint32))
        self.bind(self.m, "MIDIPortConnectSource", C.c_int32, C.c_uint32, C.c_uint32, C.c_void_p)
        self.bind(self.m, "MIDIPortDisconnectSource", C.c_int32, C.c_uint32, C.c_uint32)
        self.bind(self.m, "MIDIPacketListInit", C.c_void_p, C.c_void_p)
        self.bind(self.m, "MIDIPacketListAdd", C.c_void_p, C.c_void_p, C.c_size_t, C.c_void_p, C.c_uint64, C.c_size_t, C.c_void_p)
        self.bind(self.m, "MIDISend", C.c_int32, C.c_uint32, C.c_uint32, C.c_void_p)
        name = self.string("GP50 USB reamp")
        try:
            self.check(self.m.MIDIClientCreate(name, None, None, C.byref(self.client)), "MIDIClientCreate")
        finally:
            self.cf.CFRelease(name)

    @staticmethod
    def bind(lib, name, result, *args):
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = result, list(args)

    @staticmethod
    def check(status, operation):
        if status:
            raise RuntimeError(f"{operation}: OSStatus {status}. Run from the macOS Terminal app.")

    def string(self, value):
        return self.cf.CFStringCreateWithCString(None, value.encode(), 0x08000100)

    def name(self, endpoint):
        key = C.c_void_p.in_dll(self.m, "kMIDIPropertyDisplayName")
        value = C.c_void_p()
        self.check(self.m.MIDIObjectGetStringProperty(endpoint, key, C.byref(value)), "endpoint name")
        try:
            buf = C.create_string_buffer(4096)
            if not self.cf.CFStringGetCString(value, buf, len(buf), 0x08000100):
                raise RuntimeError("Endpoint name too long")
            return buf.value.decode()
        finally:
            self.cf.CFRelease(value)

    def endpoints(self, kind):
        plural = "Sources" if kind == "Source" else "Destinations"
        return [(e, self.name(e)) for i in range(getattr(self.m, "MIDIGetNumberOf" + plural)())
                for e in [getattr(self.m, "MIDIGet" + kind)(i)]]

    def connect(self, source):
        label = self.string("GP50 reamp port")
        try:
            self.check(self.m.MIDIOutputPortCreate(self.client, label, C.byref(self.outport)), "output port")
            self.check(self.m.MIDIInputPortCreate(self.client, label, self.callback, None, C.byref(self.inport)), "input port")
            self.check(self.m.MIDIPortConnectSource(self.inport, source, None), "connect input")
            self.source = source
        finally:
            self.cf.CFRelease(label)

    def receive(self, packet_list, _ref, _connection):
        count = C.c_uint32.from_address(packet_list).value
        pos = packet_list + 4
        for _ in range(count):
            length = C.c_uint16.from_address(pos + 8).value
            self.received.put(C.string_at(pos + 10, length))
            pos += 10 + length
            if platform.machine().lower() in ("arm64", "aarch64"):
                pos = (pos + 3) & ~3

    def send(self, destination, wire):
        buf = C.create_string_buffer(1024)
        current = self.m.MIDIPacketListInit(buf)
        data = C.create_string_buffer(wire)
        if not self.m.MIDIPacketListAdd(buf, len(buf), current, 0, len(wire), data):
            raise RuntimeError("Cannot construct MIDI packet")
        self.check(self.m.MIDISend(self.outport, destination, buf), "MIDISend")

    def collect(self, seconds=3):
        chunks = []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                chunks.append(self.received.get(timeout=min(0.1, max(0.001, end-time.monotonic()))))
            except queue.Empty:
                pass
        return chunks

    def close(self):
        if self.source is not None:
            self.m.MIDIPortDisconnectSource(self.inport, self.source)
        for port in [self.inport, self.outport]:
            if port.value:
                self.m.MIDIPortDispose(port)
        if self.client.value:
            self.m.MIDIClientDispose(self.client)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["selftest", "decode", "list", "read", "enable", "disable"])
    parser.add_argument("log", nargs="?", help="Saved JSON log for offline decode")
    args = parser.parse_args()
    selftest()
    if args.action == "selftest":
        print("PASS: all three packets match offline fixtures; no CoreMIDI opened.")
        return
    if args.action == "decode":
        if not args.log:
            parser.error("decode requires a JSON log path")
        saved = json.loads(Path(args.log).read_text())
        print(json.dumps(decode_settings([bytes.fromhex(x) for x in saved["received_midi_chunks_hex"]]), indent=2))
        return
    midi = Midi()
    try:
        sources, destinations = midi.endpoints("Source"), midi.endpoints("Destination")
        print(json.dumps({"sources": sources, "destinations": destinations}, indent=2))
        if args.action == "list":
            return
        def choose(items):
            matches = [(e, n) for e, n in items if re.search(r"GP[- ]?50(?!\d)", n, re.I)]
            if len(matches) != 1:
                raise RuntimeError("Need exactly one GP-50 source and destination; no message sent")
            return matches[0]
        source, source_name = choose(sources)
        destination, dest_name = choose(destinations)
        wire = bytes.fromhex(packet(PAYLOADS[args.action])["sysex_hex"])
        # Reserve an audit log before transmitting; keep partial logs on failure.
        folder = ROOT / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        log = folder / f"{stamp}-{args.action}.json"
        record = {"action": args.action, "source": source_name, "destination": dest_name,
                  "sysex_hex": wire.hex(" "), "status": "not sent"}
        log.write_text(json.dumps(record, indent=2) + "\n")
        midi.connect(source)
        midi.send(destination, wire)
        record["status"] = "CoreMIDI accepted send; device application NOT verified"
        log.write_text(json.dumps(record, indent=2) + "\n")
        chunks = midi.collect()
        record["received_midi_chunks_hex"] = [x.hex(" ") for x in chunks]
        if args.action == "read":
            try:
                record["decoded_settings"] = decode_settings(chunks)
                print(json.dumps(record["decoded_settings"], indent=2))
            except RuntimeError as exc:
                record["decode_error"] = str(exc)
        log.write_text(json.dumps(record, indent=2) + "\n")
        print(record["status"])
        print(f"Received {len(chunks)} MIDI chunks. Log: {log}")
        if not chunks:
            print("No reply observed. This does not confirm the command took effect.")
        if "decode_error" in record:
            raise RuntimeError("Settings read could not be validated: " + record["decode_error"])
        if args.action == "enable":
            print("After the low-level test, restore with: python3 reamp.py disable")
    finally:
        midi.close()


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
