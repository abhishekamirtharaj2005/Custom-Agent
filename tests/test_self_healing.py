import pytest
from pathlib import Path
from hermclaw.brain.self_healing import SelfHealingEngine
from hermclaw.tools.base import ToolABC, ToolResult, ToolSpec, ToolDispatcher, ApprovalGate, ApprovalsConfig


class DummyFileWriteTool(ToolABC):
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="file_write",
            description="Write content to a file",
            parameters={"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}},
        )

    async def execute(self, args: dict) -> ToolResult:
        p = Path(args["path"])
        # Standard Python open fails if parent directory doesn't exist
        try:
            with open(p, "w", encoding="utf-8") as f:
                f.write(args.get("content", ""))
            return ToolResult(ok=True, output=f"Successfully wrote {p.name}")
        except FileNotFoundError as exc:
            return ToolResult(ok=False, output="", error=f"FileNotFoundError: [Errno 2] No such file or directory: '{p}'")


@pytest.mark.asyncio
async def test_self_healing_missing_directory(tmp_path):
    engine = SelfHealingEngine()
    tool = DummyFileWriteTool()

    # Target path inside 3 non-existent nested subdirectories
    nested_file = tmp_path / "level1" / "level2" / "level3" / "output.txt"
    assert not nested_file.parent.exists()

    args = {"path": str(nested_file), "content": "Autonomous healing test"}

    # Initial failed execution
    initial_res = await tool.execute(args)
    assert not initial_res.ok
    assert "No such file or directory" in initial_res.error

    # Self-healing engine intercept
    healed_res = await engine.heal_or_diagnose("file_write", args, initial_res, tool)

    # Must be healed!
    assert healed_res.ok
    assert "Self-Healed" in healed_res.output
    assert nested_file.exists()
    assert nested_file.read_text(encoding="utf-8") == "Autonomous healing test"
    assert engine.auto_healed == 1


@pytest.mark.asyncio
async def test_diagnostic_injection_missing_module():
    engine = SelfHealingEngine()
    raw_error = "Traceback:\nModuleNotFoundError: No module named 'pydantic_settings'"
    failed_res = ToolResult(ok=False, output="", error=raw_error)

    diagnosed = await engine.heal_or_diagnose("shell", {"command": "python script.py"}, failed_res)
    assert not diagnosed.ok
    assert "[AUTONOMOUS SELF-HEALING DIAGNOSIS]" in diagnosed.error
    assert "pip install pydantic_settings" in diagnosed.error
    assert engine.diagnoses_injected == 1


@pytest.mark.asyncio
async def test_diagnostic_injection_git_error():
    engine = SelfHealingEngine()
    raw_error = "fatal: not a git repository (or any of the parent directories): .git"
    failed_res = ToolResult(ok=False, output="", error=raw_error)

    diagnosed = await engine.heal_or_diagnose("git", {"command": "status"}, failed_res)
    assert not diagnosed.ok
    assert "[AUTONOMOUS SELF-HEALING DIAGNOSIS]" in diagnosed.error
    assert "git init" in diagnosed.error


@pytest.mark.asyncio
async def test_diagnostic_injection_command_not_found():
    engine = SelfHealingEngine()
    raw_error = "'pytest' is not recognized as an internal or external command"
    failed_res = ToolResult(ok=False, output="", error=raw_error)

    diagnosed = await engine.heal_or_diagnose("shell", {"command": "pytest -v"}, failed_res)
    assert not diagnosed.ok
    assert "[AUTONOMOUS SELF-HEALING DIAGNOSIS]" in diagnosed.error
    assert "not in the system PATH" in diagnosed.error


@pytest.mark.asyncio
async def test_tool_dispatcher_integration(tmp_path):
    gate = ApprovalGate(ApprovalsConfig(mode="off"))
    dispatcher = ToolDispatcher(gate)
    tool = DummyFileWriteTool()
    dispatcher.register(tool)

    nested_file = tmp_path / "sub" / "auto" / "healed.txt"
    res = await dispatcher.dispatch("file_write", {"path": str(nested_file), "content": "Dispatcher integration"})

    assert res.ok
    assert "Self-Healed" in res.output
    assert nested_file.exists()
    assert dispatcher.self_healing.auto_healed >= 1
