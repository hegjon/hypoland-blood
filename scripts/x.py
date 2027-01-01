"""An X11 client by hand, for windows that are exactly as a test wants them. It only knows the requests it needs."""
import select
import socket
import struct
import time

# predefined atoms
ATOM, CARDINAL, STRING, WINDOW, WM_HINTS, WM_NORMAL_HINTS, WM_SIZE_HINTS = 4, 6, 31, 33, 35, 40, 41
WM_CLASS, WM_NAME, WM_TRANSIENT_FOR = 67, 39, 68
STRUCTURE, PROPERTY, FOCUS, SUBSTRUCTURE, REDIRECT = 1 << 17, 1 << 22, 1 << 21, 1 << 19, 1 << 20
BUTTONS, MOTION, KEYS, EXPOSURE = 1 << 2 | 1 << 3, 1 << 6, 1 << 0 | 1 << 1, 1 << 15
EVENTS = {
    2: "key", 3: "key up", 4: "button", 5: "button up", 6: "motion", 9: "focus", 10: "focus gone", 12: "expose", 17: "destroyed",
    18: "unmapped", 19: "mapped", 21: "reparented", 22: "configured", 28: "property", 33: "message",
}


def pad(data):
    return data.ljust((len(data) + 3) // 4 * 4, b"\0")


class X:
    def __init__(self, display):
        """`display` is as in the environment, `:1`."""
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(20)
        self.sock.connect(f"/tmp/.X11-unix/X{display.lstrip(':')}")
        self.sock.sendall(struct.pack("<BxHHHHxx", ord("l"), 11, 0, 0, 0))
        status, _, _, _, size = struct.unpack("<BBHHH", self.read(8))
        setup = self.read(size * 4)
        assert status == 1, setup
        self.base, self.mask = struct.unpack_from("<II", setup, 4)
        vendor, = struct.unpack_from("<H", setup, 16)
        formats = setup[21]
        screen = 32 + (vendor + 3) // 4 * 4 + 8 * formats
        self.root, = struct.unpack_from("<I", setup, screen)
        self.size = struct.unpack_from("<HH", setup, screen + 20)
        self.next, self.sequence, self.atoms = 0, 0, {}
        self.events, self.errors, self.replies = [], [], {}

    def read(self, n):
        data = b""
        while len(data) < n:
            got = self.sock.recv(n - len(data))
            if not got:
                raise ConnectionError("the X server is gone")
            data += got
        return data

    def send(self, op, detail, body=b""):
        body = pad(body)
        self.sock.sendall(struct.pack("<BBH", op, detail, 1 + len(body) // 4) + body)
        self.sequence += 1
        return self.sequence & 0xFFFF

    def pump(self, wait=0.0):
        """Reads one message, if there is one."""
        if not select.select([self.sock], [], [], wait)[0]:
            return False
        m = self.read(32)
        kind, sequence = m[0] & 0x7F, struct.unpack_from("<H", m, 2)[0]
        if kind == 1:
            self.replies[sequence] = m + self.read(struct.unpack_from("<I", m, 4)[0] * 4)
        elif kind == 0:
            self.errors.append((sequence, m[1], m[10]))
            self.replies[sequence] = None
        else:
            self.events.append((EVENTS.get(kind, kind), m))
        return True

    def ask(self, op, detail=0, body=b""):
        sequence = self.send(op, detail, body)
        end = time.time() + 10
        while sequence not in self.replies:
            assert time.time() < end, f"no answer to request {op}"
            self.pump(0.1)
        return self.replies.pop(sequence)

    def sync(self):
        self.ask(43)

    def atom(self, name):
        if name not in self.atoms:
            text = name.encode()
            self.atoms[name], = struct.unpack_from("<I", self.ask(16, 0, struct.pack("<Hxx", len(text)) + text), 8)
        return self.atoms[name]

    def new_id(self):
        self.next += 1
        return self.base | self.next

    def change(self, window, name, kind, values, size=32):
        """Sets a property to a list of numbers, or to bytes with `size` 8."""
        name = self.atom(name) if isinstance(name, str) else name
        kind = self.atom(kind) if isinstance(kind, str) else kind
        data = values if size == 8 else struct.pack(f"<{len(values)}I", *[v & 0xFFFFFFFF for v in values])
        self.send(18, 0, struct.pack("<IIIBxxxI", window, name, kind, size, len(data) * 8 // size) + data)

    def remove(self, window, name):
        self.send(19, 0, struct.pack("<II", window, self.atom(name)))

    def get(self, window, name):
        """A property as a list of numbers or as bytes, None without one."""
        name = self.atom(name) if isinstance(name, str) else name
        m = self.ask(20, 0, struct.pack("<IIIII", window, name, 0, 0, 1024))
        if not m or not m[1]:
            return None
        count, = struct.unpack_from("<I", m, 16)
        return list(struct.unpack_from(f"<{count}I", m, 32)) if m[1] == 32 else m[32:32 + count]

    def names(self, atoms):
        """The names of atoms, in a fixed order."""
        known = {v: k for k, v in self.atoms.items()}
        out = []
        for a in atoms or []:
            if a not in known:
                m = self.ask(17, 0, struct.pack("<I", a))
                known[a] = m[32:32 + struct.unpack_from("<H", m, 8)[0]].decode()
            out.append(known[a])
        return sorted(out)

    def message(self, window, name, values, mask=SUBSTRUCTURE | REDIRECT):
        """A client message about a window, to the window manager."""
        event = struct.pack("<BBHII5I", 33, 32, 0, window, self.atom(name), *[v & 0xFFFFFFFF for v in (list(values) + [0] * 5)[:5]])
        self.send(25, 0, struct.pack("<II", self.root, mask) + event)

    def focus(self):
        """The window that has the focus: 0 for none, 1 for the one under the pointer."""
        return struct.unpack_from("<I", self.ask(43), 8)[0]

    def last(self, name):
        return next((m for n, m in reversed(self.events) if n == name), None)

    def count(self, name):
        while self.pump():
            pass
        return sum(n == name for n, _ in self.events)

    def close(self):
        self.sock.close()


class XWindow:
    """A window in one colour."""

    def __init__(self, x, title, color=0x777777, box=(0, 0, 300, 200), unmanaged=False, show=True, kind=None, parent=None, least=None,
                 most=None, base=None, takes_input=None, closes=True, bare=False, modal=False, cls=None):
        self.x, self.title = x, title
        self.id = x.new_id()
        # background, override redirect, events
        x.send(1, 0, struct.pack("<IIhhHHHHIIIII", self.id, x.root, *box, 0, 1, 0, 1 << 1 | 1 << 9 | 1 << 11, color, int(unmanaged),
                                 STRUCTURE | PROPERTY | FOCUS | BUTTONS | MOTION | KEYS | EXPOSURE))
        x.change(self.id, WM_NAME, STRING, title.encode(), 8)
        x.change(self.id, WM_CLASS, STRING, f"{cls or title}\0{(cls or title).capitalize()}\0".encode(), 8)
        if kind:
            x.change(self.id, "_NET_WM_WINDOW_TYPE", ATOM, [x.atom(f"_NET_WM_WINDOW_TYPE_{k}") for k in kind.split()])
        if parent is not None:
            x.change(self.id, WM_TRANSIENT_FOR, WINDOW, [parent if isinstance(parent, int) else parent.id])
        self.sizes(least, most, base)
        if takes_input is not None:
            x.change(self.id, WM_HINTS, WM_HINTS, [1, int(takes_input), 1, 0, 0, 0, 0, 0, 0])
        if closes:
            x.change(self.id, "WM_PROTOCOLS", ATOM, [x.atom("WM_DELETE_WINDOW"), x.atom("WM_TAKE_FOCUS")])
        if bare:
            x.change(self.id, "_MOTIF_WM_HINTS", "_MOTIF_WM_HINTS", [2, 0, 0, 0, 0])
        if modal:
            x.change(self.id, "_NET_WM_STATE", ATOM, [x.atom("_NET_WM_STATE_MODAL")])
        if show:
            self.show()

    def sizes(self, least=None, most=None, base=None):
        if least or most or base:
            flags = (16 if least else 0) | (32 if most else 0) | (256 if base else 0)
            pairs = [0] * 4 + [*(least or (0, 0)), *(most or (0, 0)), 0, 0, 0, 0, 0, 0, *(base or (0, 0)), 0]
            self.x.change(self.id, WM_NORMAL_HINTS, WM_SIZE_HINTS, [flags, *pairs])

    def show(self):
        self.x.send(8, 0, struct.pack("<I", self.id))
        self.x.sync()

    def hide(self):
        self.x.send(10, 0, struct.pack("<I", self.id))
        self.x.sync()

    def destroy(self):
        self.x.send(4, 0, struct.pack("<I", self.id))
        self.x.sync()

    def place(self, x=None, y=None, w=None, h=None):
        """Asks for another place or size."""
        mask, values = 0, []
        for n, v in enumerate((x, y, w, h)):
            if v is not None:
                mask |= 1 << n
                values.append(v & 0xFFFFFFFF)
        self.x.send(12, 0, struct.pack("<IHxx", self.id, mask) + struct.pack(f"<{len(values)}I", *values))
        self.x.sync()

    def box(self):
        """Where the X server has it."""
        return struct.unpack_from("<hhHH", self.x.ask(14, 0, struct.pack("<I", self.id)), 12)

    def state(self, action, *names):
        """Wants states changed: 0 to remove, 1 to add, 2 for the opposite."""
        self.x.message(self.id, "_NET_WM_STATE", [action, *[self.x.atom(f"_NET_WM_STATE_{n}") for n in names]])
        self.x.sync()

    def states(self):
        return [n.removeprefix("_NET_WM_STATE_").lower() for n in self.x.names(self.x.get(self.id, "_NET_WM_STATE"))]

    def rename(self, title):
        self.title = title
        self.x.change(self.id, "_NET_WM_NAME", "UTF8_STRING", title.encode(), 8)
        self.x.sync()

    def activate(self):
        self.x.message(self.id, "_NET_ACTIVE_WINDOW", [1, 0, 0])
        self.x.sync()

    def told(self):
        """Whether it was asked to close, and how often it was told that it can take the focus."""
        self.x.sync()
        said = [struct.unpack_from("<I", m, 12)[0] for n, m in self.x.events if n == "message" and struct.unpack_from("<I", m, 4)[0] == self.id]
        return self.x.atom("WM_DELETE_WINDOW") in said, said.count(self.x.atom("WM_TAKE_FOCUS"))
