from types import SimpleNamespace

import pytest

from aiagent.graphs.graph_model import VisionAnalyzeResult
from aiagent.graphs.main_graph import MainRunner
from aiagent.graphs.vision_graph import VisionRunner


def visual_result(**changes):
    fields = {
        "image_id": "synthetic-visual-fixture",
        "image_path": "not-a-real-upload",
        "format": "PNG",
        "image_type": "object",
        "summary": "手绘小狐狸围着绿色围巾。",
        "channels": {"scene": {"status": "ok", "item_count": 1}},
    }
    fields.update(changes)
    return VisionAnalyzeResult(**fields)


def render(result):
    return VisionRunner._build_chat_context_node(
        SimpleNamespace(), {"vision_result": result},
    )


def test_visual_sharing_is_not_automatically_an_identification_task():
    text = "画完啦，刚给它补了条围巾。"
    context = render(visual_result())["chat_context"]
    effective = MainRunner._build_effective_user_text(SimpleNamespace(), text, context)
    assert effective.startswith(text)
    assert "不把上传图片默认当成识别角色的请求" in effective
    assert "不默认逐项描述图片或鉴定角色" in effective
    assert "不把回复写成视觉分析报告" in effective
    assert "请优先根据该字段回答角色身份" not in effective
    assert "手绘小狐狸围着绿色围巾" in context
    assert "用户要求描述、读字或辨认时" in context


def test_uncertain_identity_and_missing_channels_are_still_explicit():
    result = visual_result(
        image_type="character",
        character_candidates=[{
            "character_id": "candidate", "name": "候选角色", "confidence": 0.62,
            "evidence": ["只有局部轮廓相似"],
        }],
        low_confidence_policy={"active": True, "expose_candidates": True},
    )
    rendered = render(result)
    context = rendered["chat_context"]
    assert "候选但未确认：候选角色" in context
    assert "没有达到确认阈值的角色" in context
    assert "0.620" in context and "只有局部轮廓相似" in context
    assert "不要把候选角色说成已经确认" in context
    assert "missing/partial" in context
    assert "OCR 文本只用于回答图里的文字内容" in context
    assert rendered["metadata"]["vision_character_count"] == 0
    assert rendered["metadata"]["vision_channel_ocr_status"] == "missing"


def test_confirmed_character_evidence_is_not_removed_for_style():
    context = render(visual_result(recognized_characters=[{
        "character_id": "fixture", "name": "已确认角色", "confidence": 0.92,
        "evidence": ["经策略确认的视觉证据"],
    }]))["chat_context"]
    assert "已确认：已确认角色" in context
    assert "0.920" in context and "经策略确认的视觉证据" in context
    assert "可以正常引用角色名" in context


def test_empty_visual_context_never_implies_every_channel_succeeded():
    text = MainRunner._build_effective_user_text(SimpleNamespace(), "", "")
    assert text.startswith("请你看看这张图片。")
    assert "不代表每个通道都已成功识别" in text
    assert "视觉分析未返回有效上下文" in text
    assert "已经看到图片后的上下文" not in text


@pytest.mark.parametrize("inference", ["mock", "sampled_frames"])
def test_gif_sampling_boundary_and_memory_policy_survive(inference):
    context = render(visual_result(format="GIF", metadata={
        "vision_gif_frame_count": 8, "vision_gif_sample_indices": [0, 3, 7],
        "vision_gif_sent_frame_count": 0 if inference == "mock" else 3,
        "vision_animation_inference": inference,
    }))["chat_context"]
    assert "仅描述抽样可见变化" in context
    assert "Mock 没有真实动图理解" in context
    assert "GIF 内容不作为长期记忆候选" in context
    assert inference in context and "[0, 3, 7]" in context
