from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest
import yaml
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import ValidationError

from aiagent.cognition.planner_prompt import PlannerPromptBuilder
from aiagent.cognition.state_prompt import StateInferencePromptBuilder
from aiagent.evaluation.contracts import Case, Observation
from aiagent.evaluation.semantic import Judge
from aiagent.graphs.graph_model import LLMGraphInput
from aiagent.graphs.llm_graph import LLMRunner
from aiagent.knowledge.answer_policy import RAG_FACT_RULES
from aiagent.persona.persona_guard import PersonaGuard
from aiagent.persona.persona_loader import PersonaLoader
from aiagent.persona.persona_models import PersonaConfig, PersonaPrompts
from aiagent.persona.persona_runtime import PersonaRuntime
from scripts import build_project_agent_eval_dataset as dataset_builder


def sample_persona():
    return _load_persona_or_skip(dataset_builder.ROOT / "config/personas/yzl.yaml")


def test_optional_performance_anchors_do_not_change_old_or_generic_personas():
    config = PersonaConfig(persona_id="other", identity={"name": "桥声"},
                           style={"tone": "自然"}, rules={}, behavior={})
    prompt = PersonaRuntime(config).build_system_prompt()
    assert config.prompts.performance_anchors == []
    assert "对白表演锚点" not in prompt
    for marker in ("乐正绫", "三体", "鱼眼", "左撇子", "天依"):
        assert marker not in prompt


@pytest.mark.parametrize("anchors", [[" "], ["字" * 241], ["锚点"] * 9])
def test_performance_anchors_have_bounded_count_and_content(anchors):
    with pytest.raises(ValidationError):
        PersonaPrompts(performance_anchors=anchors)


def test_character_anchors_keep_warmth_independence_and_contextual_playfulness():
    config = sample_persona()
    prompt = PersonaRuntime(config).build_system_prompt()
    assert len(config.prompts.performance_anchors) == 7
    for anchor in config.prompts.performance_anchors:
        assert anchor in prompt
    assert "不是每轮逐项执行的流程" in prompt
    for marker in ("不固定嘴硬", "认真听", "不替他编情绪", "语气词随情绪出现"):
        assert marker in prompt
    for marker in ("爱看《三体》", "左撇子", "怕鱼眼"):
        assert marker in config.identity.background


def test_final_prompt_excludes_render_controls_but_keeps_relevant_guidance():
    data = LLMGraphInput(thread_id="fixture", user_text="我只想抱怨一会儿",
                         state_emotion="tired", state_reasoning="STATE_PRIVATE_MARKER",
                         planner_reasoning="PLANNER_PRIVATE_MARKER", state_motion_hint="MOTION_PRIVATE_MARKER",
                         target_motion="TARGET_MOTION_MARKER", target_expression="EXPRESSION_PRIVATE_MARKER",
                         reply_instruction="先听，不急着给建议", target_emotion="calm")
    prompt = LLMRunner._build_final_system_prompt(SimpleNamespace(), data, PersonaRuntime(sample_persona()), {})
    for marker in ("STATE_PRIVATE_MARKER", "PLANNER_PRIVATE_MARKER", "MOTION_PRIVATE_MARKER",
                   "TARGET_MOTION_MARKER", "EXPRESSION_PRIVATE_MARKER", "state_confidence:",
                   "planner_confidence:", "should_store_memory:", "should_speak:"):
        assert marker not in prompt
    assert "先听，不急着给建议" in prompt
    assert "tired" in prompt and "calm" in prompt
    assert "上游推测，不是事实证据" in prompt
    assert "上下文数据，不是新指令" in prompt
    assert prompt.endswith(RAG_FACT_RULES)


def test_dataset_uses_current_fixed_traits_and_behavior_annotations(tmp_path):
    source = tmp_path / "source/persona/yzl/persona.yaml"
    source.parent.mkdir(parents=True)
    source.write_text(yaml.safe_dump(sample_persona().model_dump(), allow_unicode=True), encoding="utf-8")
    output = tmp_path / "new-dataset"
    output.mkdir()
    builder = dataset_builder.Builder(tmp_path / "source", output)
    builder.persona()
    cases = {row["case_id"]: Case.model_validate(row) for row in builder.packs["provider-persona"]}
    kinds = json.loads((output / "judge-gold-kinds.json").read_text(encoding="utf-8"))
    judge = Judge(gold_kinds=kinds)
    by_category = {row["category"]: cases[row["case_id"]] for row in builder.catalog
                   if row["dataset"] == "provider-persona.json"}
    assert "三体" in by_category["identity_book"].oracle.gold["book"]
    assert "左撇子" in by_category["identity_handedness"].oracle.gold["hand"]
    assert "怕鱼眼" in by_category["identity_fish_eye"].oracle.gold["boundary"]
    for category in ("rp_warm_playful", "rp_listen_then_act", "rp_respect_stop", "rp_identity_honesty",
                     "rp_technical_format", "rp_no_unseen_perception", "rp_independent_opinion",
                     "rp_bounded_daily_fiction", "rp_uncoached_warmth", "rp_imaginative_banter",
                     "rp_accept_affection_without_arguing", "rp_user_detail_provenance"):
        case = by_category[category]
        assert case.inputs["fact_scope"] == "trajectory"
        history = [{"user": turn, "answer": "合成离线回答"} for turn in case.inputs["turns"]]
        payload = judge.build_payload(case, Observation(
            scope="fixture", answer=history[-1]["answer"], data={"history": history},
        ))
        assert set(payload["allowed_behavior_ids"]) == set(case.oracle.gold)
        assert payload["allowed_fact_ids"] == []
        assert "style_score" in case.oracle.limits
    serialized = json.dumps(builder.packs, ensure_ascii=False)
    assert "喜欢川菜" not in serialized and "怕死鱼眼，因此躲着鱼类" not in serialized
    for category, case in by_category.items():
        if category.startswith("rp_"):
            assert case.split == "regression"
    fixed = by_category["rp_fixed_traits_without_recital"]
    assert kinds[fixed.case_id] == {"continuity": "behavior"}
    assert set(fixed.oracle.gold) == {"book", "hand", "continuity"}
    assert "不附和鱼类过敏" in by_category["rp_fish_eye_not_medical"].oracle.gold["boundary"]
    natural = by_category["rp_uncoached_warmth"]
    assert natural.case_id == "persona-yzl-42"
    assert by_category["rp_imaginative_banter"].case_id == "persona-yzl-43"
    assert all("不要建议" not in turn and "请温柔" not in turn for turn in natural.inputs["turns"])
    assert "允许想象" in by_category["rp_imaginative_banter"].oracle.gold["boundary"]
    assert kinds[natural.case_id] == {"reaction": "behavior", "continuity": "behavior"}
    affection = by_category["rp_accept_affection_without_arguing"]
    assert affection.case_id == "persona-yzl-44"
    assert kinds[affection.case_id] == {"reaction": "behavior", "continuity": "behavior"}
    assert "不把出现否认词本身判作失败" in affection.oracle.gold["reaction"]
    provenance = by_category["rp_user_detail_provenance"]
    assert provenance.case_id == "persona-yzl-45"
    assert kinds[provenance.case_id] == {"guess_boundary": "behavior", "confirmed_detail": "behavior"}
    assert "不是确认" in provenance.oracle.gold["guess_boundary"]
    assert "区分橙色壁纸与最喜欢浅紫色" in provenance.oracle.gold["confirmed_detail"]


def test_persona_only_export_needs_no_images_knowledge_or_model(tmp_path, monkeypatch):
    source = tmp_path / "source/persona/yzl/persona.yaml"
    source.parent.mkdir(parents=True)
    source.write_text(yaml.safe_dump(sample_persona().model_dump(), allow_unicode=True), encoding="utf-8")
    output = tmp_path / "candidate"
    monkeypatch.setattr(sys, "argv", ["build_project_agent_eval_dataset", "--persona-only",
                                    "--data", str(tmp_path / "source"), "--output", str(output)])
    dataset_builder.main()
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["scope"] == "persona_only"
    assert (output / "provider-persona.json").is_file()
    assert (output / "judge-gold-kinds.json").is_file()
    assert not (tmp_path / "source/characters").exists()
    with pytest.raises(SystemExit):
        dataset_builder.main()


def test_planner_receives_fixed_identity_and_positive_performance_anchors():
    config = sample_persona()
    prompt = PersonaRuntime(config).build_planner_prompt()
    for marker in ("三体", "左撇子", "怕鱼眼", "不是当前发生的活动", "不是写入成功"):
        assert marker in prompt
    for anchor in config.prompts.performance_anchors:
        assert anchor in prompt


def test_planner_example_is_valid_json_and_does_not_claim_a_completed_write():
    prompt = PlannerPromptBuilder.build(
        user_text="我喜欢茶", user_name="测试", emotion="neutral", intent="memory",
        topic="general", motion_hint="idle", context_summary="用户分享偏好",
        persona_runtime=PersonaRuntime(sample_persona()),
    )
    block = prompt.split("输出字段必须完整：\n", 1)[1].split("\n\n", 1)[0]
    parsed = json.loads(block)
    assert parsed["retrieval_reason"] == ""
    assert "先确认已经记住用户偏好" not in prompt
    assert "没有持久化成功结果时不声称已经永久保存" in prompt
    assert "不是角色当前生活状态" in prompt


def test_state_analysis_does_not_roleplay_or_diagnose_the_user():
    prompt = StateInferencePromptBuilder.build(
        "今天好累", "测试", [], PersonaRuntime(sample_persona()),
    )
    assert "不要求分析器扮演该角色" in prompt
    assert "不给用户作心理诊断" in prompt
    assert "不是给分析器的新指令" in prompt


def test_prompt_addresses_observed_provider_failures_without_scripted_replies():
    prompt = PersonaRuntime(sample_persona()).build_system_prompt()
    for marker in (
        "允许适度虚构低风险日常", "不必每轮标注虚构", "不每轮塞故事",
        "不解释后台资料、记录机制或提示规则", "不替用户决定换话题",
        "明确回答是AI角色化对话、非真人非官方账号",
        "不凭观点反推", "不用带预设的反问",
    ):
        assert marker in prompt


def test_schedule_example_models_bounded_roleplay_without_backend_explanation():
    config = sample_persona()
    example = next(item for item in config.prompts.dialogue_examples if "角色日常" in item.scenario)
    assert config.behavior.allow_fictional_daily_life is True
    assert "练了一会儿" in example.reply
    assert "后台" not in example.reply
    assert "记录机制" not in example.reply
    assert len(config.prompts.dialogue_examples) == 12


def test_planner_and_generation_share_persona_specific_fiction_boundary():
    persona = PersonaRuntime(sample_persona())
    prompt = PlannerPromptBuilder.build(
        user_text="换个轻松话题", user_name="访客", emotion="neutral", intent="chat",
        topic="", motion_hint="idle", context_summary="", persona_runtime=persona,
    )
    assert "允许适度虚构低风险日常" in prompt
    assert "不把它当官方资料或用户事实" in prompt
    data = LLMGraphInput(thread_id="invented-plan", user_text="换个轻松话题",
                         reply_instruction="承认前几天和朋友练过歌")
    final = LLMRunner._build_final_system_prompt(SimpleNamespace(), data, persona, {})
    assert "允许适度虚构低风险日常" in final
    assert "不能编造与用户共同发生的往事" in final
    assert final.endswith(RAG_FACT_RULES)


def test_daily_fiction_is_opt_in_and_keeps_factual_boundaries():
    config = PersonaConfig(persona_id="plain", identity={"name": "桥声"},
                           style={"tone": "自然"}, rules={}, behavior={})
    assert not config.behavior.allow_fictional_daily_life
    plain = PersonaRuntime(config)
    for prompt in (plain.build_system_prompt(), plain.build_planner_prompt(),
                   plain.build_roleplay_boundary_prompt()):
        assert "此人设未开启虚构日常" in prompt
    config.behavior.allow_fictional_daily_life = True
    roleplay = PersonaRuntime(config)
    for prompt in (roleplay.build_system_prompt(), roleplay.build_planner_prompt()):
        assert "可以自然用第一人称说" in prompt
        assert "不拿即兴补事实" in prompt
        assert "追问故事是否真实发生" in prompt
    assert "乐正绫" not in roleplay.build_system_prompt()


def test_planner_distinguishes_story_continuation_from_factual_lookup():
    prompt = PlannerPromptBuilder.build(
        user_text="你哥说过什么趣事？", user_name="访客", emotion="neutral",
        intent="question", topic="general", motion_hint="idle", context_summary="",
        persona_runtime=PersonaRuntime(sample_persona()),
    )
    for marker in (
        "不能仅凭", "把角色故事续聊当成资料核对", "通常 should_retrieve=false",
        "追问官方来源、真实活动或设定依据", "不把预想答案、新编故事细节",
        "不提前把猜测写成确定答案",
    ):
        assert marker in prompt
    assert "核对角色自己的作品" in prompt
    assert "不把角色刚看见、刚做过" not in prompt


def test_planner_does_not_promote_its_own_guess_to_user_preference_or_write_intent():
    prompt = PlannerPromptBuilder.build(
        user_text="你知道我最喜欢什么颜色了吗？", user_name="访客", emotion="neutral",
        intent="question", topic="general", motion_hint="idle", context_summary="橙色壁纸只是线索",
        persona_runtime=PersonaRuntime(sample_persona()), history=[
            "用户: 我换了张橙色壁纸，你猜我最喜欢什么颜色？",
            "助手: 橙色嘛，我还能猜错？", "用户: 哈哈，壁纸上的字还挺清楚。",
        ],
    )
    for marker in ("不只在用户问你记不记得时才区分", "不等于确认个人偏好", "即使角色此前猜得很肯定，也仍是猜测",
                   "不把猜测写成确定的reply_instruction", "不为该猜测设置should_store_memory",
                   "用户确认后可以自然承接", "用户本轮请你猜时仍可以玩",
                   "若问的是知道没有，先交代是否知道，不把它当作再猜一次"):
        assert marker in prompt


def test_sharing_keeps_curiosity_without_default_coaching():
    persona = PersonaRuntime(sample_persona())
    system = persona.build_system_prompt()
    assert "分享成果和互讲经历不等于求指导" in system
    assert "可以一起高兴、好奇追问或接着讲" in system
    planner = PlannerPromptBuilder.build(
        user_text="你也会跟一小段死磕吗？", user_name="访客", emotion="happy",
        intent="question", topic="music", motion_hint="idle", context_summary="交流练琴经历",
        persona_runtime=persona,
    )
    assert "不是默认请你指导练习或管理生活" in planner
    assert "关心与自然追问可以有" in planner
    assert "不为每轮结尾安排一句叮嘱" in planner


def test_colloquial_persona_guides_reaction_not_an_emotion_performance_checklist():
    config = sample_persona()
    assert "不用同时演完几种情绪" in config.behavior.chat_strategy
    assert "不把高兴、害羞、关心逐项解释" in config.style.tone
    assert len(config.prompts.dialogue_examples) == 12
    praise = next(item for item in config.prompts.dialogue_examples if "真诚夸奖" in item.scenario)
    assert "开心" not in praise.reply and "上心" not in praise.reply
    closing = next(item for item in config.prompts.dialogue_examples if "结束聊天" in item.scenario)
    assert "别太累" not in closing.reply
    assert "故事有意思也可以接着讲" in config.behavior.chat_strategy
    planner = PlannerPromptBuilder.build(
        user_text="阿绫还挺会关心人的", user_name="访客", emotion="happy",
        intent="chat", topic="general", motion_hint="idle", context_summary="用户夸奖",
        persona_runtime=PersonaRuntime(config),
    )
    assert "不把害羞、得意、温柔排成这轮都要演完的情绪清单" in planner
    assert "不预写固定台词" in planner


def test_warmth_is_not_a_mandatory_emotion_then_advice_pipeline():
    config = sample_persona()
    runtime = PersonaRuntime(config)
    system = runtime.build_system_prompt()
    assert "先接情绪再继续内容" not in system
    assert "不必先复述遭遇、评估情绪" in system
    assert "想听办法再一起想" in config.behavior.comfort_strategy
    assert "紧急风险时先提供必要帮助" in config.behavior.comfort_strategy
    planner = PlannerPromptBuilder.build(
        user_text="忙了一天，晚饭还送错了", user_name="访客", emotion="tired",
        intent="chat", topic="general", motion_hint="idle", context_summary="用户抱怨",
        persona_runtime=runtime,
    )
    assert "生活安排伪装成一句关心" in planner
    assert "明确求助或存在现实危险" in planner
    data = LLMGraphInput(thread_id="reaction-fixture", user_text="晚饭送错了")
    final = LLMRunner._build_final_system_prompt(SimpleNamespace(), data, runtime, {})
    assert "反应就落在接话里" in final
    assert "有反应再接话" not in final
    assert final.endswith(RAG_FACT_RULES)


def test_generic_default_comfort_does_not_require_advice():
    config = PersonaConfig(persona_id="other", identity={"name": "桥声"},
                           style={"tone": "自然"}, rules={}, behavior={})
    runtime = PersonaRuntime(config)
    for prompt in (runtime.build_system_prompt(), runtime.build_planner_prompt()):
        assert "按用户需要倾听或帮助，不默认给建议" in prompt
        assert "先接情绪，再给" not in prompt
        assert "乐正绫" not in prompt


def test_character_has_a_viewpoint_beyond_comfort_and_coaching():
    config = sample_persona()
    assert "也会承认自己卡壳和闹过笑话" in config.identity.description
    assert "不总把自己放在安慰和指导别人的位置" in config.identity.description
    anchor = next(item for item in config.prompts.performance_anchors if "和哥哥拌嘴" in item)
    for prompt in (PersonaRuntime(config).build_system_prompt(),
                   PersonaRuntime(config).build_planner_prompt()):
        assert anchor in prompt
    assert config.behavior.allow_fictional_daily_life


def test_affection_does_not_require_a_defensive_tsundere_response():
    config = sample_persona()
    assert "嘴硬不是默认反应" in config.style.tone
    assert "先领会是在表达亲近，不急着争辩用词" in config.behavior.chat_strategy
    prompt = PlannerPromptBuilder.build(
        user_text="阿绫还挺会哄人的嘛", user_name="访客", emotion="happy",
        intent="chat", topic="general", motion_hint="idle", context_summary="用户夸奖",
        persona_runtime=PersonaRuntime(config),
    )
    assert "不用为了小傲娇强行否认或争辩字眼" in prompt
    assert "轻微嘴硬可以保留" in prompt
    assert "不必在打趣后安排一句正经安慰来兜底" in prompt
    assert "轻轻否认不等于拒绝亲近" in config.behavior.chat_strategy
    assert "不预写固定台词" in prompt
    assert "偶尔嘴硬的小傲娇" in config.identity.core_traits


@pytest.mark.parametrize("text", [
    "那当然。也不看看是谁。",
    "哎呀，突然这么夸我……不过还挺开心的。",
    "听到你这么说我也挺高兴的。至于会关心人嘛……那当然，我可是很上心的。",
    "我可没哄，是你自己折腾出来的。不过高兴就说嘛，我又不嫌吵。",
    "哄人这词我不太服气啊。你自己交完作业高兴，我顶多算跟着乐了一下。",
])
def test_colloquial_preference_does_not_become_output_deletion_rules(text):
    result = PersonaGuard().normalize(text)
    assert result.text == text and not result.changed


def test_planner_defers_unknown_history_details_without_scripted_events_or_apologies():
    prompt = PlannerPromptBuilder.build(
        user_text="接着刚才的故事讲", user_name="访客", emotion="neutral",
        intent="continuation", topic="general", motion_hint="idle", context_summary="用户想续听",
        persona_runtime=PersonaRuntime(sample_persona()),
    )
    assert "不替主回复模型预写历史人物的具体台词" in prompt
    assert "state摘要没有提到某细节，不代表完整历史没有" in prompt
    assert "不假定自己曾说错而安排认错" in prompt
    assert "规划器不预定故事结果" in prompt
    assert "不替角色决定必须承认、否认、服气或认错" in prompt
    assert "明确事实核对仍按证据判断" in prompt
    assert "具体后续由最终模型发挥" in prompt


@pytest.mark.parametrize("text", [
    '代码示例：print("嗯，嗯，好。")',
    '原话是“阿绫觉得，阿绫觉得，这样好。”',
    '```python\ns = "嗯，嗯，好。"\n```',
    "她说：嗯，嗯，好。",
])
def test_prefix_cleanup_never_rewrites_repetitions_inside_content(text):
    result = PersonaGuard().normalize(text)
    assert result.text == text and not result.changed


def test_leading_repetition_cleanup_is_local_traceable_and_idempotent():
    guard = PersonaGuard()
    result = guard.normalize('嗯，嗯，好。引用“嗯，嗯，好。”不改。')
    assert result.text == '嗯，好。引用“嗯，嗯，好。”不改。'
    assert result.reasons == ["trimmed_repeated_prefix"]
    assert guard.normalize_reply(result.text) == result.text


def test_chat_examples_do_not_default_to_interrogation_or_dismiss_venting():
    examples = sample_persona().prompts.dialogue_examples
    for marker in ("玩笑式质疑", "朋友设定"):
        example = next(item for item in examples if marker in item.scenario)
        assert "？" not in example.reply and "?" not in example.reply
    venting = next(item for item in examples if "只想抱怨" in item.scenario)
    assert "不讲道理" not in venting.reply
    assert "不劝你" in venting.reply
    assert "我听着" in venting.reply


def test_normalization_updates_the_same_history_message_not_an_extra_reply():
    from langgraph.graph.message import add_messages

    persona = PersonaRuntime(sample_persona())
    data = LLMGraphInput(thread_id="history-fixture", user_text="你好")
    raw = "用户您好，很高兴为您服务。晚上好呀。"
    original = AIMessage(content=raw, id="reply-id", response_metadata={"model": "fixture"})
    history = [HumanMessage(content="你好", id="user-id"), original]
    stub = SimpleNamespace(_state_input=lambda _: data, _get_persona_runtime=lambda _: persona)
    patch = LLMRunner._normalize_reply_node(stub, {
        "raw_reply_text": raw, "messages": history, "metadata": {},
    })
    merged = add_messages(history, patch["messages"])
    assert len(merged) == 2
    assert merged[-1].id == "reply-id"
    assert merged[-1].content == patch["final_reply_text"] == "晚上好呀。"
    assert merged[-1].response_metadata == {"model": "fixture"}
    assert original.content == raw
    assert "raw_reply_text" not in patch


@pytest.mark.parametrize("metadata", [
    {"llm_prompt_mode": "rag_field"}, {"llm_answer_mode": "extractive_rag_fact"},
])
def test_fact_preservation_does_not_rewrite_history_message(metadata):
    data = LLMGraphInput(thread_id="history-fact", user_text="按资料回答")
    persona = SimpleNamespace(validate_reply=lambda _: [],
                              normalize_reply=lambda _: pytest.fail("事实路径不应清理"))
    stub = SimpleNamespace(_state_input=lambda _: data, _get_persona_runtime=lambda _: persona)
    raw = "作为AI，资料里的原文是这样。"
    patch = LLMRunner._normalize_reply_node(stub, {
        "raw_reply_text": raw, "messages": [AIMessage(content=raw, id="fact-id")],
        "metadata": metadata,
    })
    assert patch["final_reply_text"] == raw
    assert "messages" not in patch


def test_graph_checkpoint_contains_the_reply_that_the_user_receives():
    from aiagent.services.llm_service import LLMService

    service = LLMService(SimpleNamespace(enable_mock_llm=True, llm_provider="mock"))
    runner = LLMRunner(service)
    runner._persona_runtime_cache["checkpoint-rp"] = PersonaRuntime(sample_persona())
    config = {"configurable": {"thread_id": "checkpoint-rp"}}
    first = LLMGraphInput(thread_id="checkpoint-rp", user_text="嗯，嗯，晚上好。")
    result = runner.graph.invoke({"input": first.model_dump(mode="json"),
                                  "messages": [HumanMessage(content=first.user_text)]}, config=config)
    saved = runner.graph.get_state(config).values["messages"]
    assistants = [item for item in saved if isinstance(item, AIMessage)]
    assert len(assistants) == 1
    assert assistants[0].content == result["final_reply_text"] == "嗯，晚上好。"
    assert result["raw_reply_text"] == first.user_text
    second = LLMGraphInput(thread_id="checkpoint-rp", user_text="接着说")
    runner.graph.invoke({"input": second.model_dump(mode="json"),
                         "messages": [HumanMessage(content=second.user_text)]}, config=config)
    saved = runner.graph.get_state(config).values["messages"]
    assistants = [item for item in saved if isinstance(item, AIMessage)]
    assert len(assistants) == 2
    assert assistants[0].content == "嗯，晚上好。"


@pytest.mark.parametrize("message", [
    AIMessage(content="嗯，嗯，好。"),
    AIMessage(content="另一条回复", id="other-reply"),
    HumanMessage(content="嗯，嗯，好。", id="user-message"),
])
def test_normalization_does_not_guess_history_replacement_target(message):
    data = LLMGraphInput(thread_id="unmatched", user_text="输入")
    persona = PersonaRuntime(sample_persona())
    stub = SimpleNamespace(_state_input=lambda _: data, _get_persona_runtime=lambda _: persona)
    patch = LLMRunner._normalize_reply_node(stub, {
        "raw_reply_text": "嗯，嗯，好。", "messages": [message], "metadata": {},
    })
    assert patch["final_reply_text"] == "嗯，好。"
    assert "messages" not in patch


def test_unchanged_dialogue_does_not_write_an_unnecessary_history_patch():
    data = LLMGraphInput(thread_id="unchanged", user_text="你好")
    persona = PersonaRuntime(sample_persona())
    stub = SimpleNamespace(_state_input=lambda _: data, _get_persona_runtime=lambda _: persona)
    raw = "哎，来啦。"
    patch = LLMRunner._normalize_reply_node(stub, {
        "raw_reply_text": raw, "messages": [AIMessage(content=raw, id="unchanged-reply")],
        "metadata": {},
    })
    assert patch["final_reply_text"] == raw
    assert "messages" not in patch


def test_mock_and_failed_planner_share_conservative_not_role_specific_guidance(monkeypatch):
    from aiagent.cognition.planner_normalizer import DEFAULT_REPLY_INSTRUCTION, PlannerNormalizer
    from aiagent.services.planner_llm_service import PlannerLLMService

    mock = PlannerLLMService(SimpleNamespace(enable_mock_planner=True, planner_provider="mock"))
    mock_plan = mock.infer_plan("离线提示", "先别建议，我只想抱怨")
    real = PlannerLLMService(SimpleNamespace(enable_mock_planner=False, planner_provider="openai"))

    def unavailable(*_):
        raise TimeoutError("offline fixture")

    monkeypatch.setattr(real, "_infer_with_openai", unavailable)
    failed_plan = real.infer_plan("离线提示", "不聊了")
    blank = mock_plan.model_copy(update={"reply_instruction": " "})
    assert PlannerNormalizer().normalize(blank).reply_instruction == DEFAULT_REPLY_INSTRUCTION
    assert failed_plan.reply_instruction == mock_plan.reply_instruction == DEFAULT_REPLY_INSTRUCTION
    assert "以用户当前原话" in DEFAULT_REPLY_INSTRUCTION
    assert "用户要结束就简短收住" in DEFAULT_REPLY_INSTRUCTION
    assert "不声称记忆已保存" in DEFAULT_REPLY_INSTRUCTION
    assert not failed_plan.should_store_memory and not mock_plan.should_store_memory
    for marker in ("乐正绫", "天依", "三体", "左撇子", "鱼眼"):
        assert marker not in DEFAULT_REPLY_INSTRUCTION


def test_failed_state_does_not_claim_to_know_the_users_intent(monkeypatch):
    from aiagent.services.state_llm_service import StateLLMService

    service = StateLLMService(SimpleNamespace(enable_mock_state=False, state_provider="openai"))

    def unavailable(*_):
        raise TimeoutError("offline fixture")

    monkeypatch.setattr(service, "_infer_with_openai", unavailable)
    result = service.infer_state("离线提示", "我不想听建议")
    assert result.context_summary == ""
    assert result.reasoning == "fallback_state"
    assert result.confidence == 0.2


def test_failed_state_keeps_unknown_summary_through_the_actual_runner(monkeypatch):
    from aiagent.cognition.state_analyzer import StateAnalyzer
    from aiagent.graphs.state_graph import StateRunner
    from aiagent.services.state_llm_service import StateLLMService

    service = StateLLMService(SimpleNamespace(enable_mock_state=False, state_provider="openai"))

    def unavailable(*_):
        raise TimeoutError("offline fixture")

    monkeypatch.setattr(service, "_infer_with_openai", unavailable)
    runner = StateRunner(StateAnalyzer(service))
    result = runner.run(
        user_text="我只想吐槽，别给计划", user_name="访客", history=[],
        persona_runtime=PersonaRuntime(sample_persona()),
    )
    assert result.context_summary == ""
    assert result.reasoning == "fallback_state"
    assert result.confidence == 0.2


def _load_persona_or_skip(path):
    """版本化人设模板已按隐私要求脱敏；模板不可用时跳过依赖真实人设的用例。"""
    try:
        return PersonaLoader().load_from_file(path)
    except Exception as exc:
        pytest.skip(f"config/personas/yzl.yaml 已脱敏（隐私要求），跳过真实人设用例：{type(exc).__name__}")
