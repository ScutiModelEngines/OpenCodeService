"""Private Unix-socket control channel for the official WARP sidecar."""
import asyncio
import json
import os
from pathlib import Path

SOCKET = Path("/run/opencode-warp/control.sock")
PROXY = "http://warp:40001"
REGISTRATION = Path("/var/lib/cloudflare-warp/opencode-registration-complete")
ACTIONS = {
    "status": (("status",),),
    "connect": (("mode", "proxy"), ("proxy", "port", "40000"), ("connect",)),
    "disconnect": (("disconnect",),),
}


async def request(socket: Path, action: str) -> dict:
    """Use the socket shared only between the two containers."""
    async with asyncio.timeout(65):
        reader, writer = await asyncio.open_unix_connection(str(socket))
        try:
            writer.write(action.encode() + b"\n")
            await writer.drain()
            return json.loads(await reader.readline())
        finally:
            writer.close()
            await writer.wait_closed()


class WarpControl:
    def __init__(self, registration: Path = REGISTRATION):
        self.lock = asyncio.Lock()
        self.registration = registration

    async def command(self, *args: str, accept_terms: bool = True) -> str:
        child = await asyncio.create_subprocess_exec(
            "warp-cli", *(["--accept-tos"] if accept_terms else []), *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        try:
            timeout = 30 if args == ("registration", "new") else 10
            output, _ = await asyncio.wait_for(child.communicate(), timeout)
        except TimeoutError:
            child.kill()
            await child.wait()
            raise RuntimeError("WARP command timed out") from None
        detail = output.decode(errors="replace").strip()[:2000]
        if child.returncode:
            raise RuntimeError(detail or "WARP command failed")
        return detail

    async def execute(self, action: str) -> dict:
        if action not in (*ACTIONS, "register"):
            return {"ok": False, "error": "Unknown WARP action"}
        async with self.lock:
            try:
                if action in ("status", "register"):
                    registered = await self.is_registered(action == "register" or self.registration.exists())
                    if registered:
                        self.registration.touch(exist_ok=True)
                    elif self.registration.exists():
                        raise RuntimeError("Existing WARP registration is unavailable")
                    elif action == "status":
                        return {"ok": True, "registered": False, "status": "Registration required"}
                    else:
                        await self.command("registration", "new")
                        self.registration.touch(exist_ok=True)
                        if not await self.is_registered(True):
                            raise RuntimeError("WARP registration could not be verified")
                    if action == "register":
                        return {"ok": True, "registered": True, "status": "Registered"}
                for args in ACTIONS[action]:
                    detail = await self.command(*args)
                return {"ok": True, "status": detail, **({"registered": True} if action == "status" else {})}
            except (OSError, RuntimeError) as error:
                return {"ok": False, "error": str(error)}

    async def is_registered(self, accept_terms: bool) -> bool:
        try:
            detail = await self.command("registration", "show", accept_terms=accept_terms)
        except RuntimeError as error:
            detail = str(error)
            if not any(word in detail.lower() for word in ("missing registration", "registration missing", "terms of service")):
                raise RuntimeError("Unable to verify WARP registration") from error
        normalized = detail.lower()
        if "missing registration" in normalized or "registration missing" in normalized:
            return False
        if not accept_terms and "terms of service" in normalized:
            return False
        if not detail.strip() or "terms of service" in normalized:
            raise RuntimeError("Unable to verify WARP registration")
        return True

    async def handle(self, reader, writer):
        try:
            raw = await asyncio.wait_for(reader.readline(), 5)
            result = await self.execute(raw.decode().strip())
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        except (OSError, ValueError, TimeoutError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()


async def main():
    SOCKET.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    SOCKET.parent.chmod(0o700)
    SOCKET.unlink(missing_ok=True)
    Path("/run/dbus").mkdir(exist_ok=True)
    bus = await asyncio.create_subprocess_exec("dbus-daemon", "--system", "--nofork", "--nopidfile")
    children = [bus]
    try:
        async with asyncio.timeout(5):
            while not Path("/run/dbus/system_bus_socket").exists():
                await asyncio.sleep(0.1)
        children.append(await asyncio.create_subprocess_exec("warp-svc"))
        children.append(await asyncio.create_subprocess_exec(
            "socat", "TCP-LISTEN:40001,reuseaddr,fork", "TCP:127.0.0.1:40000"))
        control = WarpControl()
        server = await asyncio.start_unix_server(control.handle, path=SOCKET)
        os.chmod(SOCKET, 0o600)
        async with server:
            await asyncio.wait([asyncio.create_task(child.wait()) for child in children], return_when=asyncio.FIRST_COMPLETED)
        raise RuntimeError("WARP sidecar process exited")
    finally:
        for child in children:
            if child.returncode is None:
                child.terminate()
        await asyncio.gather(*(child.wait() for child in children))


if __name__ == "__main__":
    asyncio.run(main())
