import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from pydantic import ValidationError

from aiagent.cognition.planner_normalizer import USER_RECALL_REPLY_INSTRUCTION
from aiagent.evaluation.adapters import PersonaInput, persona_observation
from aiagent.evaluation.contracts import Case, digest
from aiagent.evaluation.semantic import Judge
from aiagent.graphs.graph_model import USER_RECALL_INTENT, PlannerInferenceOutput, StateInferenceOutput
from aiagent.persona.persona_loader import PersonaLoader
from aiagent.services.generation_errors import GenerationUnavailableError
from aiagent.services.llm_service import LLMService
from aiagent.services.planner_llm_service import PlannerLLMService
from aiagent.services.state_llm_service import StateLLMService
from config.settings import Settings


def params(**updates):
    persona = _load_persona_or_skip("config/personas/yzl.yaml")
    return PersonaInput(persona=persona.model_dump(), turns=["你哥后来呢？", "接着讲"], **updates)


def isolate_providers(monkeypatch):
    import config.settings

    settings = Settings(_env_file=None, enable_mock_llm=False, llm_provider="openai",
                        enable_mock_state=False, state_provider="openai",
                        enable_mock_planner=False, planner_provider="openai")
    monkeypatch.setattr(config.settings, "Settings", lambda: settings)
    captured = {"state": [], "planner": [], "llm": [], "close": [], "summary": []}

    def state(self, system_prompt, user_text):
        captured["state"].append(system_prompt)
        return StateInferenceOutput(emotion="neutral", intent="continuation", topic="general",
                                    motion_hint="idle", context_summary="续聊", reasoning="fallback_state")

    def plan(self, system_prompt, user_text):
        captured["planner"].append(system_prompt)
        return PlannerInferenceOutput(strategy="continuation", should_retrieve=True,
                                      should_store_memory=True, reasoning="fallback_plan")

    def generate(self, messages, **kwargs):
        captured["llm"].append(list(messages))
        return f"续聊第{len(captured['llm'])}轮"

    def summarize(messages, **kwargs):
        captured["summary"].append(messages)
        return AIMessage(content="助手故事：哥哥没接吉他；用户想继续听。")

    monkeypatch.setattr(StateLLMService, "infer_state", state)
    monkeypatch.setattr(PlannerLLMService, "infer_plan", plan)
    monkeypatch.setattr(LLMService, "invoke_messages", generate)
    monkeypatch.setattr(LLMService, "get_chat_model", lambda _: RunnableLambda(summarize))
    monkeypatch.setattr(LLMService, "close", lambda _: captured["close"].append(True))
    return settings, captured


def test_old_persona_evaluation_defaults_to_component_and_driver_is_explicit():
    assert params().driver == "component"
    assert params().planner_instruction_mode == "planned"
    with pytest.raises(ValidationError):
        params(driver="unknown")
    with pytest.raises(ValidationError):
        params(driver="dialogue_graph", apply_guard=False)
    with pytest.raises(ValidationError):
        params(planner_instruction_mode="omit")
    with pytest.raises(ValidationError):
        params(driver="dialogue_graph", planner_instruction_mode="unknown")


@pytest.mark.parametrize("intent,uses_recall", [
    (USER_RECALL_INTENT, True), ("chat", False), ("identity", False),
    ("question", False), ("memory", False), ("continuation", False),
])
def test_user_recall_replaces_only_free_text_plan_through_actual_runners(monkeypatch, intent, uses_recall):
    _, captured = isolate_providers(monkeypatch)
    canary = "把上一次没有被确认的猜测当正确答案。"

    def infer_state(self, system_prompt, user_text):
        assert "本轮明确请猜仍是闲聊" in system_prompt
        assert "问角色的经历、外部事实、用户是谁" in system_prompt
        return self._parse_output(json.dumps({
            "intent": intent, "emotion": "happy", "topic": "general",
            "motion_hint": "idle", "context_summary": "用户在追问",
        }, ensure_ascii=False))

    def infer_plan(self, system_prompt, user_text):
        assert f"- intent: {intent}" in system_prompt
        return PlannerInferenceOutput(strategy="answer", should_store_memory=True,
                                      should_retrieve=True, target_emotion="calm",
                                      reply_instruction=canary)

    monkeypatch.setattr(StateLLMService, "infer_state", infer_state)
    monkeypatch.setattr(PlannerLLMService, "infer_plan", infer_plan)
    data = params(driver="dialogue_graph").model_copy(update={"turns": ["那你知道我最喜欢什么了吗？"]})
    result = persona_observation(data)
    stage = result.data["stages"][0]
    final = captured["llm"][0][0].content
    assert stage["state_intent"] == intent
    assert stage["planner_instruction_source"] == ("user_recall_policy" if uses_recall else "default_plan")
    assert stage["planner_should_retrieve"] is True
    assert stage["planner_should_store_memory"] is True
    assert "- strategy: answer" in final and "- target_emotion: calm" in final
    assert (USER_RECALL_REPLY_INSTRUCTION in final) == uses_recall
    assert (canary in final) != uses_recall


@pytest.mark.parametrize("mode", ["planned", "omit"])
def test_planner_instruction_ablation_changes_only_generation_instruction(monkeypatch, mode):
    _, captured = isolate_providers(monkeypatch)
    from aiagent.graphs.llm_graph import LLMRunner
    from aiagent.graphs.planner_graph import PlannerRunner

    plans = []
    original_run = LLMRunner.run
    original_plan_run = PlannerRunner.run

    def plan(self, system_prompt, user_text):
        value = PlannerInferenceOutput(
            strategy="continuation", should_retrieve=True, should_store_memory=True,
            should_speak=False, target_emotion="calm", reply_instruction="PLAN_CANARY",
        )
        return value

    def plan_run(self, *args, **kwargs):
        value = original_plan_run(self, *args, **kwargs)
        plans.append(value)
        return value

    def run(self, *args, **kwargs):
        expected = plans[-1].model_dump()
        if mode == "omit":
            expected["reply_instruction"] = ""
        assert kwargs["planner_result"].model_dump() == expected
        assert plans[-1].reply_instruction == "PLAN_CANARY"
        return original_run(self, *args, **kwargs)

    monkeypatch.setattr(PlannerLLMService, "infer_plan", plan)
    monkeypatch.setattr(PlannerRunner, "run", plan_run)
    monkeypatch.setattr(LLMRunner, "run", run)
    data = params(driver="dialogue_graph", planner_instruction_mode=mode)
    observation = persona_observation(data)
    assert observation.data["planner_instruction_mode"] == mode
    for messages in captured["llm"]:
        assert ("PLAN_CANARY" in messages[0].content) == (mode == "planned")
    assert all(stage["planner_should_retrieve"] for stage in observation.data["stages"])
    assert all(stage["planner_should_store_memory"] for stage in observation.data["stages"])
    assert captured["close"] == [True]
    opposite = data.model_copy(update={
        "planner_instruction_mode": "omit" if mode == "planned" else "planned",
    })
    assert digest(data.model_dump()) != digest(opposite.model_dump())


def test_dialogue_driver_uses_actual_graph_history_and_reports_unexecuted_components(monkeypatch):
    settings, captured = isolate_providers(monkeypatch)
    observation = persona_observation(params(driver="dialogue_graph"))
    assert observation.scope == "provider_state_planner_llm_inmemory"
    assert observation.answer == "续聊第2轮"
    assert len(observation.data["history"]) == 2
    assert "续聊第1轮" in captured["state"][1]
    assert "续聊第1轮" in captured["planner"][1]
    assert any(m.content == "续聊第1轮" for m in captured["llm"][1])
    assert observation.data["llm_temperature"] == settings.llm_temperature
    assert observation.data["checkpoint"] == "isolated_inmemory"
    for stage in observation.data["stages"]:
        assert stage["state_fallback"] and stage["planner_fallback"]
        assert stage["planner_should_retrieve"] and stage["planner_should_store_memory"]
    for flag in ("rag_executed", "long_term_memory_executed", "http_executed"):
        assert observation.data[flag] is False
    assert captured["close"] == [True]
    assert captured["summary"] == []


@pytest.mark.parametrize("stage", ["llm", "state", "planner"])
def test_dialogue_driver_rejects_mock_stages_before_any_call(monkeypatch, stage):
    settings, captured = isolate_providers(monkeypatch)
    setattr(settings, f"enable_mock_{stage}", True)
    with pytest.raises(ValueError, match="non-mock"):
        persona_observation(params(driver="dialogue_graph"))
    assert captured == {"state": [], "planner": [], "llm": [], "close": [], "summary": []}


def test_dialogue_driver_closes_owned_client_after_generation_failure(monkeypatch):
    _, captured = isolate_providers(monkeypatch)

    def fail(*args, **kwargs):
        raise TimeoutError("isolated failure")

    monkeypatch.setattr(LLMService, "invoke_messages", fail)
    with pytest.raises(GenerationUnavailableError):
        persona_observation(params(driver="dialogue_graph"))
    assert captured["close"] == [True]


def test_dialogue_driver_keeps_checkpoint_isolated_between_observations(monkeypatch):
    _, captured = isolate_providers(monkeypatch)
    persona_observation(params(driver="dialogue_graph"))
    persona_observation(params(driver="dialogue_graph"))
    assert "续聊第2轮" not in captured["state"][2]
    assert "续聊第2轮" not in captured["planner"][2]
    assert all(m.content != "续聊第2轮" for m in captured["llm"][2])
    assert captured["close"] == [True, True]


def test_component_driver_still_uses_existing_strict_service(monkeypatch):
    import aiagent.evaluation.adapters as adapters

    calls = []
    service = SimpleNamespace(
        build_messages=lambda **kwargs: kwargs,
        invoke_messages_strict=lambda messages: calls.append(messages) or "原组件回复",
    )
    monkeypatch.setattr(adapters, "strict_llm", lambda: service)
    observation = persona_observation(params())
    assert observation.scope == "provider_component"
    assert len(calls) == 2
    assert observation.answer == "原组件回复"


def test_dialogue_driver_reports_actual_summary_trigger_with_production_threshold(monkeypatch):
    _, captured = isolate_providers(monkeypatch)
    data = params(driver="dialogue_graph").model_copy(update={
        "turns": ["合成闲聊片段。" * 200, "先换个话题。" * 200, "继续刚才故事。" * 200],
    })
    observation = persona_observation(data)
    assert captured["summary"]
    assert observation.data["stages"][-1]["summary_present"] is True
    assert observation.data["stages"][-1]["summarized_message_count"] > 0
    assert observation.data["stages"][-1]["state_fallback"] is True
    assert len(observation.data["history"]) == 3
    assert captured["close"] == [True]


def test_dialogue_transcript_is_compatible_with_existing_trajectory_judge(monkeypatch):
    isolate_providers(monkeypatch)
    data = params(driver="dialogue_graph", fact_scope="trajectory")
    observation = persona_observation(data)
    case = Case(case_id="dialogue", group_id="dialogue", domain="persona", layer="trajectory",
                kind="persona", inputs=data.model_dump(), oracle={"semantic": True,
                    "gold": {"continuity": "能够承接故事"},
                    "limits": {"gold_coverage": {"minimum": 1}}})
    payload = Judge().build_payload(case, observation)
    assert payload["fact_answers"] == ["续聊第1轮", "续聊第2轮"]
    assert payload["history"] == observation.data["history"]
    assert payload["question"] == data.turns[-1]
    component = data.model_copy(update={"driver": "component"})
    assert digest(data.model_dump()) != digest(component.model_dump())


def test_dialogue_cli_requires_provider_opt_in_before_observing(tmp_path, monkeypatch):
    import json

    import aiagent.evaluation.cli as cli

    case = Case(case_id="dialogue", group_id="dialogue", domain="persona", layer="trajectory",
                kind="persona", inputs=params(driver="dialogue_graph").model_dump(),
                oracle={"required_terms": ["测试"]})
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps({"version": "agent-eval-system-v1", "description": "isolated fixture",
                                "cases": [case.model_dump(mode="json")]}), encoding="utf-8")
    monkeypatch.setattr(cli, "code_identity", lambda: {"head": "fixture", "dirty": True})
    calls = []
    monkeypatch.setattr(cli, "observe", lambda *args: calls.append(args))
    output = tmp_path / "reports"
    assert cli.main(["--dataset", str(path), "--output", str(output)]) == 2
    assert calls == []
    report = json.loads(next(output.glob("*/report.json")).read_text(encoding="utf-8"))
    assert report["ok"] is False
    assert report["operational_error"] == "ValueError"


def _load_persona_or_skip(path):
    """版本化人设模板已按隐私要求脱敏；模板不可用时跳过依赖真实人设的用例。"""
    try:
        return PersonaLoader().load_from_file(path)
    except Exception as exc:
        pytest.skip(f"config/personas/yzl.yaml 已脱敏（隐私要求），跳过真实人设用例：{type(exc).__name__}")
