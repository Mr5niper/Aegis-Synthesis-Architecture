# src/proactive/curator.py
import asyncio
from ..core.event_bus import EventBus
from ..core.policy import PolicyManager
from ..core.model_manager import ModelManager
from ..memory.graph_crdt import LWWGraph
from ..memory.vector_store import LiteVectorStore

class Curator:
    def __init__(self, manager: ModelManager, bus: EventBus, policy: PolicyManager, graph: LWWGraph, kb: LiteVectorStore, interval_sec: int = 300):
        # Holds the ModelManager, not a fixed llm (see Sentinel for why): the
        # active model is fetched at call time so lazy loading / swapping is safe.
        self.manager, self.bus, self.policy, self.graph, self.kb, self.interval = manager, bus, policy, graph, kb, interval_sec

    async def run(self):
        await self.bus.publish("suggestions", {"text":"Curator online.", "source":"curator"})
        while True:
            await asyncio.sleep(self.interval)
            # One failed round (database or model error) must not end the task.
            try:
                await self._round()
            except Exception as e:  # noqa: BLE001 (CancelledError still stops it)
                print(f"[curator] round failed, will retry: {type(e).__name__}: {e}")

    async def _round(self):
        if not self.policy.proactive_enabled or not (facts := self.graph.facts_for_prompt(20)):
            return
        if not self.policy.throttle_ok():  # only spend the budget when there is work
            return
        prompt = (f"System: Analyze the user's facts and suggest one valuable next action, concise and actionable. "
                  f"Examples: 'Tag KB notes about project X for quick access?' or 'Ingest docs for library Y?'\n\nFacts:\n{facts}\n\nSuggestion:")
        llm = await self.manager.get_active()
        if suggestion := (await llm.generate_async(prompt, 96, 0.5)).strip():
            await self.bus.publish("suggestions", {"text":suggestion, "source":"curator"})