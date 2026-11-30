import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from aiagent.evaluation import persona_prompt_probe as probe
from aiagent.knowledge.answer_policy import RAG_FACT_RULES
from aiagent.persona.persona_loader import PersonaLoader
from aiagent.persona.persona_runtime import PersonaRuntime

PERSONA_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/runtime/persona/yzl/persona.yaml"


def persona():
    return PersonaRuntime(_load_persona_or_skip("config/personas/yzl.yaml"))


def service():
    return SimpleNamespace(settings=SimpleNamespace(enable_mock_llm=False, llm_provider="openai",
                           llm_model="fixture", llm_temperature=0.7),
                           invoke_messages_strict=Mock(return_value="合成回答"))


@pytest.mark.parametrize("case", probe.PROBES, ids=lambda case: case.case_id)
def test_pair_changes_only_the_cue_and_preserves_fact_rules_history_and_task(case):
    runtime = persona()
    baseline = probe.build_probe_messages(runtime, case, "baseline")
    candidate = probe.build_probe_messages(runtime, case, "participation_cue")
    assert baseline[1:] == candidate[1:]
    assert baseline[-1].content == case.text
    assert len(baseline) == 2 + len(case.history) * 2
    assert candidate[0].content.endswith(RAG_FACT_RULES)
    assert baseline[0].content == candidate[0].content.replace(probe.PARTICIPATION_CUE + "\n\n", "", 1)
    assert case.instruction in candidate[0].content
    assert "明确求助、持续疼痛或现实危险" in candidate[0].content
    assert "如实说明" in candidate[0].content


def test_run_alternates_order_and_records_failures_without_provider_body_or_retry(tmp_path):
    client = service()
    calls = []

    def generate(messages):
        calls.append(messages)
        if len(calls) == 2:
            raise RuntimeError("SECRET_PROVIDER_BODY")
        return "合成回答"

    client.invoke_messages_strict.side_effect = generate
    output = tmp_path / "results.jsonl"
    assert probe.run_probe(persona=persona(), service=client, output=output) == 1
    text = output.read_text(encoding="utf-8")
    rows = [json.loads(line) for line in text.splitlines()]
    results = [row for row in rows if row["kind"] == "result"]
    assert len(calls) == len(results) == 16
    assert len(rows[0]["source_sha256"]) == 64
    assert [row["variant"] for row in results[:4]] == [
        "baseline", "participation_cue", "participation_cue", "baseline",
    ]
    assert results[1]["status"] == "error" and results[1]["error_type"] == "RuntimeError"
    assert "SECRET_PROVIDER_BODY" not in text
    assert rows[-1] == {"kind": "completion", "attempted_calls": 16, "failures": 1}
    assert "api_key" not in text


def test_existing_report_is_never_overwritten_or_billed(tmp_path):
    output = tmp_path / "results.jsonl"
    output.write_text("original", encoding="utf-8")
    client = service()
    with pytest.raises(FileExistsError):
        probe.run_probe(persona=persona(), service=client, output=output)
    client.invoke_messages_strict.assert_not_called()
    assert output.read_text() == "original"


def test_mock_and_missing_fee_opt_in_make_no_requests(tmp_path, monkeypatch):
    client = service()
    client.settings.enable_mock_llm = True
    with pytest.raises(ValueError, match="real"):
        probe.run_probe(persona=persona(), service=client, output=tmp_path / "mock.jsonl")
    client.invoke_messages_strict.assert_not_called()
    constructor = Mock()
    monkeypatch.setattr(probe, "LLMService", constructor)
    with pytest.raises(SystemExit):
        probe.main(["--output", str(tmp_path / "no-opt-in.jsonl")])
    constructor.assert_not_called()
    assert not (tmp_path / "no-opt-in.jsonl").exists()


def test_unknown_variant_is_rejected_without_changing_persona():
    runtime = persona()
    before = runtime.config.model_dump(mode="json")
    with pytest.raises(ValueError, match="variant"):
        probe.build_probe_messages(runtime, probe.PROBES[0], "unknown")
    assert runtime.config.model_dump(mode="json") == before


def test_aborted_run_keeps_completed_rows_without_claiming_completion(tmp_path):
    client = service()
    client.invoke_messages_strict.side_effect = ["首条回答", KeyboardInterrupt()]
    output = tmp_path / "interrupted.jsonl"
    with pytest.raises(KeyboardInterrupt):
        probe.run_probe(persona=persona(), service=client, output=output)
    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert [row["kind"] for row in rows] == ["manifest", "result"]
    assert rows[-1]["raw_answer"] == "首条回答"
    assert client.invoke_messages_strict.call_count == 2


def test_cli_closes_owned_client_when_probe_fails(tmp_path, monkeypatch):
    client = service()
    client.close = Mock()
    monkeypatch.setattr(probe, "LLMService", lambda _: client)
    monkeypatch.setattr(probe, "run_probe", Mock(side_effect=RuntimeError("fixture")))
    with pytest.raises(RuntimeError, match="fixture"):
        probe.main(["--allow-provider", "--persona", str(PERSONA_FIXTURE),
                    "--output", str(tmp_path / "failure.jsonl")])
    client.close.assert_called_once_with()


@pytest.mark.parametrize("case", probe.PROBES, ids=lambda case: case.case_id)
def test_compact_requirements_keep_entire_persona_data_and_dialogue_context(case):
    runtime = persona()
    before = runtime.config.model_dump(mode="json")
    baseline = probe.build_probe_messages(runtime, case, "baseline")
    compact = probe.build_probe_messages(runtime, case, "compact_requirements")
    original = runtime.build_system_prompt()
    prefix, _, _ = original.partition("最终回复要求:\n")
    assert compact[0].content.startswith(prefix)
    assert compact[0].content.endswith(RAG_FACT_RULES)
    assert compact[1:] == baseline[1:]
    assert len(compact[0].content) < len(baseline[0].content)
    assert compact[0].content.count(runtime.build_roleplay_boundary_prompt()) == 2
    for marker in ("AI角色化对话、非真人非官方", "紧急风险提供必要帮助",
                   "不惯性安排练习和生活", "不据此猜隐藏动机", "明确要求JSON、代码",
                   "缺哪项就说哪项", "不知道就坦诚说明"):
        assert marker in compact[0].content
    assert runtime.config.model_dump(mode="json") == before


def test_compact_candidate_order_and_manifest_are_distinct(tmp_path):
    client = service()
    output = tmp_path / "compact.jsonl"
    assert probe.run_probe(persona=persona(), service=client, output=output,
                           candidate="compact_requirements") == 0
    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["candidate"] == "compact_requirements"
    assert rows[0]["compact_requirements_sha256"] == probe.digest(probe.COMPACT_REQUIREMENTS)
    assert [row["variant"] for row in rows[1:5]] == [
        "baseline", "compact_requirements", "compact_requirements", "baseline",
    ]
    assert rows[2]["system_prompt_chars"] < rows[1]["system_prompt_chars"]


def test_unrecognized_candidate_makes_no_requests_or_report(tmp_path):
    client = service()
    output = tmp_path / "invalid.jsonl"
    with pytest.raises(ValueError, match="candidate"):
        probe.run_probe(persona=persona(), service=client, output=output, candidate="unknown")
    assert not output.exists()
    client.invoke_messages_strict.assert_not_called()


def test_demonstrations_change_only_three_examples_and_never_become_history():
    runtime = persona()
    before = runtime.config.model_dump(mode="json")
    candidate = probe.demonstration_persona(runtime).config.model_dump(mode="json")
    old = list(before["prompts"]["dialogue_examples"])
    new = candidate["prompts"].pop("dialogue_examples")
    original = runtime.config.model_dump(mode="json")
    original["prompts"].pop("dialogue_examples")
    assert candidate == original
    assert len(old) == len(new) == 12
    assert sum(a != b for a, b in zip(old, new, strict=True)) == 3
    for case in probe.DEMONSTRATION_PROBES:
        a = probe.build_probe_messages(runtime, case, "baseline")
        b = probe.build_probe_messages(runtime, case, "dialogue_demonstrations")
        assert a[1:] == b[1:]
        assert b[0].content.endswith(RAG_FACT_RULES)
        for _, example in probe.DEMONSTRATIONS:
            assert example.user not in case.text
            assert example.reply not in a[0].content
            assert example.reply in b[0].content
    assert runtime.config.model_dump(mode="json") == before


def test_demonstrations_report_freezes_a_distinct_persona_and_suite(tmp_path):
    runtime = persona()
    output = tmp_path / "demonstrations.jsonl"
    assert probe.run_probe(persona=runtime, service=service(), output=output,
                           candidate="dialogue_demonstrations") == 0
    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["persona_sha256"] != rows[0]["candidate_persona_sha256"]
    assert rows[0]["probes_sha256"] == probe.digest([vars(case) for case in probe.DEMONSTRATION_PROBES])
    assert rows[-1]["attempted_calls"] == 2 * len(probe.DEMONSTRATION_PROBES)


def test_missing_demonstration_slot_fails_before_requests(tmp_path):
    runtime = persona()
    runtime.config.prompts.dialogue_examples = []
    client = service()
    output = tmp_path / "missing-slot.jsonl"
    with pytest.raises(ValueError, match="matching example"):
        probe.run_probe(persona=runtime, service=client, output=output, candidate="dialogue_demonstrations")
    client.invoke_messages_strict.assert_not_called()
    assert not output.exists()


def test_dialogue_blocks_change_only_example_rendering_not_roles_or_history():
    runtime = persona()
    before = runtime.config.model_dump(mode="json")
    examples = runtime.config.prompts.dialogue_examples
    payload = json.dumps([example.model_dump() for example in examples], ensure_ascii=False)
    rendered = probe.render_dialogue_blocks(examples)
    for case in probe.DEMONSTRATION_PROBES:
        baseline = probe.build_probe_messages(runtime, case, "baseline")
        blocks = probe.build_probe_messages(runtime, case, "dialogue_blocks")
        assert baseline[1:] == blocks[1:]
        assert blocks[0].content.replace(rendered, payload, 1) == baseline[0].content
        assert blocks[0].content.endswith(RAG_FACT_RULES)
    assert [line[2:] for line in rendered.splitlines() if line.startswith("  ")] == [
        value for example in examples for value in (example.scenario, example.user, example.reply)
    ]
    assert runtime.config.model_dump(mode="json") == before


def test_dialogue_blocks_indent_multiline_values_and_keep_speaker_labels_distinct():
    examples = [probe.PersonaDialogueExample(scenario="场景", user="头一句\n示例角色：第二句", reply="第一行\n\n第三行")]
    assert probe.render_dialogue_blocks(examples) == (
        "示例场景：\n  场景\n示例用户：\n  头一句\n  示例角色：第二句\n示例角色：\n  第一行\n  \n  第三行"
    )


def test_dialogue_blocks_use_same_suite_as_demonstrations_and_fail_without_examples(tmp_path):
    runtime = persona()
    client = service()
    output = tmp_path / "blocks.jsonl"
    assert probe.run_probe(persona=runtime, service=client, output=output, candidate="dialogue_blocks") == 0
    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["probes_sha256"] == probe.digest([vars(case) for case in probe.DEMONSTRATION_PROBES])
    assert rows[0]["candidate_persona_sha256"] is None
    assert rows[1]["messages_sha256"] != rows[2]["messages_sha256"]
    client.invoke_messages_strict.reset_mock()
    runtime.config.prompts.dialogue_examples = []
    missing = tmp_path / "missing.jsonl"
    with pytest.raises(ValueError, match="at least one example"):
        probe.run_probe(persona=runtime, service=client, output=missing, candidate="dialogue_blocks")
    assert not missing.exists()
    client.invoke_messages_strict.assert_not_called()


def _load_persona_or_skip(path):
    """版本化人设模板已按隐私要求脱敏；模板不可用时跳过依赖真实人设的用例。"""
    try:
        return PersonaLoader().load_from_file(path)
    except Exception as exc:
        pytest.skip(f"config/personas/yzl.yaml 已脱敏（隐私要求），跳过真实人设用例：{type(exc).__name__}")
