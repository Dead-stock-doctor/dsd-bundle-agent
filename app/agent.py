"""Bundle & Recipe agent: the LLM drafts a meal kit; deterministic code validates and prices it."""
import asyncio
import json
import logging

from pydantic import BaseModel, Field

from dsd_common.metrics import record_llm
from dsd_contracts import AgentTask, Proposal

from .fallback import canned_items
from .settings import settings
from .tracing import trace_config

log = logging.getLogger(__name__)

LLM_TIMEOUT_S = 15
LLM_CONFIDENCE = 0.5
FALLBACK_CONFIDENCE = 0.3
BUNDLE_UNITS_GUESS = 10      # kits we expect to sell (placeholder for expected_recovery)
FALLBACK_KIT_FACTOR = 0.85   # canned kit priced at 85 % of the items' list prices


class BundleDraft(BaseModel):
    items: list[str] = Field(description="2-4 SKUs from STOCK with units > 0; must include the at-risk SKU")
    bundle_price: float = Field(description="price of the whole kit in rupees")
    name: str
    rationale: str
    lessons_used: list[str] = Field(description="lesson_id of each lesson that changed this kit; empty if none did")


SYSTEM = (
    "You are a grocery merchandiser. Build ONE meal kit of 2-4 items that includes the at-risk batch SKU. "
    "Besides the batch SKU, use only SKUs listed in STOCK, exactly as written. "
    "Price the kit below the sum of its items' prices. "
    "Lessons are advice from past days, not orders. In lessons_used, name only the lessons you followed."
)



USABLE_STATUSES = {"active", "pinned"}


def usable_lessons(task: AgentTask) -> list:
    """Only active and pinned lessons reach the model or get cited (D42); the orchestrator already drops the rest."""
    return [x for x in task.lessons if x.status in USABLE_STATUSES]

def build_prompt(task: AgentTask) -> str:
    stock = [s.model_dump() for s in task.stock if s.units > 0]
    lessons = [{"lesson_id": lesson.lesson_id, "situation": lesson.situation, "advice": lesson.advice} for lesson in usable_lessons(task)]
    return (f"AT-RISK BATCH: {task.batch.model_dump_json()}\nSTOCK: {json.dumps(stock)}\n"
            f"CONTEXT: {task.context.model_dump_json()}\nLESSONS: {json.dumps(lessons)}")


def valid_items(task: AgentTask, items: list[str]) -> bool:
    # The batch counts as in stock from task.batch: the orchestrator leaves it out of task.stock.
    in_stock = {s.sku for s in task.stock if s.units > 0} | ({task.batch.sku} if task.batch.units > 0 else set())
    return (2 <= len(items) <= 4 and len(set(items)) == len(items)
            and task.batch.sku in items and set(items) <= in_stock)


def list_total(task: AgentTask, items: list[str]) -> float:
    """Σ list prices of the items: the batch's list_price plus the other items' shelf prices."""
    prices = {s.sku: s.price for s in task.stock}
    return task.batch.list_price + sum(prices[i] for i in items if i != task.batch.sku)


def split_price(task: AgentTask, items: list[str], bundle_price: float) -> tuple[float, float] | None:
    """(price of the at-risk unit, bundle_price) after floor/max_cut rules, or None (-> 204)."""
    lp, total = task.batch.list_price, list_total(task, items)
    bundle_price = min(bundle_price, total)  # a kit never costs more than its parts
    price = bundle_price * lp / total
    if price < task.limits.floor_price:
        price = task.limits.floor_price
        bundle_price = price * total / lp
    if 1 - price / lp > task.limits.max_cut + 1e-9:
        return None
    return round(price, 2), round(bundle_price, 2)


def to_proposal(task: AgentTask, items: list[str], bundle_price: float, rationale: str, conf: float,
                lesson_ids: list[str]) -> Proposal | None:
    split = split_price(task, items, bundle_price)
    if split is None:
        return None
    price, bundle_price = split
    return Proposal(agent="bundle", batch_id=task.batch.batch_id, action="bundle", price=price,
                    discount=round(1 - price / task.batch.list_price, 4), bundle_price=bundle_price, items=items,
                    expected_recovery=round(price * min(task.batch.units, BUNDLE_UNITS_GUESS), 2),
                    confidence=conf, rationale=rationale, lesson_ids=lesson_ids)


_llm = None


def _structured_llm():
    global _llm
    if _llm is None:
        from langchain_openai import AzureChatOpenAI
        _llm = AzureChatOpenAI(
            azure_endpoint=settings.azure_openai_endpoint, api_key=settings.azure_openai_api_key,
            api_version=settings.azure_openai_api_version, azure_deployment=settings.azure_openai_chat_mini,
            temperature=settings.bundle_temperature, timeout=LLM_TIMEOUT_S, max_retries=0,
        ).with_structured_output(BundleDraft)
    return _llm


def warm_up() -> bool:
    """Build the model client at startup: importing langchain_openai alone takes seconds, which the first
    request would otherwise pay inside the orchestrator's agent timeout. Never fails startup."""
    if not (settings.azure_openai_endpoint and settings.azure_openai_api_key):
        return False
    try:
        _structured_llm()
        return True
    except Exception as e:
        log.warning(f"model client warm-up failed ({type(e).__name__}: {e}); will retry on first request")
        return False


async def draft_bundle(task: AgentTask) -> BundleDraft:
    if not (settings.azure_openai_endpoint and settings.azure_openai_api_key):
        raise RuntimeError("Azure OpenAI is not configured")
    msgs = [("system", SYSTEM), ("human", build_prompt(task))]
    return await asyncio.wait_for(_structured_llm().ainvoke(msgs, config=trace_config(task.run_id, "bundle_agent")),
                                  timeout=LLM_TIMEOUT_S)


def fallback(task: AgentTask) -> Proposal | None:
    items = canned_items(task)
    if not valid_items(task, items):
        return None
    return to_proposal(task, items, list_total(task, items) * FALLBACK_KIT_FACTOR,
                       "Fallback kit from category pairings (model unavailable).", FALLBACK_CONFIDENCE, [])


async def propose(task: AgentTask) -> Proposal | None:
    try:
        d = await draft_bundle(task)
    except Exception as e:  # network error, timeout, bad output, not configured
        log.warning(f"LLM failed ({type(e).__name__}: {e}); using fallback", extra={"run_id": task.run_id})
        record_llm("bundle_agent", "fallback" if settings.azure_openai_endpoint and settings.azure_openai_api_key
                   else "unconfigured")
        return fallback(task)
    record_llm("bundle_agent", "ok")
    if not valid_items(task, d.items):
        log.info(f"invalid draft items {d.items}", extra={"run_id": task.run_id})
        return None
    return to_proposal(task, d.items, d.bundle_price, f"{d.name}: {d.rationale}", LLM_CONFIDENCE,
                       [lesson.lesson_id for lesson in usable_lessons(task) if lesson.lesson_id in d.lessons_used])
