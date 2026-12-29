# src/proactive/controller.py
"""Starts and stops the proactive agents (Sentinel, Curator) live.

Always used on the GUI server's event loop: at startup and shutdown (the app
lifespan) and from Assistant settings. Keeps at most one task per agent, so
toggling repeatedly never duplicates them."""
import asyncio


class ProactiveController:
    def __init__(self, agents: dict, policy, env_off: bool = False):
        self.agents = dict(agents)      # name -> object with async run()
        self.policy = policy
        self.env_off = bool(env_off)    # AEGIS_PROACTIVE=0
        self.tasks = {}

    def running(self) -> bool:
        return any(not t.done() for t in self.tasks.values())

    async def set(self, on: bool) -> str:
        """Returns "running", "off", or "blocked" (asked on, but env_off)."""
        want = bool(on) and not self.env_off
        self.policy.proactive_enabled = want
        if want:
            for name, agent in self.agents.items():
                t = self.tasks.get(name)
                if t is None or t.done():
                    self.tasks[name] = asyncio.create_task(agent.run())
            return "running"
        self.stop()
        return "blocked" if on else "off"

    def stop(self):
        """Cancel every agent task (shutdown, or turned off)."""
        for name in list(self.tasks):
            self.tasks.pop(name).cancel()

    async def aclose(self, timeout: float = 2.0):
        """Shutdown: cancel every agent task and wait (up to timeout seconds)
        for them to finish, so none is left pending when the loop closes."""
        tasks = list(self.tasks.values())
        self.stop()
        if not tasks:
            return
        try:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout)
        except asyncio.TimeoutError:
            print(f"[proactive] {sum(not t.done() for t in tasks)} agent task(s) still stopping after {timeout:g} s")
