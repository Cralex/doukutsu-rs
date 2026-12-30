#!/usr/bin/env python3
"""Writes PADMAP.DBP, which tells DOSBox Pure (used by webRcade) which keys a gamepad presses.

Usage: padmap.py <output file>
"""
import sys

# DOSBox key numbers
KEYS = {"q": 11, "w": 12, "a": 21, "s": 22, "z": 30, "x": 31, "esc": 49, "left": 83, "up": 84, "down": 85, "right": 86}
# libretro button numbers. The names in the comments are those on an Xbox pad.
BUTTONS = {
    0: "z",  # A: jump
    1: "x",  # X: shoot
    2: "w",  # Back: map
    3: "esc",  # Start: pause menu
    4: "up",
    5: "down",
    6: "left",
    7: "right",
    8: "x",  # B: shoot, and back in menus
    9: "q",  # Y: inventory
    10: "a",  # LB: previous weapon
    11: "s",  # RB: next weapon
}
AXES = {16: ("left", "right"), 17: ("up", "down")}

data = [0, len(BUTTONS) + len(AXES)]  # version, count
for button, key in BUTTONS.items():
    data += [button, KEYS[key]]
for axis, keys in AXES.items():
    data += [axis, *(KEYS[k] for k in keys)]
open(sys.argv[1], "wb").write(bytes(data))
