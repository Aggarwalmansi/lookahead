"""Day 2 acceptance: hooks install / uninstall (byte-identical) / status."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lookahead.clock import VirtualClock
from lookahead.ingest.claude_code_hooks import (
    HOOK_EVENTS,
    HooksError,
    hook_command,
    install,
    settings_path,
    status,
    uninstall,
)

ODD = b'{\n    "model": "opus",\n  "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "my-own-hook"}]}]},\n\t"env": {"A": "1"}\n}'  # noqa: E501


@pytest.fixture
def env(tmp_path: Path) -> dict[str, Path]:
    return {"home": tmp_path / "lookahead", "settings": tmp_path / "claude" / "settings.json"}


def hooks_of(path: Path) -> dict:
    return json.loads(path.read_text())["hooks"]


def ours(groups: list[dict]) -> int:
    return sum(
        1 for g in groups for h in g.get("hooks", []) if "hook_entry" in h.get("command", "")
    )


def test_install_into_missing_file_and_uninstall(env: dict[str, Path]) -> None:
    clock = VirtualClock(wall_origin=1_700_000_000.0)
    res = install(env["settings"], env["home"], clock=clock)
    assert res.changed
    hooks = hooks_of(env["settings"])
    assert set(hooks) == set(HOOK_EVENTS)
    for event in HOOK_EVENTS:
        (group,) = hooks[event]
        assert "matcher" not in group  # omitted matcher = every occurrence
        (h,) = group["hooks"]
        assert h["type"] == "command"
        assert h["timeout"] == 5
        assert h["command"] == hook_command(event)
    st = status(env["settings"], env["home"])
    assert st.installed
    assert st.events == sorted(HOOK_EVENTS)
    assert st.backup is not None
    u = uninstall(env["settings"], env["home"])
    assert u.changed
    assert u.restored_exactly
    assert not env["settings"].exists()  # did not exist before: still does not
    assert not status(env["settings"], env["home"]).installed


def test_uninstall_is_byte_identical(env: dict[str, Path]) -> None:
    env["settings"].parent.mkdir(parents=True)
    env["settings"].write_bytes(ODD)
    install(env["settings"], env["home"], clock=VirtualClock())
    data = json.loads(env["settings"].read_text())
    assert data["model"] == "opus"
    assert data["env"] == {"A": "1"}
    pre = data["hooks"]["PreToolUse"]
    assert pre[0] == {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-own-hook"}]}
    assert ours(pre) == 1
    uninstall(env["settings"], env["home"])
    assert env["settings"].read_bytes() == ODD


def test_install_is_idempotent(env: dict[str, Path]) -> None:
    install(env["settings"], env["home"], clock=VirtualClock())
    first = env["settings"].read_bytes()
    again = install(env["settings"], env["home"], clock=VirtualClock())
    assert not again.changed
    assert env["settings"].read_bytes() == first
    assert all(ours(g) == 1 for g in hooks_of(env["settings"]).values())


def test_dry_run_changes_nothing(env: dict[str, Path]) -> None:
    env["settings"].parent.mkdir(parents=True)
    env["settings"].write_bytes(ODD)
    res = install(env["settings"], env["home"], dry_run=True)
    assert res.changed
    assert "hook_entry" in res.diff
    assert res.diff.startswith("---")
    assert env["settings"].read_bytes() == ODD
    assert not (env["home"] / "hooks").exists()
    install(env["settings"], env["home"], clock=VirtualClock())
    res = uninstall(env["settings"], env["home"], dry_run=True)
    assert res.changed
    assert "hook_entry" in res.diff
    assert status(env["settings"], env["home"]).installed


def test_uninstall_after_user_edit_keeps_their_change(env: dict[str, Path]) -> None:
    env["settings"].parent.mkdir(parents=True)
    env["settings"].write_bytes(ODD)
    install(env["settings"], env["home"], clock=VirtualClock())
    data = json.loads(env["settings"].read_text())
    data["theme"] = "dark"
    env["settings"].write_text(json.dumps(data))
    res = uninstall(env["settings"], env["home"])
    assert res.changed
    assert not res.restored_exactly
    assert res.warning
    after = json.loads(env["settings"].read_text())
    assert after["theme"] == "dark"
    assert after["hooks"]["PreToolUse"] == json.loads(ODD)["hooks"]["PreToolUse"]
    assert "Stop" not in after["hooks"]


def test_uninstall_restore_backup_forces_original(env: dict[str, Path]) -> None:
    env["settings"].parent.mkdir(parents=True)
    env["settings"].write_bytes(ODD)
    install(env["settings"], env["home"], clock=VirtualClock())
    env["settings"].write_text('{"edited": true}')
    uninstall(env["settings"], env["home"], restore_backup=True)
    assert env["settings"].read_bytes() == ODD


def test_uninstall_when_not_installed(env: dict[str, Path]) -> None:
    res = uninstall(env["settings"], env["home"])
    assert not res.changed


def test_invalid_settings_refused(env: dict[str, Path]) -> None:
    env["settings"].parent.mkdir(parents=True)
    env["settings"].write_text("{broken")
    with pytest.raises(HooksError):
        install(env["settings"], env["home"])
    assert env["settings"].read_text() == "{broken"
    env["settings"].write_text("[1]")
    with pytest.raises(HooksError):
        install(env["settings"], env["home"])


def test_settings_path_scopes(tmp_path: Path) -> None:
    assert settings_path("user", cwd=tmp_path, claude_dir=tmp_path / "c") == (
        tmp_path / "c" / "settings.json"
    )
    assert settings_path("project", cwd=tmp_path, claude_dir=tmp_path / "c") == (
        tmp_path / ".claude" / "settings.local.json"
    )
    with pytest.raises(HooksError):
        settings_path("team", cwd=tmp_path, claude_dir=tmp_path)


def test_status_reports_spool(env: dict[str, Path]) -> None:
    spool = env["home"] / "spool"
    spool.mkdir(parents=True)
    (spool / "a.jsonl").write_text("{}\n{}\n")
    st = status(env["settings"], env["home"])
    assert not st.installed
    assert st.spool_files == 1
    assert st.spool_bytes == 6
