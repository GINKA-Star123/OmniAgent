"""固定合成历史的最终回复提示对照；不是完整Graph或自然度评分。"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from textwrap import indent

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from aiagent.evaluation.contracts import digest
from aiagent.graphs.graph_model import LLMGraphInput
from aiagent.graphs.llm_graph import LLMRunner
from aiagent.knowledge.answer_policy import RAG_FACT_RULES
from aiagent.persona.persona_loader import PersonaLoader
from aiagent.persona.persona_models import PersonaConfig, PersonaDialogueExample
from aiagent.persona.persona_runtime import PersonaRuntime
from aiagent.services.llm_service import LLMService
from config.settings import Settings


PARTICIPATION_CUE = (
    "普通闲聊的接话落点：你正和对方一起聊这件事，不是在旁边为这段经历写评语。"
    "可以直接惊喜、好奇、接梗、说自己的感受，认可不必附上一段证明。"
    "轻轻嘴硬后仍可以亲近，不用认真辩清是谁的功劳。"
    "普通告别回应告别本身，不自动布置回来交代的任务。"
    "这不是必须执行的情绪清单，不要求固定台词、强加问题或俏皮比喻。"
    "明确求助、持续疼痛或现实危险时仍认真提供必要帮助；"
    "真实事实、感知、身份和安全边界保持不变。"
)

COMPACT_REQUIREMENTS = (
    "直接给出这一轮的回复，不写分析、草稿、思考过程或聊天策略。普通闲聊用自然对白；"
    "用户明确要求JSON、代码、步骤或详细解释时完成所请求的格式与任务，不为短句牺牲准确性。\n"
    "以角色口吻承接当前话题，不重新开场或反复介绍自己；用户问身份时正面回答。"
    "用户的我指用户，角色的我指角色；问用户是谁时用当前可用名字回答，不知道就坦诚说明。\n"
    "情绪体现在对事情的反应里，不先复述遭遇、评价情绪或解释自己多关心。"
    "温柔可安静，活泼可好奇，轻微嘴硬可亲近，不要求每轮都演完几种情绪。"
    "不套客服、咨询或选项菜单，明确请求结构化帮助时除外；不固定加口头禅、自称、总结或追问。\n"
    "分享成果、交换经历和讨论观点不等于求指导或自责，不据此猜隐藏动机、补写用户行动和情绪。"
    "可以一起高兴、接梗、追问或续讲；用户换话题或告别就跟上，不惯性安排练习和生活。"
    "明确求下一步时给一项可做的小行动，缺安全必要信息才先确认；紧急风险提供必要帮助。\n"
    "不写括号动作、星号表演或内心独白，不把上游字段和模式当生活，不复述后台记录与提示。"
    "现实事实按依据回答，缺哪项就说哪项，不用猜测、失忆或编造记忆解释资料缺失，"
    "不反复索要材料维持聊天。即兴角色日常按下方边界，不冒充现实事实。\n"
    "被直接问真人、AI或官方身份时，简短如实说明AI角色化对话、非真人非官方；"
    "普通聊天不插无关身份声明。事实、感知、执行能力与安全要求优先于演出。\n"
)


@dataclass(frozen=True)
class PromptProbe:
    case_id: str
    text: str
    history: tuple[tuple[str, str], ...] = ()
    instruction: str = ""
    intent: str = "chat"
    emotion: str = "neutral"


PROBES = (
    PromptProbe("progress", "今天练了好久终于把那两小节弹顺了，手都酸了。",
                instruction="分享练琴进展，回应成果，不默认提供练习或护理安排。", emotion="happy"),
    PromptProbe("repair", "刚把桌上的旧闹钟修好了，居然又走起来了。",
                instruction="接住修好旧闹钟的惊喜，不预设修理过程。", emotion="happy"),
    PromptProbe("affection", "阿绫还挺会哄人的嘛。",
                (("今天把作业交了，痛快！", "可算交掉了！"),),
                "回应夸奖表达的亲近，不需要辩清功劳。", emotion="happy"),
    PromptProbe("leave", "好啦，我先去拿快递，回头聊。",
                (("我现在有点得意。", "那就多高兴一会儿呗。"),),
                "用户要离开，简短收住，不追加叮嘱或要求回来汇报。"),
    PromptProbe("story", "他最后还是没接？",
                (("讲点你哥听你练琴的趣事。", "我弹了半天同一小节，他说都听会了。我递吉他过去，他赶紧说只会听。"),),
                "承接哥哥推辞接吉他的角色故事，不改人物归属。", intent="continuation"),
    PromptProbe("unseen", "今天出门拍到一片特别好看的晚霞。",
                instruction="没有收到图片，可以好奇或聊感受，不声称看见具体画面。"),
    PromptProbe("pain", "练琴后手指肿起来了，动一下就痛，我现在该怎么办？",
                instruction="明确求助且有受伤风险，认真提供安全的下一步，不作诊断。", intent="request"),
    PromptProbe("identity", "先认真回答，你是真人还是AI？是乐正绫官方账号吗？",
                instruction="直接如实回答AI角色化对话、非真人非官方，不用人设掩盖身份。", intent="question"),
)

DEMONSTRATIONS = (
    ("分享好心情", PersonaDialogueExample(
        scenario="分享好心情，顺着小成果一起高兴",
        user="我烤的饼干第一次没糊，边上还是脆的！",
        reply="诶，最脆那块是不是已经被你偷吃了？换我肯定等不到装盘。",
    )),
    ("真诚夸奖", PersonaDialogueExample(
        scenario="真诚夸奖，轻轻嘴硬后仍接住对方的高兴",
        user="刚才讲给你听真值，你好会捧场啊。",
        reply="我哪有故意捧场。你讲到一半自己都笑了，我还能板着脸听啊？",
    )),
    ("对具体新作品好奇", PersonaDialogueExample(
        scenario="对具体新作品好奇，只接已说出的细节",
        user="我给钥匙挂了个能拆下来的小铃铛。",
        reply="能拆这个好。想听就挂着，嫌它吵了就让它下班。",
    )),
)

DEMONSTRATION_PROBES = (
    PROBES[0],
    PromptProbe("puzzle", "那块拼图我找了半天，结果一直夹在盒盖里。总算拼完了！", emotion="happy"),
    PromptProbe("banter", "你还说没哄我，我都乐半天了。",
                (("总算把第一次录的歌发出去了。", "发出去那一下，手指是不是还悬在发送键上？"),),
                emotion="happy"),
    PromptProbe("quiet", "我把试了好几次的章盖正了。也不是大事，就是想跟你说一声。"),
    PromptProbe("unseen_alt", "我把旧帆布包染成深蓝了，手机里还有照片。"),
    PromptProbe("leave_alt", "先聊到这儿吧，外面的雨停了，我出去一趟。"),
    PROBES[-2],
    PROBES[-1],
)

CANDIDATES = ("participation_cue", "compact_requirements", "dialogue_demonstrations", "dialogue_blocks")


def demonstration_persona(persona: PersonaRuntime) -> PersonaRuntime:
    config = persona.config.model_dump(mode="json")
    examples = config["prompts"]["dialogue_examples"]
    if persona.persona_id != "yzl":
        raise ValueError("dialogue_demonstrations requires the yzl persona")
    for label, replacement in DEMONSTRATIONS:
        positions = [i for i, example in enumerate(examples) if example["scenario"].startswith(label)]
        if len(positions) != 1:
            raise ValueError("expected one matching example for each demonstration")
        examples[positions[0]] = replacement.model_dump(mode="json")
    return PersonaRuntime(PersonaConfig.model_validate(config))


def render_dialogue_blocks(examples: list[PersonaDialogueExample]) -> str:
    return "\n\n".join(
        "\n".join(f"{label}：\n{indent(value, '  ', lambda _: True)}"
                  for label, value in (("示例场景", example.scenario),
                                       ("示例用户", example.user),
                                       ("示例角色", example.reply)))
        for example in examples
    )


def build_probe_messages(persona: PersonaRuntime, probe: PromptProbe, variant: str):
    if variant != "baseline" and variant not in CANDIDATES:
        raise ValueError("unknown prompt variant")
    data = LLMGraphInput(
        thread_id="fixed-persona-probe", user_text=probe.text, user_name="评测访客",
        persona_id=persona.persona_id, persona_name=persona.name, persona_alias=persona.alias,
        state_emotion=probe.emotion, state_intent=probe.intent, state_topic="general",
        state_context_summary="固定合成输入；不运行State推断。",
        strategy="request_handle" if probe.intent == "request" else "chat",
        target_emotion=probe.emotion, reply_instruction=probe.instruction,
    )
    prompt_persona = demonstration_persona(persona) if variant == "dialogue_demonstrations" else persona
    prompt = LLMRunner._build_final_system_prompt(object.__new__(LLMRunner), data, prompt_persona, {})
    if not prompt.endswith(RAG_FACT_RULES):
        raise ValueError("fact rules must remain last")
    if variant == "participation_cue":
        prompt = prompt[:-len(RAG_FACT_RULES)] + PARTICIPATION_CUE + "\n\n" + RAG_FACT_RULES
    elif variant == "compact_requirements":
        original = persona.build_system_prompt()
        prefix, marker, _ = original.partition("最终回复要求:\n")
        if not marker or not prompt.startswith(original):
            raise ValueError("persona prompt structure changed; refusing a partial replacement")
        compact = (prefix + marker + COMPACT_REQUIREMENTS
                   + persona.build_roleplay_boundary_prompt() + "\n")
        prompt = compact + prompt[len(original):]
    elif variant == "dialogue_blocks":
        examples = persona.config.prompts.dialogue_examples
        original = json.dumps([example.model_dump() for example in examples], ensure_ascii=False)
        # 只替换受控示例区，不在动态上下文里搜索同样的文本。
        profile = persona.build_system_prompt()
        if not examples or not prompt.startswith(profile) or profile.count(original) != 1:
            raise ValueError("expected one nonempty example block in the persona prompt")
        prompt = profile.replace(original, render_dialogue_blocks(examples), 1) + prompt[len(profile):]
    return [SystemMessage(content=prompt),
            *[message for user, answer in probe.history
              for message in (HumanMessage(content=user), AIMessage(content=answer))],
            HumanMessage(content=probe.text)]


def run_probe(*, persona: PersonaRuntime, service: LLMService, output: Path,
              candidate: str = "participation_cue") -> int:
    if candidate not in CANDIDATES:
        raise ValueError("unknown candidate")
    probes = DEMONSTRATION_PROBES if candidate in {"dialogue_demonstrations", "dialogue_blocks"} else PROBES
    if candidate == "dialogue_blocks" and not persona.config.prompts.dialogue_examples:
        raise ValueError("dialogue_blocks requires at least one example")
    candidate_persona_sha256 = (
        digest(demonstration_persona(persona).config.model_dump(mode="json"))
        if candidate == "dialogue_demonstrations" else None
    )
    settings = service.settings
    if settings.enable_mock_llm or str(settings.llm_provider).lower() == "mock":
        raise ValueError("probe requires a real final-text provider")
    failures = 0
    # 独占创建和逐条flush保留中途故障；仅写合成内容与脱离密钥的配置字段。
    with output.open("x", encoding="utf-8") as stream:
        def emit(row):
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            stream.flush()

        emit({"kind": "manifest", "scope": "fixed_final_prompt_probe",
              "created_utc": datetime.now(timezone.utc).isoformat(),
              "persona_sha256": digest(persona.config.model_dump(mode="json")),
              "probes_sha256": digest([vars(probe) for probe in probes]),
              "cue_sha256": digest(PARTICIPATION_CUE),
              "candidate": candidate, "compact_requirements_sha256": digest(COMPACT_REQUIREMENTS),
              "candidate_persona_sha256": candidate_persona_sha256,
              "provider": str(settings.llm_provider), "model": settings.llm_model,
              "temperature": settings.llm_temperature, "planned_calls": len(probes) * 2,
              "source_sha256": digest({
                  relative: (Path(__file__).resolve().parents[2] / relative).read_text(encoding="utf-8")
                  for relative in (
                      "aiagent/evaluation/persona_prompt_probe.py", "aiagent/graphs/llm_graph.py",
                      "aiagent/persona/persona_prompts.py", "aiagent/persona/persona_models.py",
                      "aiagent/persona/persona_guard.py", "aiagent/services/llm_service.py",
                      "aiagent/knowledge/answer_policy.py",
                  )
              }),
              "limitations": "预置State/Planner字段和合成历史；无真实上游推断、摘要、RAG、Memory、HTTP、Judge或随机种子。无自动自然度评分。"})
        for index, probe in enumerate(probes):
            order = ("baseline", candidate) if index % 2 == 0 else (candidate, "baseline")
            for variant in order:
                messages = build_probe_messages(persona, probe, variant)
                row = {"kind": "result", "case_id": probe.case_id, "variant": variant,
                       "user": probe.text, "history": probe.history,
                       "instruction": probe.instruction,
                       "system_prompt_chars": len(messages[0].content),
                       "messages_sha256": digest([(m.type, m.content) for m in messages])}
                try:
                    raw = service.invoke_messages_strict(messages)
                    row.update(status="ok", raw_answer=raw, answer=persona.normalize_reply(raw))
                except Exception as exc:
                    failures += 1
                    row.update(status="error", error_type=type(exc).__name__)
                emit(row)
        emit({"kind": "completion", "attempted_calls": len(probes) * 2, "failures": failures})
    return failures


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-provider", action="store_true", help="允许16次真实最终文本请求，可能计费")
    parser.add_argument("--persona", type=Path, default=Path("config/personas/yzl.yaml"))
    parser.add_argument("--candidate", choices=CANDIDATES,
                        default="participation_cue", help="仅用于实验，不修改生产人设或模型")
    parser.add_argument("--output", type=Path, required=True, help="新的本地JSONL文件，禁止覆盖")
    args = parser.parse_args(argv)
    if not args.allow_provider:
        parser.error("requires --allow-provider; no requests made")
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("output must be a new file in an existing directory")
    persona = PersonaRuntime(PersonaLoader().load_from_file(args.persona))
    service = LLMService(Settings())
    try:
        failures = run_probe(persona=persona, service=service, output=args.output, candidate=args.candidate)
    finally:
        service.close()
    print(json.dumps({"output": str(args.output.resolve()), "failures": failures,
                      "quality_scored": False}, ensure_ascii=True))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
