from __future__ import annotations

from aiagent.graphs.graph_model import PlannerInferenceOutput


DEFAULT_REPLY_INSTRUCTION = (
    "以用户当前原话和真实对话历史为准，直接回应具体内容。"
    "闲聊可简短接话；明确提问先回答；只想倾诉时先听，不强加建议；"
    "用户要结束就简短收住。语气遵循角色，不固定反问、总结或自我介绍，"
    "不猜测未提供的事实，不声称记忆已保存。"
)

USER_RECALL_REPLY_INSTRUCTION = (
    "用户在问你知不知道或记不记得他自己的具体信息。按这轮实际所问回答："
    "从对话、短期摘要或可用记忆中找用户明确说过或确认过的对应细节，当前纠正优先。"
    "有依据就直接答；没有就自然说还不知道，不把角色此前的猜测、物品线索或用户笑着接话当作确认，"
    "也不把问知不知道答成再猜一次。语气按角色，不解释后台机制或声称已永久保存；"
    "用户另有明确要求时继续完成，包括指定格式。"
)


class PlannerNormalizer:
    ALLOWED_STRATEGIES = {
        "chat",
        "comfort",
        "answer",
        "continuation",
        "memory_ack",
        "request_handle",
        "sing",
        "identity",
    }

    ALLOWED_EMOTIONS = {
        "neutral",
        "happy",
        "excited",
        "calm",
        "angry",
        "sad",
    }

    ALLOWED_MOTIONS = {
        "idle",
        "soft_idle",
        "smile_nod",
        "thinking",
        "excited_wave",
        "serious_still",
    }

    ALLOWED_EXPRESSIONS = {
        "neutral",
        "happy_smile",
        "bright_smile",
        "gentle",
        "serious",
    }

    def normalize(self, output: PlannerInferenceOutput) -> PlannerInferenceOutput:
        strategy = output.strategy if output.strategy in self.ALLOWED_STRATEGIES else "chat"
        target_emotion = output.target_emotion if output.target_emotion in self.ALLOWED_EMOTIONS else "neutral"
        target_motion = output.target_motion if output.target_motion in self.ALLOWED_MOTIONS else self._default_motion_for_emotion(target_emotion)
        target_expression = output.target_expression if output.target_expression in self.ALLOWED_EXPRESSIONS else self._default_expression_for_emotion(target_emotion)

        confidence = output.confidence
        if confidence < 0.0:
            confidence = 0.0
        if confidence > 1.0:
            confidence = 1.0

        reply_instruction = output.reply_instruction.strip() or DEFAULT_REPLY_INSTRUCTION
        reasoning = output.reasoning.strip() or "planner_model_normalized"

        return PlannerInferenceOutput(
            strategy=strategy,
            should_store_memory=bool(output.should_store_memory),
            should_speak=bool(output.should_speak),
            target_emotion=target_emotion,
            target_motion=target_motion,
            target_expression=target_expression,
            reply_instruction=reply_instruction,
            reasoning=reasoning,
            confidence=confidence,
            should_retrieve=bool(output.should_retrieve),
            retrieval_query=output.retrieval_query.strip(),
            retrieval_reason=output.retrieval_reason.strip(),

        )

    def _default_motion_for_emotion(self, emotion: str) -> str:
        if emotion == "happy":
            return "smile_nod"
        if emotion == "excited":
            return "excited_wave"
        if emotion == "calm":
            return "soft_idle"
        if emotion == "angry":
            return "serious_still"
        return "idle"

    def _default_expression_for_emotion(self, emotion: str) -> str:
        if emotion == "happy":
            return "happy_smile"
        if emotion == "excited":
            return "bright_smile"
        if emotion == "calm":
            return "gentle"
        if emotion == "angry":
            return "serious"
        return "neutral"
