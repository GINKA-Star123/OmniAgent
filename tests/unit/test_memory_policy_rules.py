from aiagent.schemas.memory import MemoryCategory
from aiagent.services.memory_policy_llm_service import MemoryPolicyLLMService


class _FakeLLMService:
    def invoke_messages(self, *args, **kwargs):
        return '{"should_store": false, "reason": "llm_fallback"}'


def test_memory_policy_rule_based_explicit_preference():
    service = MemoryPolicyLLMService(llm_service=_FakeLLMService())  # type: ignore[arg-type]

    decision = service.decide_write(
        user_text="记住我喜欢川菜，不喜欢甜口。",
        assistant_text="好，我记住啦。",
        existing_memory_context="无长期记忆。",
        planner_should_store_memory=False,
    )

    assert decision.should_store is True
    assert decision.category == MemoryCategory.PREFERENCE
    assert decision.facts
    assert decision.metadata["memory_policy_source"] == "rule_based"


def test_memory_policy_separates_roleplay_events_from_user_preferences():
    service = MemoryPolicyLLMService(llm_service=_FakeLLMService())
    prompt = service._build_prompt(
        user_text="记住你刚才讲的练琴故事", assistant_text="我哥说那段他都听会了。",
        existing_memory_context="", planner_should_store_memory=True,
    )
    for marker in (
        "这是用户长期记忆，不是角色日常故事档案", "明确故事属性",
        "用户希望后续延续某个角色故事", "不能独立证明用户的身份、关系或经历",
        "facts 和 memory_hint 都必须保留主体及来源属性",
    ):
        assert marker in prompt


def test_story_preference_stays_a_user_preference_in_rule_fallback():
    service = MemoryPolicyLLMService(llm_service=_FakeLLMService())
    text = "我喜欢听角色和哥哥的练琴趣事。"
    decision = service.decide_write(text, "我哥说那段他都听会了。", "", False)
    assert decision.should_store
    assert decision.category == MemoryCategory.PREFERENCE
    assert decision.facts == [text]
    assert "我哥说" not in decision.memory_hint
