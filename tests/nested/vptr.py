#!/usr/bin/env python3
"""Minimal zwlr_virtual_pointer_v1 client for driving the nested test compositor.

usage: vptr.py WIDTH HEIGHT cmd...   (WIDTH/HEIGHT = the output layout's extent)
  move X Y        absolute position in layout pixels
  glide X Y N     move there in N steps from the last position
  down / up       left button
  rdown / rup     right button
  sleep MS
"""
from itertools import count
import os
import socket
import struct
import sys
import time

LEFT_BUTTON = 0x110
RIGHT_BUTTON = 0x111
DISPLAY = 1
identifiers = count(2)
connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
connection.connect(os.path.join(os.environ["XDG_RUNTIME_DIR"], os.environ.get("WAYLAND_DISPLAY", "wayland-0")))


def pad_string(text):
    raw = text.encode() + b"\0"
    return struct.pack("<I", len(raw)) + raw + b"\0" * (-len(raw) % 4)


def send(object_id, opcode, payload=b""):
    size = 8 + len(payload)
    connection.sendall(struct.pack("<II", object_id, (size << 16) | opcode) + payload)


def register(body):
    name, length = struct.unpack_from("<II", body)
    interface = body[8:8 + length - 1].decode()
    version_offset = 8 + length + (-length % 4)
    version, = struct.unpack_from("<I", body, version_offset)
    interfaces[interface] = (name, version)


def synchronize():
    callback = next(identifiers)
    send(DISPLAY, 0, struct.pack("<I", callback))
    connection.settimeout(2)
    pending = b""
    while chunk := connection.recv(65536):
        pending += chunk
        while len(pending) >= 8:
            object_id, word = struct.unpack_from("<II", pending)
            size, opcode = word >> 16, word & 0xFFFF
            if len(pending) < size:
                break
            if object_id == callback:
                return
            if object_id == registry and opcode == 0:
                register(pending[8:size])
            pending = pending[size:]


def bind(interface, version):
    name, available = interfaces[interface]
    object_id = next(identifiers)
    send(registry, 0, struct.pack("<I", name) + pad_string(interface)
         + struct.pack("<II", min(version, available), object_id))
    return object_id


interfaces = {}
registry = next(identifiers)
send(DISPLAY, 1, struct.pack("<I", registry))
synchronize()
seat = bind("wl_seat", 1)
manager = bind("zwlr_virtual_pointer_manager_v1", 1)
pointer = next(identifiers)
send(manager, 0, struct.pack("<II", seat, pointer))

width, height = int(sys.argv[1]), int(sys.argv[2])
start = time.monotonic()


def elapsed_ms():
    return int((time.monotonic() - start) * 1000) & 0xFFFFFFFF


def move(horizontal, vertical):
    send(pointer, 1, struct.pack("<IIIII", elapsed_ms(), int(horizontal), int(vertical), width, height))
    send(pointer, 4)
    return horizontal, vertical


def glide(position, horizontal, vertical, steps):
    left, top = position
    for step in range(1, steps + 1):
        position = move(left + (horizontal - left) * step / steps, top + (vertical - top) * step / steps)
        time.sleep(0.016)
    return position


def button(code, pressed):
    send(pointer, 2, struct.pack("<III", elapsed_ms(), code, int(pressed)))
    send(pointer, 4)


arguments = iter(sys.argv[3:])
position = (0, 0)
for command in arguments:
    if command == "move":
        position = move(float(next(arguments)), float(next(arguments)))
    elif command == "glide":
        position = glide(position, float(next(arguments)), float(next(arguments)), int(next(arguments)))
    elif command in ("down", "up"):
        button(LEFT_BUTTON, command == "down")
    elif command in ("rdown", "rup"):
        button(RIGHT_BUTTON, command == "rdown")
    elif command == "sleep":
        time.sleep(int(next(arguments)) / 1000)
    else:
        sys.exit("unknown command " + command)
    time.sleep(0.01)

synchronize()
