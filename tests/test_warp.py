import asyncio

from opencode_admin.warp import WarpControl


def test_warp_controls_use_existing_registration(tmp_path):
    async def run():
        control = WarpControl(tmp_path / "registration-complete")
        commands = []

        async def command(*args, accept_terms=True):
            commands.append(args)
            return "Success"

        control.command = command
        assert (await control.execute("connect"))["ok"]
        assert (await control.execute("disconnect"))["ok"]
        assert (await control.execute("status"))["ok"]
        assert not (await control.execute("registration new"))["ok"]
        assert commands == [
            ("mode", "proxy"), ("proxy", "port", "40000"),
            ("connect",), ("disconnect",), ("registration", "show"), ("status",),
        ]

        async def fail(*args, accept_terms=True):
            raise RuntimeError("not registered")

        control.command = fail
        assert await control.execute("connect") == {"ok": False, "error": "not registered"}

    asyncio.run(run())


def test_initial_registration_is_idempotent(tmp_path):
    async def run():
        marker = tmp_path / "registration-complete"
        control = WarpControl(marker)
        registered = False
        created = 0

        async def command(*args, accept_terms=True):
            nonlocal registered, created
            if args == ("registration", "show"):
                if not registered:
                    raise RuntimeError("Error: Missing registration")
                return "Account type: Free"
            if args == ("registration", "new"):
                assert accept_terms
                registered = True
                created += 1
            return "Success"

        control.command = command
        assert (await control.execute("status"))["registered"] is False
        results = await asyncio.gather(control.execute("register"), control.execute("register"))
        assert all(result["registered"] for result in results)
        assert created == 1 and marker.exists()
        registered = False
        assert not (await control.execute("register"))["ok"]
        assert created == 1

    asyncio.run(run())
