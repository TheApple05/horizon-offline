"""Launch and check zero-capability Windows AppContainer processes for the isolation test."""

import contextlib
import ctypes as c
import msvcrt
import os
import subprocess as sp
import uuid
from ctypes import wintypes as w
from pathlib import Path

SYS = Path(os.environ["SystemRoot"]) / "System32"
P, S, U, D, B = c.c_void_p, c.c_wchar_p, c.c_size_t, w.DWORD, w.BOOL
ptr, size = c.byref, c.sizeof


def func(dll, proc, result, *args):
    f = getattr(c.WinDLL(dll, use_last_error=True), proc)
    f.argtypes, f.restype = args, result
    return f


create_profile = func(
    "userenv", "CreateAppContainerProfile", c.c_long, S, S, S, P, D, P
)
remove_profile = func("userenv", "DeleteAppContainerProfile", c.c_long, S)
free_sid = func("advapi32", "FreeSid", P, P)
sid_string = func("advapi32", "ConvertSidToStringSidW", B, P, P)
free = func("kernel32", "LocalFree", P, P)
init = func("kernel32", "InitializeProcThreadAttributeList", B, P, D, D, P)
update = func("kernel32", "UpdateProcThreadAttribute", B, P, D, U, P, U, P, P)
delete = func("kernel32", "DeleteProcThreadAttributeList", None, P)
spawn = func("kernel32", "CreateProcessW", B, S, S, P, P, B, D, P, S, P, P)
close = func("kernel32", "CloseHandle", B, P)
wait = func("kernel32", "WaitForSingleObject", D, P, D)
exitcode = func("kernel32", "GetExitCodeProcess", B, P, P)
terminate = func("kernel32", "TerminateProcess", B, P, D)
open_token = func("advapi32", "OpenProcessToken", B, P, D, P)
token_info = func("advapi32", "GetTokenInformation", B, P, D, P, D, P)
equal_sid = func("advapi32", "EqualSid", B, P, P)
resume = func("kernel32", "ResumeThread", D, P)


class Start(c.Structure):
    _fields_ = [
        ("cb", D),
        ("reserved", P),
        ("desktop", S),
        ("title", S),
        ("layout", D * 7),
        ("flags", D),
        ("show", w.WORD),
        ("extra", w.WORD),
        ("extra_data", P),
        ("stdin", P),
        ("stdout", P),
        ("stderr", P),
        ("attributes", P),
    ]


class Security(c.Structure):
    _fields_ = [("sid", P), ("sids", P), ("count", D), ("reserved", D)]


class Proc(c.Structure):
    _fields_ = [("process", P), ("thread", P), ("pid", D), ("tid", D)]


def check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


def verify(handle, sid):
    tok = P()
    check(open_token(handle, 8, ptr(tok)))
    try:
        # TokenIsAppContainer, TokenCapabilities (group count), then TokenAppContainerSid.
        for key, expected in ((29, 1), (30, 0)):
            buf = (D * 1024)()
            used = D()
            check(token_info(tok, key, buf, size(buf), ptr(used)))
            if buf[0] != expected:
                raise RuntimeError(f"Unexpected sandbox token field {key} = {buf[0]}")
        check(token_info(tok, 31, buf, size(buf), ptr(used)))
        check(equal_sid(c.cast(buf, c.POINTER(P))[0], sid))
    finally:
        close(tok)


class Offline:
    def __init__(self, parent):
        self.name = "HorizonProof." + uuid.uuid4().hex
        self.folder = parent.resolve() / self.name
        self.sid = P()
        self.children = {}

    def __enter__(self):
        self.folder.mkdir()
        hr = create_profile(self.name, self.name, self.name, None, 0, ptr(self.sid))
        if hr:
            raise RuntimeError(f"CreateAppContainerProfile: {hr & 0xFFFFFFFF:08x}")
        try:
            text = S()
            check(sid_string(self.sid, ptr(text)))
            self.grant = "*" + text.value
            free(text)
            self.acl("/grant:r", self.grant + ":(OI)(CI)M")
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def acl(self, *args):
        sp.run(
            [SYS / "icacls.exe", self.folder, *args],
            check=True,
            stdout=sp.DEVNULL,
            creationflags=sp.CREATE_NO_WINDOW,
        )

    def __exit__(self, *args):
        try:
            try:
                for pid in list(self.children):
                    self.abort(pid)
            finally:
                if hasattr(self, "grant"):
                    self.acl("/remove:g", self.grant)
        finally:
            free_sid(self.sid)
            hr = remove_profile(self.name)
            if hr:
                raise RuntimeError(
                    f"DeleteAppContainerProfile: {self.name} {hr & 0xFFFFFFFF:08x}"
                )

    def run(self, argv, env, timeout=60, check=True, cwd=None):
        """Run a command with private stream files, removed with the scratch folder."""
        with contextlib.ExitStack() as stack:
            files = []
            for ext in ("in", "out", "err"):
                path = self.folder / (uuid.uuid4().hex + "." + ext)
                f = stack.enter_context(path.open("x+b"))
                files.append(f)
            pid = self.start(argv, env, files, cwd)
            try:
                code = self.finish(pid, timeout)
            except TimeoutError:
                self.abort(pid)
                raise
            for f in files:
                f.seek(0)
            result = sp.CompletedProcess(
                argv,
                code,
                files[1].read().decode("utf8", "replace"),
                files[2].read().decode("utf8", "replace"),
            )
        if check:
            result.check_returncode()
        return result

    def start(self, argv, env, files, cwd=None):
        handles = [msvcrt.get_osfhandle(f.fileno()) for f in files]
        try:
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            return self._spawn(argv, env, handles, cwd or self.folder)
        finally:
            for handle in handles:
                os.set_handle_inheritable(handle, False)

    def _spawn(self, argv, env, handles, cwd):
        exe = Path(argv[0]).resolve(strict=True)
        if not (exe.is_relative_to(self.folder) or exe.is_relative_to(SYS)):
            raise ValueError("The executable must be in the sandbox or System32.")
        cmd = c.create_unicode_buffer(sp.list2cmdline(list(map(str, argv))))
        data = c.create_unicode_buffer(
            "".join(
                f"{k}={v}\0"
                for k, v in sorted(env.items(), key=lambda item: item[0].upper())
            )
            + "\0"
        )
        n = U()
        count = 2
        init(None, count, 0, ptr(n))
        attrs = c.create_string_buffer(n.value)
        check(init(attrs, count, 0, ptr(n)))
        try:
            info, out = Start(), Proc()
            info.cb = size(info)
            info.attributes = c.addressof(attrs)
            caps = Security(self.sid, None, 0, 0)
            # Inherit only our three streams, with no network capabilities.
            check(update(attrs, 0, 0x00020009, ptr(caps), size(caps), None, None))
            inheritable = (P * 3)(*handles)
            check(
                update(
                    attrs,
                    0,
                    0x00020002,
                    ptr(inheritable),
                    size(inheritable),
                    None,
                    None,
                )
            )
            info.flags = 0x100
            info.stdin, info.stdout, info.stderr = handles
            # Extended startup info, Unicode environment and suspended until token verification.
            flags = (
                sp.CREATE_NO_WINDOW
                | sp.BELOW_NORMAL_PRIORITY_CLASS
                | 0x80000
                | 0x400
                | 4
            )
            check(
                spawn(
                    str(exe),
                    cmd,
                    None,
                    None,
                    True,
                    flags,
                    data,
                    str(cwd),
                    ptr(info),
                    ptr(out),
                )
            )
            self.children[out.pid] = out.process
            try:
                verify(out.process, self.sid)
                check(resume(out.thread) != 0xFFFFFFFF)
            except BaseException:
                self.abort(out.pid)
                raise
            finally:
                close(out.thread)
            return out.pid
        finally:
            delete(attrs)

    def exited(self, pid):
        return wait(self.children[pid], 0) == 0

    def abort(self, pid):
        h = self.children[pid]
        if wait(h, 0) == 258:
            check(terminate(h, 1))
        self.finish(pid, 5)

    def finish(self, pid, seconds):
        h = self.children[pid]
        status = wait(h, int(seconds * 1000))
        if status == 258:
            raise TimeoutError(pid)
        check(status == 0)
        value = D()
        check(exitcode(h, ptr(value)))
        close(self.children.pop(pid))
        return value.value
