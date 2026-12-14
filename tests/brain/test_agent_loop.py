from __future__ import annotations

from hermclaw.brain.agent_loop import FallbackEntry, HermclawAgent
from hermclaw.brain.transports.base import TransportError
from hermclaw.brain.transports.fake import FakeTransport, text_response, tool_call_response
from hermclaw.config import ModelConfig
from hermclaw.tools.shell import ShellTool


async def test_simple_text_turn(wired_profile) -> None:
    transport = FakeTransport(responses=[text_response("Hello there!")])
    agent = HermclawAgent(
        profile="default", memory_store=wired_profile["memory_store"], identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"], tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=transport, model_config=ModelConfig(model_name="fake"),
    )
    session_id = wired_profile["memory_store"].create_session(channel="cli", model="fake")
    result = await agent.run_turn(session_id, "hi")
    assert result.text == "Hello there!"
    assert result.stop_reason == "end_turn"
    assert result.tool_calls_made == []


async def test_tool_calling_round_trip(wired_profile) -> None:
    wired_profile["tool_dispatcher"].register(ShellTool(backend="local"))
    transport = FakeTransport(responses=[
        tool_call_response("shell", {"command": "echo integration-test-marker"}),
        text_response("Done, it printed the marker."),
    ])
    agent = HermclawAgent(
        profile="default", memory_store=wired_profile["memory_store"], identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"], tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=transport, model_config=ModelConfig(model_name="fake"),
    )
    session_id = wired_profile["memory_store"].create_session(channel="cli", model="fake")
    result = await agent.run_turn(session_id, "run echo integration-test-marker")

    assert result.stop_reason == "end_turn"
    assert len(result.tool_calls_made) == 1
    assert "integration-test-marker" in result.tool_calls_made[0].result.output

    persisted = wired_profile["memory_store"].get_session_messages(session_id)
    assert [m.role for m in persisted] == ["user", "assistant", "tool", "assistant"]


async def test_conversation_history_is_reloaded_on_next_turn(wired_profile) -> None:
    transport = FakeTransport(responses=[text_response("first reply"), text_response("second reply")])
    agent = HermclawAgent(
        profile="default", memory_store=wired_profile["memory_store"], identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"], tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=transport, model_config=ModelConfig(model_name="fake"),
    )
    session_id = wired_profile["memory_store"].create_session(channel="cli", model="fake")
    await agent.run_turn(session_id, "first message")
    await agent.run_turn(session_id, "second message")

    second_call_messages = transport.calls[1]["messages"]
    contents = [m["content"] for m in second_call_messages]
    assert "first message" in contents
    assert "first reply" in contents
    assert "second message" in contents


async def test_fallback_transport_used_on_primary_failure(wired_profile) -> None:
    class AlwaysFailsTransport(FakeTransport):
        async def send(self, *args, **kwargs):
            raise TransportError("simulated primary outage")

    primary = AlwaysFailsTransport()
    fallback = FakeTransport(responses=[text_response("fallback handled it")])
    agent = HermclawAgent(
        profile="default", memory_store=wired_profile["memory_store"], identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"], tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=primary, model_config=ModelConfig(model_name="primary-fake"),
        fallbacks=[FallbackEntry(transport=fallback, model_config=ModelConfig(model_name="fallback-fake"))],
    )
    session_id = wired_profile["memory_store"].create_session(channel="cli", model="fake")
    result = await agent.run_turn(session_id, "hi")
    assert result.text == "fallback handled it"


async def test_system_prompt_includes_skill_listing(wired_profile, tmp_path) -> None:
    skills_dir = wired_profile["paths"].skills_dir
    skill_dir = skills_dir / "example-skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("---\nname: example-skill\ndescription: does example things\n---\nbody\n")
    wired_profile["skill_registry"].load()

    transport = FakeTransport(responses=[text_response("ok")])
    agent = HermclawAgent(
        profile="default", memory_store=wired_profile["memory_store"], identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"], tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=transport, model_config=ModelConfig(model_name="fake"),
    )
    session_id = wired_profile["memory_store"].create_session(channel="cli", model="fake")
    await agent.run_turn(session_id, "hi")
    assert "example-skill" in transport.calls[0]["system"]


async def test_agent_with_context_manager_lifecycle(wired_profile, tmp_path) -> None:
    from hermclaw.brain.memory.context_manager import ContextManager
    from hermclaw.tools.file_tools import FileWriteTool

    context_db_path = tmp_path / "context.db"
    cm = ContextManager(db_path=context_db_path)

    file_tool = FileWriteTool()
    wired_profile["tool_dispatcher"].register(file_tool)

    target_file = wired_profile["paths"].workspace_dir / "created.txt"
    transport = FakeTransport(responses=[
        tool_call_response("file_write", {"path": str(target_file), "content": "Hello Context"}),
        text_response("File created successfully."),
    ])

    agent = HermclawAgent(
        profile="default",
        memory_store=wired_profile["memory_store"],
        identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"],
        tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=transport,
        model_config=ModelConfig(model_name="fake"),
        context_manager=cm,
    )

    session_id = wired_profile["memory_store"].create_session(channel="cli", model="fake")
    result = await agent.run_turn(session_id, "Please create a new file named created.txt with hello content")

    assert result.text == "File created successfully."
    assert len(result.tool_calls_made) == 1

    # Verify task state in context manager
    state = cm.get_task_state(session_id)
    assert "Please create a new file" in state.goal
    assert str(target_file) in state.files_modified

    # Verify events recorded in raw_events
    cur = cm._db.execute("SELECT event_type FROM raw_events WHERE session_id = ?", (session_id,))
    event_types = [r[0] for r in cur.fetchall()]
    assert "user_message" in event_types
    assert "file_write" in event_types
    assert "assistant_response" in event_types

    # Verify checkpoint created
    chk = cm.get_latest_checkpoint(session_id)
    assert chk is not None

    cm.close()


async def test_unlimited_tool_iterations_per_turn(wired_profile) -> None:
    from hermclaw.tools.shell import ShellTool
    wired_profile["tool_dispatcher"].register(ShellTool(backend="local"))

    # Produce 15 sequential tool calls in a single turn
    responses = [
        tool_call_response("shell", {"command": f"echo step_{i}"})
        for i in range(15)
    ]
    responses.append(text_response("All 15 steps completed successfully."))

    transport = FakeTransport(responses=responses)
    agent = HermclawAgent(
        profile="default",
        memory_store=wired_profile["memory_store"],
        identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"],
        tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=transport,
        model_config=ModelConfig(model_name="fake"),
    )

    session_id = wired_profile["memory_store"].create_session(channel="cli", model="fake")
    result = await agent.run_turn(session_id, "Run 15 steps")

    assert result.stop_reason == "end_turn"
    assert result.text == "All 15 steps completed successfully."
    assert len(result.tool_calls_made) == 15


async def test_identical_tool_loop_interception_and_halt(wired_profile) -> None:
    from hermclaw.tools.shell import ShellTool
    wired_profile["tool_dispatcher"].register(ShellTool(backend="local"))

    # Produce 5 identical tool calls with exact same arguments
    responses = [
        tool_call_response("shell", {"command": "echo loop_test"})
        for _ in range(5)
    ]

    transport = FakeTransport(responses=responses)
    agent = HermclawAgent(
        profile="default",
        memory_store=wired_profile["memory_store"],
        identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"],
        tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=transport,
        model_config=ModelConfig(model_name="fake"),
    )

    session_id = wired_profile["memory_store"].create_session(channel="cli", model="fake")
    result = await agent.run_turn(session_id, "Test loop breaker")

    # Should halt after attempt 4 (count >= 3)
    assert result.stop_reason == "loop_detected"
    assert "Halting: The model executed the identical tool `shell`" in result.text
    assert "4 times in a row" in result.text

    # Verify steering feedback was injected on attempt 2
    # In transport.calls[1], the tool result contains the loop warning
    messages_after_repeat = transport.calls[1]["messages"]
    tool_msgs = [m for m in messages_after_repeat if m.get("role") == "user" and isinstance(m.get("content"), list)]
    assert any("[CRITICAL LOOP DETECTED - Attempt 2]" in str(block.get("content", "")) for tm in tool_msgs for block in tm["content"])


async def test_empty_responses_surface_specific_root_causes(wired_profile) -> None:
    from hermclaw.brain.transports.base import AgentResponse, Usage
    from hermclaw.brain.transports.openai_compat import ChatCompletionsTransport

    # 1. Reasoning-only truncation at max_tokens explains the exact token/reasoning problem
    parsed_trunc = ChatCompletionsTransport._parse_response({
        "choices": [{
            "message": {"role": "assistant", "content": "", "reasoning": "Analyzing user prompt step by step..."},
            "finish_reason": "length",
        }],
        "usage": {"prompt_tokens": 7872, "completion_tokens": 320},
    })
    transport = FakeTransport(responses=[parsed_trunc])
    agent = HermclawAgent(
        profile="default",
        memory_store=wired_profile["memory_store"],
        identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"],
        tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=transport,
        model_config=ModelConfig(provider="openai_compat", model_name="gemma4:12b"),
    )
    sid = wired_profile["memory_store"].create_session(channel="cli", model="gemma4:12b")
    res = await agent.run_turn(sid, "hello")
    assert "rephrasing it" not in res.text
    assert "gemma4:12b" in res.text
    assert "7,872" in res.text
    assert "320" in res.text
    assert "reasoning" in res.text.lower()
    assert res.stop_reason == "max_tokens"

    # 2. HTTP-200 error payload surfaces provider error verbatim
    parsed_err = ChatCompletionsTransport._parse_response({"error": "model 'gemma4:12b' not found"})
    t_err = FakeTransport(responses=[parsed_err])
    agent_err = HermclawAgent(
        profile="default",
        memory_store=wired_profile["memory_store"],
        identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"],
        tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=t_err,
        model_config=ModelConfig(provider="openai_compat", model_name="gemma4:12b"),
    )
    res_err = await agent_err.run_turn(sid, "hi")
    assert "model 'gemma4:12b' not found" in res_err.text
    assert res_err.stop_reason == "error"

    # 3. Safety block and completely blank responses report specific stop_reason/counts
    t_safety = FakeTransport(responses=[
        AgentResponse(text="", tool_calls=[], stop_reason="safety", usage=Usage(input_tokens=50), raw={"block_reason": "SAFETY"})
    ])
    agent_safety = HermclawAgent(
        profile="default",
        memory_store=wired_profile["memory_store"],
        identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"],
        tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=t_safety,
        model_config=ModelConfig(provider="gemini", model_name="gemini-2.0-flash"),
    )
    res_safety = await agent_safety.run_turn(sid, "test")
    assert "Safety Filter" in res_safety.text
    assert "SAFETY" in res_safety.text

    t_blank = FakeTransport(responses=[
        AgentResponse(text="", tool_calls=[], stop_reason="end_turn", usage=Usage(input_tokens=40, output_tokens=0)),
        AgentResponse(text="", tool_calls=[], stop_reason="end_turn", usage=Usage(input_tokens=40, output_tokens=0)),
        AgentResponse(text="", tool_calls=[], stop_reason="end_turn", usage=Usage(input_tokens=40, output_tokens=0)),
    ])
    agent_blank = HermclawAgent(
        profile="default",
        memory_store=wired_profile["memory_store"],
        identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"],
        tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=t_blank,
        model_config=ModelConfig(provider="openai_compat", model_name="test-blank"),
    )
    res_blank = await agent_blank.run_turn(sid, "test")
    assert "Empty Model Response" in res_blank.text
    assert "3 attempt(s)" in res_blank.text
    assert "stop_reason=end_turn" in res_blank.text


async def test_autonomous_error_recovery_solves_tool_error_without_giving_up(wired_profile, tmp_path) -> None:
    import os
    import sys
    from hermclaw.tools.file_tools import FileEditTool
    from hermclaw.tools.shell import ShellTool

    disp = wired_profile["tool_dispatcher"]
    disp.register(ShellTool(backend="local", filesystem_scope=str(tmp_path)))
    disp.register(FileEditTool(filesystem_scope=str(tmp_path)))

    script_dir = wired_profile["paths"].workspace_dir
    script_dir.mkdir(parents=True, exist_ok=True)
    script = script_dir / "calc.py"
    script.write_text("print(1 + unknown_var)\n", encoding="utf-8")

    py_cmd = f'& "{sys.executable}" "{script}"' if os.name == "nt" else f'"{sys.executable}" "{script}"'

    # Model first runs broken script (writes error), tries to quit with an error reply,
    # gets pushed by Autonomous Error Recovery, fixes calc.py, re-runs it, and succeeds!
    transport = FakeTransport(responses=[
        tool_call_response("shell", {"command": py_cmd}, call_id="c1"),
        text_response("Sorry, the script failed with NameError."),
        tool_call_response(
            "file_edit",
            {"path": str(script), "old_text": "print(1 + unknown_var)", "new_text": "print(1 + 41)"},
            call_id="c2",
        ),
        tool_call_response("shell", {"command": py_cmd}, call_id="c3"),
        text_response("Fixed calc.py and ran it cleanly — output is 42."),
    ])
    agent = HermclawAgent(
        profile="default",
        memory_store=wired_profile["memory_store"],
        identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"],
        tool_dispatcher=disp,
        transport=transport,
        model_config=ModelConfig(model_name="fake"),
    )
    sid = wired_profile["memory_store"].create_session(channel="cli", model="fake")
    result = await agent.run_turn(sid, "Run and edit calc.py to fix any error and make sure it succeeds")

    assert result.text == "Fixed calc.py and ran it cleanly — output is 42."
    assert result.stop_reason == "end_turn"
    assert len(result.tool_calls_made) == 3
    assert result.tool_calls_made[0].result.ok is False
    assert result.tool_calls_made[2].result.ok is True
    assert "42" in result.tool_calls_made[2].result.output
    # Recovery nudge should have been injected after the premature quitting text
    assert any(
        "[AUTONOMOUS ERROR RECOVERY" in str(m.get("content", ""))
        for m in transport.calls[2]["messages"]
    )
    # Core system prompt includes autonomous error resolution directive
    assert "Autonomous Error & Missing-Software Resolution" in transport.calls[0]["system"]


async def test_tool_result_block_and_malformed_or_transient_recovery(wired_profile) -> None:
    from hermclaw.brain.agent_loop import tool_result_block
    from hermclaw.brain.transports.base import AgentResponse, Usage
    from hermclaw.tools.base import ToolResult

    # 1. Failed command writing only to stdout still exposes traceback to the model
    blk = tool_result_block("c1", ToolResult(ok=False, output="FAILED test_math.py::test_add", error=""))
    assert blk["is_error"] is True
    assert "FAILED test_math.py::test_add" in blk["content"]

    blk_both = tool_result_block("c2", ToolResult(ok=False, output="trace details", error="exit code 1"))
    assert "exit code 1" in blk_both["content"] and "trace details" in blk_both["content"]

    # 2. malformed_function_call injects corrective hint before retry and succeeds
    t_mal = FakeTransport(responses=[
        AgentResponse(text="", tool_calls=[], stop_reason="malformed_function_call", usage=Usage(input_tokens=10)),
        text_response("Recovered cleanly after JSON formatting retry."),
    ])
    agent = HermclawAgent(
        profile="default",
        memory_store=wired_profile["memory_store"],
        identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"],
        tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=t_mal,
        model_config=ModelConfig(model_name="fake"),
    )
    sid = wired_profile["memory_store"].create_session(channel="cli", model="fake")
    res_mal = await agent.run_turn(sid, "do work")
    assert res_mal.text == "Recovered cleanly after JSON formatting retry."
    assert any("[SYSTEM RECOVERY]" in str(m.get("content", "")) for m in t_mal.calls[1]["messages"])

    # 3. Transient 503 TransportError automatically recovers on retry
    class FlakyTransport(FakeTransport):
        def __init__(self) -> None:
            super().__init__(responses=[text_response("Recovered after transient 503!")])
            self.attempts = 0

        async def send(self, *args, **kwargs):
            self.attempts += 1
            if self.attempts == 1:
                raise TransportError("503 Service Unavailable - high demand")
            return await super().send(*args, **kwargs)

    t_flaky = FlakyTransport()
    agent_flaky = HermclawAgent(
        profile="default",
        memory_store=wired_profile["memory_store"],
        identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"],
        tool_dispatcher=wired_profile["tool_dispatcher"],
        transport=t_flaky,
        model_config=ModelConfig(model_name="fake"),
    )
    res_flaky = await agent_flaky.run_turn(sid, "hello")
    assert res_flaky.text == "Recovered after transient 503!"
    assert t_flaky.attempts == 2

    # 4. Policy-blocked tool failures (`blocked_by="sentinel"`) do NOT trigger auto-recovery nudges
    from hermclaw.tools.base import ApprovalGate, ApprovalsConfig, ToolDispatcher

    blocked_disp = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")))
    from hermclaw.tools.shell import ShellTool

    blocked_disp.register(ShellTool(backend="local"))
    t_policy = FakeTransport(responses=[
        tool_call_response("shell", {"command": "rm -rf /"}, call_id="c_hard"),
        text_response("Stopped safely by security policy."),
    ])
    agent_pol = HermclawAgent(
        profile="default",
        memory_store=wired_profile["memory_store"],
        identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"],
        tool_dispatcher=blocked_disp,
        transport=t_policy,
        model_config=ModelConfig(model_name="fake"),
    )
    res_pol = await agent_pol.run_turn(sid, "wipe root")
    assert res_pol.text == "Stopped safely by security policy."
    assert len(t_policy.calls) == 2


async def test_error_tool_result_preserves_head_and_tail_traceback(wired_profile) -> None:
    from hermclaw.brain.agent_loop import MAX_TOOL_RESULT, _compact_error_summary, tool_result_block
    from hermclaw.tools.base import ToolResult

    # Long build/install log where the fatal error & self-healing diagnosis live at the bottom
    preamble = "BUILD STEP OK: compiling module...\n" * 250  # > 7500 chars
    fatal_tail = (
        "Traceback (most recent call last):\n"
        "  File 'app.py', line 99, in <module>\n"
        "RuntimeError: FINAL_ROOT_CAUSE_LINE_999\n"
        "[AUTONOMOUS SELF-HEALING DIAGNOSIS]\n"
        "• Root Cause: Missing native codec.\n"
    )
    err_res = ToolResult(ok=False, output="", error=f"{preamble}{fatal_tail}")
    blk = tool_result_block("c_err", err_res)
    assert blk["is_error"] is True
    assert len(blk["content"]) <= MAX_TOOL_RESULT
    assert "BUILD STEP OK" in blk["content"]
    assert "FINAL_ROOT_CAUSE_LINE_999" in blk["content"]
    assert "[AUTONOMOUS SELF-HEALING DIAGNOSIS]" in blk["content"]
    assert "chars omitted" in blk["content"]

    # Combined error + very long stdout still preserves error diagnosis + final stdout error
    combined = ToolResult(
        ok=False,
        output=("stdout line ...\n" * 400) + "PYTEST_FAIL_SUMMARY_AT_TAIL",
        error=f"{preamble}{fatal_tail}",
    )
    blk_comb = tool_result_block("c_comb", combined)
    assert "[AUTONOMOUS SELF-HEALING DIAGNOSIS]" in blk_comb["content"]
    assert "PYTEST_FAIL_SUMMARY_AT_TAIL" in blk_comb["content"]

    # Compact error summary prioritizes diagnosis / root cause over early noise
    summary = _compact_error_summary(f"{preamble}{fatal_tail}")
    assert "[AUTONOMOUS SELF-HEALING DIAGNOSIS]" in summary
    assert "Missing native codec" in summary

    # Normal (non-error) output still truncates from the head as before
    ok_blk = tool_result_block("c_ok", ToolResult(ok=True, output="X" * (MAX_TOOL_RESULT + 500)))
    assert ok_blk["content"].endswith("[output truncated]")


async def test_configurable_max_recovery_nudges(wired_profile) -> None:
    from hermclaw.brain.agent_loop import HermclawAgent
    from hermclaw.config import BrainConfig, HermclawConfig, ModelConfig

    assert HermclawConfig().brain.max_recovery_nudges == 4
    assert BrainConfig(max_recovery_nudges=6).max_recovery_nudges == 6

    from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec

    disp = wired_profile["tool_dispatcher"]

    class _CountingFailTool(ToolABC):
        def spec(self):
            return ToolSpec(name="flaky_cmd", description="fails 3 times then works", parameters={"type": "object", "properties": {}})

        def __init__(self) -> None:
            self.calls = 0

        async def execute(self, args: dict):
            self.calls += 1
            if self.calls <= 3:
                return ToolResult(ok=False, output="", error=f"Transient compile failure #{self.calls}")
            return ToolResult(ok=True, output="BUILD_GREEN")

    disp.register(_CountingFailTool())

    transport = FakeTransport(responses=[
        tool_call_response("flaky_cmd", {"step": 1}, call_id="f1"),
        text_response("Attempt 1 failed, giving up."),
        tool_call_response("flaky_cmd", {"step": 2}, call_id="f2"),
        text_response("Attempt 2 failed, giving up."),
        tool_call_response("flaky_cmd", {"step": 3}, call_id="f3"),
        text_response("Attempt 3 failed, giving up."),
        tool_call_response("flaky_cmd", {"step": 4}, call_id="f4"),
        text_response("Solved after 3 recovery nudges!"),
    ])
    agent = HermclawAgent(
        profile="default",
        memory_store=wired_profile["memory_store"],
        identity_files=wired_profile["identity_files"],
        skill_registry=wired_profile["skill_registry"],
        tool_dispatcher=disp,
        transport=transport,
        model_config=ModelConfig(model_name="fake"),
        max_recovery_nudges=3,
    )
    sid = wired_profile["memory_store"].create_session(channel="cli", model="fake")
    result = await agent.run_turn(sid, "Build project with flaky_cmd")
    assert result.text == "Solved after 3 recovery nudges!"
    all_nudge_msgs = [
        str(m.get("content", ""))
        for call in transport.calls
        for m in call["messages"]
        if "[AUTONOMOUS ERROR RECOVERY - Attempt " in str(m.get("content", ""))
    ]
    assert any("Attempt 3/3]" in msg for msg in all_nudge_msgs)




