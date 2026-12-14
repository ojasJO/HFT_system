"""Tiny message helpers shared by every component."""
import json
import sys
import time

import zmq


def _precise_clock():
    """Wall clock in ns that is comparable *across processes* (latency = receiver_now - sender_stamp).

    On Windows with Python < 3.13, time.time_ns() only ticks every ~0.5-16 ms, which would round
    every colocated latency to 0 or 1 ms. GetSystemTimePreciseAsFileTime is the same system clock
    with ~1 us resolution, so we use it there (FILETIME = 100 ns units since 1601-01-01)."""
    if sys.platform != "win32" or sys.version_info >= (3, 13):
        return time.time_ns
    import ctypes
    get = ctypes.windll.kernel32.GetSystemTimePreciseAsFileTime
    ft = ctypes.c_uint64()
    ref = ctypes.byref(ft)
    epoch_diff = 116444736000000000   # 1601 -> 1970 in 100 ns units

    def now():
        get(ref)
        return (ft.value - epoch_diff) * 100
    return now


now_ns = _precise_clock()


def dumps(d):
    return json.dumps(d, separators=(",", ":")).encode()


def pub(sock, topic, d):
    sock.send_multipart([topic.encode(), dumps(d)])


def recv_pub(sock, flags=0):
    topic, body = sock.recv_multipart(flags)
    return topic.decode(), json.loads(body)


def sub_socket(ctx, addr, topics=("",), conflate=False):
    s = ctx.socket(zmq.SUB)
    s.setsockopt(zmq.RCVHWM, 100000)
    if conflate:
        s.setsockopt(zmq.CONFLATE, 1)
    s.connect(addr)
    for t in topics:
        s.setsockopt_string(zmq.SUBSCRIBE, t)
    return s


def pctl(values, q):
    """Percentile of a non-empty sequence without numpy (fast enough for <=5k items)."""
    if not values:
        return None
    v = sorted(values)
    i = min(len(v) - 1, max(0, int(round(q * (len(v) - 1)))))
    return v[i]
