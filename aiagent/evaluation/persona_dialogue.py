from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver

from aiagent.evaluation.contracts import Observation

if TYPE_CHECKING:
    from aiagent.evaluation.adapters import PersonaInput


def dialogue_observation(params: PersonaInput) -> Observation:
    from aiagent.cognition.planner_reply import ReplyPlanner
    from aiagent.cognition.state_analyzer import StateAnalyzer
    from aiagent.graphs.llm_graph import LLMRunner
    from aiagent.graphs.planner_graph import PlannerRunner
    from aiagent.graphs.state_graph import StateRunner
    from aiagent.persona.persona_models import PersonaConfig
    from aiagent.persona.persona_runtime import PersonaRuntime
    from aiagent.services.llm_service import LLMService
    from aiagent.services.planner_llm_service import PlannerLLMService
    from aiagent.services.state_llm_service import StateLLMService
    from config.settings import Settings

    settings = Settings()
    for stage in ("llm", "state", "planner"):
        if (getattr(settings, f"enable_mock_{stage}")
                or str(getattr(settings, f"{stage}_provider")).lower() == "mock"):
            raise ValueError("dialogue_graph requires non-mock llm, state and planner")
    persona = PersonaRuntime(PersonaConfig.model_validate(params.persona))
    service = LLMService(settings)
    transcript, stages, raw_answers = [], [], []
    thread_id = f"eval-persona-{uuid4().hex}"
    try:
        llm = LLMRunner(service, checkpointer=InMemorySaver())
        state_runner = StateRunner(StateAnalyzer(StateLLMService(settings)))
        planner_runner = PlannerRunner(ReplyPlanner(PlannerLLMService(settings)))
        for text in params.turns:
            history = llm.recent_dialogue_lines(thread_id)
            state = state_runner.run(
                user_text=text, user_name="评测访客", persona_runtime=persona,
                history=history,
            )
            plan = planner_runner.run(
                user_text=text, user_name="评测访客", state_result=state, persona_runtime=persona,
                history=history,
            )
            generation_plan = (
                plan.model_copy(update={"reply_instruction": ""})
                if params.planner_instruction_mode == "omit" else plan
            )
            result = llm.run(
                thread_id=thread_id, user_text=text, user_name="评测访客", state_result=state,
                planner_result=generation_plan, persona_runtime=persona,
            )
            snapshot = llm.graph.get_state({"configurable": {"thread_id": thread_id}})
            values = snapshot.values
            summary = values.get("context", {}).get("running_summary")
            transcript.append({"user": text, "answer": result.reply_text})
            raw_answers.append(values.get("raw_reply_text", ""))
            stages.append({
                "state_intent": state.intent,
                "state_fallback": state.reasoning == "fallback_state",
                "planner_fallback": plan.reasoning == "fallback_plan",
                "planner_instruction_source": (
                    "omitted_for_evaluation" if params.planner_instruction_mode == "omit"
                    else plan.metadata.get("planner_reply_instruction_source", "default_plan")
                ),
                "planner_should_retrieve": plan.should_retrieve,
                "planner_should_store_memory": plan.should_store_memory,
                "summary_present": summary is not None,
                "summarized_message_count": len(summary.summarized_message_ids) if summary else 0,
            })
        return Observation(
            scope="provider_state_planner_llm_inmemory", answer=transcript[-1]["answer"],
            data={
                "history": transcript, "raw_answers": raw_answers, "stages": stages,
                "persona_id": persona.persona_id,
                "providers": {stage: {
                    "provider": str(getattr(settings, f"{stage}_provider")),
                    "model": getattr(settings, f"{stage}_model"),
                } for stage in ("llm", "state", "planner")},
                "llm_temperature": settings.llm_temperature,
                "planner_instruction_mode": params.planner_instruction_mode,
                "checkpoint": "isolated_inmemory", "rag_executed": False,
                "long_term_memory_executed": False, "http_executed": False,
            },
        )
    finally:
        service.close()
