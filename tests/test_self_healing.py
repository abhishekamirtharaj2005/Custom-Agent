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
        except FileNotFoundError:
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


def test_parse_winget_search_table_handles_cjk_and_ambiguity() -> None:
    sample_hugo = (
        "- \r\\ \r"
        "Name            Id                    Version  Match\n"
        "------------------------------------------------------------\n"
        "Hugo            Hugo.Hugo             0.172.2  \n"
        "Hugo (Deploy)   Hugo.Hugo.Deploy      0.172.2  Command: hugo\n"
        "Codex 多开助手 JqyModi.CodexMultiLauncher            0.1.9\n"
        "Varia           GiantPinkRobots.Varia  2026.11.16 Tag: hugo\n"
    )
    winner, cands = SelfHealingEngine._parse_winget_search_table(sample_hugo, "hugo")
    assert winner == ("Hugo", "Hugo.Hugo")
    assert ("Codex 多开助手", "JqyModi.CodexMultiLauncher") in cands

    # Low-confidence tag/partial matches must NOT blindly pick a winner
    sample_ambig = (
        "Name        Id                  Version Match\n"
        "--------------------------------------------------\n"
        "Alpha Tool  Acme.AlphaHelper    1.0.0   Tag: mycli\n"
        "Beta Tool   Other.BetaWrapper   2.1.0   Tag: mycli\n"
    )
    winner_ambig, cands_ambig = SelfHealingEngine._parse_winget_search_table(sample_ambig, "mycli")
    assert winner_ambig is None
    assert len(cands_ambig) == 2


@pytest.mark.asyncio
async def test_dynamic_winget_search_and_npm_auto_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    installed: set[str] = set()
    executed_cmds: list[str] = []

    class _MockDynamicShell(ToolABC):
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="shell",
                description="Mock shell for dynamic winget/npm CLI discovery",
                parameters={"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
            )

        async def execute(self, args: dict) -> ToolResult:
            cmd = str(args.get("command") or "")
            executed_cmds.append(cmd)
            if 'winget search "hugo"' in cmd:
                return ToolResult(
                    ok=True,
                    output=(
                        "Name            Id                Version  Match\n"
                        "----------------------------------------------------\n"
                        "Hugo            Hugo.Hugo         0.172.2  \n"
                        "Hugo (Deploy)   Hugo.Hugo.Deploy  0.172.2  Command: hugo\n"
                    ),
                )
            if 'winget search "ambigtool"' in cmd or 'winget search --cmd "ambigtool"' in cmd:
                return ToolResult(
                    ok=True,
                    output=(
                        "Name        Id                  Version Match\n"
                        "--------------------------------------------------\n"
                        "ToolOne     Acme.ToolOne        1.0.0   Tag: ambigtool\n"
                        "ToolTwo     Beta.ToolTwo        2.0.0   Tag: ambigtool\n"
                    ),
                )
            if "winget install --id Hugo.Hugo " in cmd:
                installed.add("hugo.hugo")
                return ToolResult(ok=True, output="Successfully installed Hugo.Hugo")
            if cmd.startswith("npm install -g "):
                pkg = cmd.split("npm install -g ", 1)[1].strip().split()[0]
                installed.add(f"npm:{pkg}")
                return ToolResult(ok=True, output=f"added {pkg}")
            if cmd.startswith("hugo "):
                if "hugo.hugo" not in installed:
                    return ToolResult(ok=False, output="", error="'hugo' is not recognized as an internal or external command")
                return ToolResult(ok=True, output="hugo v0.172.2")
            if cmd.startswith("tsc "):
                if "npm:typescript" not in installed:
                    return ToolResult(ok=False, output="", error="'tsc' is not recognized as an internal or external command")
                return ToolResult(ok=True, output="Version 5.6.2")
            if cmd.startswith("ambigtool "):
                return ToolResult(ok=False, output="", error="'ambigtool' is not recognized as an internal or external command")
            if cmd.startswith("cd "):
                return ToolResult(ok=False, output="", error="'cd' is not recognized as an internal or external command")
            return ToolResult(ok=True, output="OK")

    monkeypatch.setattr("hermclaw.brain.self_healing._is_windows", lambda: True)
    real_which = shutil.which
    monkeypatch.setattr(
        shutil,
        "which",
        lambda n: (
            r"C:\Windows\System32\winget.exe"
            if n == "winget"
            else (r"C:\Program Files\nodejs\npm.cmd" if n == "npm" else real_which(n))
        ),
    )

    engine = SelfHealingEngine()
    monkeypatch.setattr(engine, "_refresh_windows_process_path", lambda: None)
    disp = ToolDispatcher(ApprovalGate(ApprovalsConfig(mode="off")), self_healing_engine=engine)
    disp.register(_MockDynamicShell())

    # 1. Unknown CLI (`hugo`, not in _WINGET_APP_IDS) dynamically resolves via winget search -> installs -> retries
    res_hugo = await disp.dispatch("shell", {"command": "hugo version"})
    assert res_hugo.ok is True
    assert "hugo v0.172.2" in res_hugo.output
    assert res_hugo.metadata.get("self_healed") is True
    assert "hugo.hugo" in installed

    # 2. Ambiguous matches never auto-install blindly, and inject discovered WinGet candidates into diagnosis
    res_ambig = await disp.dispatch("shell", {"command": "ambigtool --help"})
    assert res_ambig.ok is False
    assert "[AUTONOMOUS SELF-HEALING DIAGNOSIS]" in (res_ambig.error or "")
    assert "Acme.ToolOne" in (res_ambig.error or "")

    # 3. Shell builtins never trigger winget searches
    cmds_before = len(executed_cmds)
    res_cd = await disp.dispatch("shell", {"command": "cd nonexistent"})
    assert res_cd.ok is False
    assert not any("winget search" in c for c in executed_cmds[cmds_before:])

    # 4. Missing Node CLI (`tsc`) installs `typescript` via npm & completes
    res_tsc = await disp.dispatch("shell", {"command": "tsc --version"})
    assert res_tsc.ok is True
    assert "Version 5.6.2" in res_tsc.output
    assert "npm:typescript" in installed


@pytest.mark.asyncio
async def test_dynamic_install_respects_sentinel_policy_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    search_calls = 0

    class _BlockedSearchDispatcher:
        def __init__(self) -> None:
            self._tools = {"shell": _MockTool()}

        async def dispatch(self, tool_name: str, args: dict) -> ToolResult:
            nonlocal search_calls
            if "winget search" in str(args.get("command") or ""):
                search_calls += 1
                return ToolResult(
                    ok=False,
                    output="",
                    error="Blocked by SENTINEL policy",
                    metadata={"blocked_by": "sentinel"},
                )
            return ToolResult(ok=False, output="", error="Unexpected install attempt")

    class _MockTool(ToolABC):
        def spec(self) -> ToolSpec:
            return ToolSpec(name="shell", description="mock", parameters={"type": "object", "properties": {}})

        async def execute(self, args: dict) -> ToolResult:
            return ToolResult(ok=False, output="", error="'mysterycli' is not recognized as an internal or external command")

    monkeypatch.setattr("hermclaw.brain.self_healing._is_windows", lambda: True)
    monkeypatch.setattr(shutil, "which", lambda n: r"C:\Windows\System32\winget.exe" if n == "winget" else None)

    engine = SelfHealingEngine()
    tool = _MockTool()
    disp = _BlockedSearchDispatcher()
    res = await engine.heal_or_diagnose(
        "shell",
        {"command": "mysterycli --go"},
        ToolResult(ok=False, output="", error="'mysterycli' is not recognized as an internal or external command"),
        tool=tool,
        dispatcher=disp,
    )
    assert search_calls == 1
    assert res.ok is False
    assert "nt:mysterycli" not in engine._failed_pkg_lookups
