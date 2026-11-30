import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from aiagent.graphs.graph_model import LLMGraphInput
from aiagent.graphs.llm_graph import LLMRunner
from aiagent.knowledge.answer_policy import RAG_FACT_RULES
from aiagent.persona.persona_loader import PersonaLoader
from aiagent.persona.persona_runtime import PersonaRuntime
from aiagent.services.llm_service import LLMService


def runtime():
    return PersonaRuntime(_load_persona_or_skip("config/personas/yzl.yaml"))


def test_final_prompt_scopes_dialogue_format_and_allows_explicit_identity_questions():
    data = LLMGraphInput(thread_id="format", user_text='只输出JSON：{"status":"ok"}')
    prompt = LLMRunner._build_final_system_prompt(SimpleNamespace(), data, runtime(), {})
    assert "不要输出 JSON" not in prompt
    assert "普通闲聊直接输出对白" in prompt
    assert "用户明确要求 JSON、代码或其他格式时" in prompt
    assert "不添加角色寒暄、解释前缀或额外结语" in prompt
    assert "用户明确问角色身份时直接回答" in prompt
    assert "真实身份边界仍须诚实" in prompt
    assert prompt.endswith(RAG_FACT_RULES)


def test_final_prompt_distinguishes_user_confirmation_from_roleplay_guessing():
    data = LLMGraphInput(thread_id="provenance", user_text="你这句给我说笑了。",
                         state_context_summary="用户笑了", reply_instruction="接住笑点。")
    prompt = LLMRunner._build_final_system_prompt(SimpleNamespace(), data, runtime(), {})
    for marker in ("用户确认的事可以接着聊", "角色先前的猜测、反问或玩笑",
                   "不因用户顺着话题接了几句就变成用户的经历、动作或习惯",
                   "对方笑或换话题时，接他新说的话，不先替他宣布你猜对了",
                   "未确认细节直接略过，不用提醒用户核实",
                   "角色演绎可承接已讲的故事", "可以自然用第一人称说"):
        assert marker in prompt
    assert prompt.endswith(RAG_FACT_RULES)


@pytest.mark.parametrize("reply", [
    '{"status":"ok","message":"嗯，嗯，好。"}',
    '{"identity":"AI角色化对话","official":false}',
    '```python\nprint("作为AI，嗯，嗯，好。")\n```',
])
def test_actual_graph_preserves_explicit_format_in_reply_and_checkpoint(monkeypatch, reply):
    service = LLMService(SimpleNamespace(enable_mock_llm=True, llm_provider="mock"))
    runner = LLMRunner(service)
    monkeypatch.setattr(service, "invoke_messages", lambda **kwargs: reply)
    config = {"configurable": {"thread_id": "format-fixture"}}
    runner._persona_runtime_cache["format-fixture"] = runtime()
    text = "按原样输出指定JSON或代码，不加前后缀。"
    data = LLMGraphInput(thread_id="format-fixture", user_text=text)
    result = runner.graph.invoke({"input": data.model_dump(mode="json"),
                                  "messages": [HumanMessage(content=text)]}, config=config)
    assert result["final_reply_text"] == result["raw_reply_text"] == reply
    saved = runner.graph.get_state(config).values["messages"]
    assert [message.content for message in saved if isinstance(message, AIMessage)] == [reply]
    if reply.startswith("{"):
        assert json.loads(result["final_reply_text"]) == json.loads(reply)


def _load_persona_or_skip(path):
    """版本化人设模板已按隐私要求脱敏；模板不可用时跳过依赖真实人设的用例。"""
    try:
        return PersonaLoader().load_from_file(path)
    except Exception as exc:
        pytest.skip(f"config/personas/yzl.yaml 已脱敏（隐私要求），跳过真实人设用例：{type(exc).__name__}")
